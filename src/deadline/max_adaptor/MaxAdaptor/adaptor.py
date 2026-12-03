"""
3ds Max Deadline Cloud Adaptor - 3dsMax Adaptor server

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from typing import BinaryIO, Callable, Iterable, Iterator

from openjd.adaptor_runtime.adaptors import Adaptor, AdaptorDataValidators, SemanticVersion
from openjd.adaptor_runtime.adaptors import PathMappingRule
from openjd.adaptor_runtime.adaptors.configuration import AdaptorConfiguration
from openjd.adaptor_runtime.app_handlers import RegexHandler
from openjd.adaptor_runtime.application_ipc import ActionsQueue, AdaptorServer
from openjd.adaptor_runtime.process import LoggingSubprocess
from openjd.adaptor_runtime_client import Action

from deadline.max_adaptor.executable_handler import MaxExecutableHandler
from deadline.max_adaptor.MaxAdaptor.regex_callback_handler import MaxRegexCallback

_logger = logging.getLogger(__name__)


# 3ds Max's MaxScript log buffer truncates lines beyond this limit.
_MAX_LOG_LINE_LENGTH = 512

_MAX_LOG_TIMESTAMP_LENGTH = 19
_MAX_LOG_TIMESTAMP_FORMAT = "%Y/%m/%d %H:%M:%S"

# A log entry can span several lines. This guard confirms a line starts a new entry, so its
# first 19 characters are a timestamp rather than arbitrary text from the middle of one.
_MAX_LOG_TIMESTAMP_REGEX = re.compile(r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}")

_LICENSE_GUIDANCE = (
    "If you are using bring your own license (BYOL), check your license configuration "
    "and availability.\n"
    "If you are using usage-based licensing (UBL) from AWS Deadline Cloud and need a higher "
    "'License sessions per license endpoint' limit, contact the AWS Deadline Cloud team."
)

# Neither renderer reports a failed checkout on stdout, only in Max.log. Anchor on the phrase:
# V-Ray's code varies with the cause, and Redshift's advice to update the Maxon App is emitted
# even when the real cause is an unreachable license server.
#
# Arnold is deliberately absent: it renders with watermarks rather than failing, which is its
# documented behaviour and not ours to override.
_MAX_LOG_LICENSE_ERROR_REGEXES = {
    "V-Ray": re.compile(r"\[V-Ray\] Could not obtain a license", re.IGNORECASE),
    "Redshift": re.compile(r"Maxon licensing error", re.IGNORECASE),
}


def _reversed_lines(file: BinaryIO, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yields the lines of a binary file from the end backwards."""
    file.seek(0, os.SEEK_END)
    position = file.tell()
    remainder = b""

    while position > 0:
        step = min(chunk_size, position)
        position -= step
        file.seek(position)
        # The first element is the tail of a line whose start is in the next chunk back.
        lines = (file.read(step) + remainder).split(b"\n")
        remainder = lines[0]
        for line in reversed(lines[1:]):
            yield line

    if remainder:
        yield remainder


class MaxNotRunningError(Exception):
    """Error that is raised when attempting to use Max while it is not running"""


# Renderer needs extra steps
_FIRST_MAX_ACTIONS = [
    "scene_file",
    "state_set",
    "scene_state",
]  # Actions which must be queued before any others

# Render elements feature on/off control key
_ENABLED_MODIFY_RENDER_ELEMENTS_KEY = "enabled_modify_render_elements"

# Action constants
_CONFIGURE_RENDER_ELEMENTS_ACTION = "configure_render_elements"

# Render elements related keys
_RENDER_ELEMENT_KEYS = {
    "render_elements",
    "render_elements_update_paths",
    "render_elements_include_name_in_path",
    "render_elements_include_type_in_path",
    "render_elements_include_name_in_filename",
    "render_elements_include_type_in_filename",
    "vray_render_elements_vfb_control",
    "vray_split_buffer_support",
    "ignore_render_elements_by_name",
}

# Base initialization keys
_MAX_INIT_KEYS = {
    "camera",
    "output_file_path",
    "output_file_name",
    "output_file_format",
    "preset_file",
    "pixel_aspect",
}

# Arnold reads path mapping rules from the JSON file named by this environment variable.
_ARNOLD_PATHMAP_ENV = "ARNOLD_PATHMAP"

# Characters that are special in every regular-expression flavor. Arnold's pathmap keys are
# regular expressions, but its documentation doesn't name the flavor, so only these are escaped:
# a backslash before any other character isn't portable between flavors.
_REGEX_SPECIAL_CHARACTERS = frozenset(".^$*+?()[]{}|\\")


def _arnold_regex_escape(text: str) -> str:
    return "".join(f"\\{c}" if c in _REGEX_SPECIAL_CHARACTERS else c for c in text)


def _forward_slash_dir(path: str) -> str:
    """Return ``path`` with forward slashes and exactly one trailing slash."""
    return path.replace("\\", "/").rstrip("/") + "/"


def _is_same_or_under(path: str, root: str, case_insensitive: bool) -> bool:
    path, root = _forward_slash_dir(path), _forward_slash_dir(root)
    if case_insensitive:
        path, root = path.lower(), root.lower()
    return path.startswith(root)


def _arnold_pathmap_rules(rules: Iterable[PathMappingRule]) -> tuple[dict[str, str], list[str]]:
    """
    Convert the adaptor's path mapping rules to Arnold pathmap entries.

    Each entry maps a regular expression to a replacement. The expression is anchored at the
    start of the path and ends at a directory boundary, so ``C:/Projects`` doesn't match
    ``C:/ProjectsOld`` or a path that only contains it. Arnold replaces backslashes with forward
    slashes before it applies the pathmap, so both sides use forward slashes. A Windows drive
    letter matches either case. The rest of the path is matched with its case as written in the
    rule, unlike ``map_path``, which ignores case; files that 3ds Max lists are retargeted by
    ``map_path`` before Arnold sees them, so this only matters for files Arnold opens itself.
    Replacements are written as they are; destinations are session folders, which contain no
    characters a regular expression replacement treats specially.

    A rule is left out when any rule's destination is under its source, for example source
    ``C:/`` and destination ``C:/ProgramData/Amazon/OpenJD/...``. The scene's paths are mapped
    once in 3ds Max before rendering, and paths from job parameters are mapped by Deadline Cloud,
    so Arnold sees paths that are already under a destination. Such a rule would match them
    again and map them to a path that doesn't exist. The cost is that files only Arnold opens
    (the files a ``.ass`` stand-in references, for example) aren't mapped under that source.

    :returns: (entries for the "windows" key of the pathmap file, descriptions of skipped rules)
    """
    rules = list(rules)
    destinations = [rule.destination_path for rule in rules]
    entries: dict[str, str] = {}
    skipped: list[str] = []
    for rule in rules:
        # Windows compares paths without regard to case; the sources here are Windows paths
        # because 3ds Max only runs on Windows.
        windows_source = rule.to_dict()["source_path_format"].lower() == "windows"
        if any(_is_same_or_under(d, rule.source_path, windows_source) for d in destinations):
            skipped.append(f"{rule.source_path} -> {rule.destination_path}")
            continue

        source = _forward_slash_dir(rule.source_path)
        pattern = "^" + _arnold_regex_escape(source)
        if windows_source and re.match(r"^[A-Za-z]:/", source):
            drive = source[0]
            pattern = f"^[{drive.upper()}{drive.lower()}]" + _arnold_regex_escape(source[1:])
        entries[pattern] = _forward_slash_dir(rule.destination_path)
    return entries, skipped


def _check_for_exception(func: Callable) -> Callable:
    """
    Decorator that checks if an exception has been caught before calling the decorated function
    """

    def wrapped_func(self, *args, **kwargs):
        if not self._has_exception:  # Raises if there is an exception
            return func(self, *args, **kwargs)

    return wrapped_func


class MaxAdaptor(Adaptor[AdaptorConfiguration]):
    """
    Adaptor that creates a session in Max to Render interactively.
    """

    _SERVER_START_TIMEOUT_SECONDS = 30
    _SERVER_END_TIMEOUT_SECONDS = 30
    _MAX_START_TIMEOUT_SECONDS = 86400
    _MAX_END_TIMEOUT_SECONDS = 30

    _server: AdaptorServer | None = None
    _server_thread: threading.Thread | None = None
    _max_client: LoggingSubprocess | None = None
    _executable_handler: MaxExecutableHandler = MaxExecutableHandler()
    _action_queue: ActionsQueue = ActionsQueue()
    _is_rendering: bool = False

    # If a thread raises an exception we will update this to raise in the main thread
    _exc_info: Exception | None = None
    _license_scan_since: datetime | None = None
    _performing_cleanup = False
    _arnold_pathmap_dir: tempfile.TemporaryDirectory | None = None

    @property
    def integration_data_interface_version(self) -> SemanticVersion:
        return SemanticVersion(major=0, minor=3)

    @staticmethod
    def _get_timer(timeout: int | float) -> Callable[[], bool]:
        """
        Given a timeout length, returns a lambda which returns True until the timeout occurs
        """
        timeout_time = time.time() + timeout
        return lambda: time.time() < timeout_time

    @property
    def _has_exception(self) -> bool:
        """
        Property which checks the private _exc_info property for an exception

        :raises: self._exc_info: An exception if there is one

        :returns: False there is no exception waiting to be raised
        :return type: bool
        """
        if self._exc_info and not self._performing_cleanup:
            raise self._exc_info
        return False

    @property
    def _max_is_running(self) -> bool:
        """
        Property which indicates that the max client is running

        :returns: True if the max client is running, false otherwise
        :return type: bool
        """
        return self._max_client is not None and self._max_client.is_running

    @property
    def _max_is_rendering(self) -> bool:
        """
        Property which indicates if max is rendering

        :returns: True if max is rendering, false otherwise
        :return type: bool
        """
        return self._max_is_running and self._is_rendering

    @_max_is_rendering.setter
    def _max_is_rendering(self, value: bool) -> None:
        """
        Property setter which updates the private _is_rendering boolean.

        :param value: A boolean indicated if max is rendering.
        :type value: bool
        """
        self._is_rendering = value

    def _wait_for_socket(self) -> str:
        """
        Performs a busy wait for the socket path that the adaptor server is running on, then returns it.

        :raises: RuntimeError: If the server does not finish initializing

        :returns: The socket path the adaptor server is running on.
        :return type: str
        """
        is_not_timed_out = self._get_timer(self._SERVER_START_TIMEOUT_SECONDS)
        while (self._server is None or self._server.server_path is None) and is_not_timed_out():
            time.sleep(0.01)

        if self._server is not None and self._server.server_path is not None:
            return self._server.server_path

        raise RuntimeError(
            "Could not find a server path because the server did not finish initializing"
        )

    def _start_max_server(self) -> None:
        """
        Starts a server with the given ActionsQueue, attaches the server to the adaptor and serves forever in a
        blocking call.
        """
        self._server = AdaptorServer(self._action_queue, self)
        _logger.debug("start max server")
        self._server.serve_forever()

    def _start_max_server_thread(self) -> None:
        """
        Starts the max adaptor server in a thread. Sets the environment variable "MAX_ADAPTOR_SERVER_PATH" to the socket
        the server is running on after the server has finished starting.
        """
        self._server_thread = threading.Thread(
            target=self._start_max_server, name="MaxAdaptorServerThread"
        )
        self._server_thread.start()
        _logger.debug("start max server thread")
        os.environ["MAX_ADAPTOR_SERVER_PATH"] = self._wait_for_socket()

    def _get_regex_callbacks(self) -> list[MaxRegexCallback]:
        """
        Returns a list of MaxRegexCallbacks used by the Max Adaptor

        :returns: List of Regex Callbacks to add
        :return type: list[MaxRegexCallback]
        """
        callback_list = []
        completed_regexes = [re.compile("MaxClient: Finished Rendering Frame [0-9]+")]
        progress_regexes = [
            re.compile("\\[PROGRESS\\] ([0-9]+) percent"),
            re.compile("Rendering Image Completed ([0-9]+) %"),
        ]
        error_regexes = [re.compile(".*Exception:.*|.*Error:.*|.*Warning.*")]

        callback_list.append(MaxRegexCallback(completed_regexes, self._handle_complete))
        callback_list.append(MaxRegexCallback(progress_regexes, self._handle_progress))
        if self.init_data.get("strict_error_checking", False):
            callback_list.append(MaxRegexCallback(error_regexes, self._handle_error))

        return callback_list

    @_check_for_exception
    def _handle_complete(self, match: re.Match) -> None:
        """
        Callback for stdout that indicate completeness of a render. Updates progress to 100

        :param match: The match object from the regex pattern that has matched the message
        :type match: (re.Match)
        """
        self._max_is_rendering = False
        self.update_status(progress=100)

    @_check_for_exception
    def _handle_progress(self, match: re.Match) -> None:
        """
        Callback for stdout that indicate progress of a render.

        :param match: The match object from the regex pattern that has matched the message
        :type match: (re.Match)
        """
        progress = int(match.groups()[0])
        self.update_status(progress=progress)

    def _handle_error(self, match: re.Match) -> None:
        """
        Callback for stdout that indicates an error or warning.

        :param match: The match object from the regex pattern that has matched the message
        :type match: (re.Match)

        :raises: RuntimeError: Always raises a runtime error to halt the adaptor.
        """
        self._exc_info = RuntimeError(f"Max Encountered an Error: {match.group(0)}")

    @property
    def max_client_path(self) -> str:
        """
        Obtains the max_client.py path by searching directories in sys.path

        :raises: FileNotFoundError: If the max_client.py file could not be found.

        :returns: The path to the max_client.py file.
        :return type: str
        """
        for dir_ in sys.path:
            path = os.path.join(dir_, "deadline", "max_adaptor", "MaxClient", "max_client.py")
            if os.path.isfile(path):
                return path
        raise FileNotFoundError(
            "Could not find max_client.py. Check that the MaxClient package is in one of the following directories: "
            f"{sys.path[1:]}"
        )

    def _start_max_client(self) -> None:
        """
        Starts the max client by launching 3dsMax with the max_client.py file.

        3dsMax must be on the system PATH, for example due to a Rez environment being active.

        :raises: FileNotFoundError: If the max_client.py file could not be found.
        """
        regexhandler = RegexHandler(self._get_regex_callbacks())

        # Add the openjd namespace directory to PYTHONPATH, so that adaptor_runtime_client will be available
        # directly to the adaptor client.
        import deadline.max_adaptor
        import openjd.adaptor_runtime_client

        openjd_namespace_dir = os.path.dirname(
            os.path.dirname(openjd.adaptor_runtime_client.__file__)
        )
        deadline_namespace_dir = os.path.dirname(os.path.dirname(deadline.max_adaptor.__file__))
        python_path_addition = f"{openjd_namespace_dir}{os.pathsep}{deadline_namespace_dir}"
        # Prepend (not append) so the adaptor's own packages take priority over any
        # pre-existing site-packages on PYTHONPATH.  Without this, the system-installed
        # adaptor version can shadow the override wheels during development.
        if "PYTHONPATH" in os.environ:
            os.environ["PYTHONPATH"] = (
                f"{python_path_addition}{os.pathsep}{os.environ['PYTHONPATH']}"
            )
        else:
            os.environ["PYTHONPATH"] = python_path_addition

        # The same test the render handlers use to pick ArnoldHandler.
        if self.init_data.get("renderer") == "Arnold":
            self._setup_arnold_pathmapping()

        # PythonHost executes 3ds Max with scripts from cli
        self._max_client = LoggingSubprocess(
            args=self._executable_handler.calculate_execution_parameters(self.max_client_path),
            stdout_handler=regexhandler,
            stderr_handler=regexhandler,
        )

    def _setup_arnold_pathmapping(self) -> None:
        """
        Give Arnold the job's path mapping rules, so files that Arnold opens itself are found on
        the worker: VDB volumes, textures and the files that .ass stand-ins reference, which 3ds
        Max never sees.

        Arnold reads rules from the JSON file named by ARNOLD_PATHMAP and applies the entries
        under the running OS's key, here "windows"
        (https://help.autodesk.com/view/ARNOL/ENU/?guid=arnold_user_guide_ac_rendering_ac_path_mapping_html).
        The file is written to a private temporary folder before 3ds Max starts, so MAXtoA
        inherits the variable, and removed in on_cleanup.

        An ARNOLD_PATHMAP that is already set (by a queue environment, for example) is left as it
        is, so a studio's own pathmap keeps working.
        """
        if not self.path_mapping_rules:
            return
        existing = os.environ.get(_ARNOLD_PATHMAP_ENV)
        if existing:
            _logger.info(
                f"{_ARNOLD_PATHMAP_ENV} is already set to '{existing}'; "
                "not replacing it with the job's path mapping rules"
            )
            return

        entries, skipped = _arnold_pathmap_rules(self.path_mapping_rules)
        for rule in skipped:
            _logger.warning(
                f"Not passing path mapping rule {rule} to Arnold: its destination is under its "
                "source, so Arnold would map paths that are already mapped. Files that only "
                "Arnold opens under that source, such as the files .ass stand-ins reference, "
                "won't be mapped."
            )
        if not entries:
            return

        self._arnold_pathmap_dir = tempfile.TemporaryDirectory(prefix="deadline-arnold-")
        pathmap_file = os.path.join(self._arnold_pathmap_dir.name, "arnold_pathmap.json")
        with open(pathmap_file, "w", encoding="utf8") as f:
            json.dump({"windows": entries}, f, indent=1)
        os.environ[_ARNOLD_PATHMAP_ENV] = pathmap_file
        _logger.info(f"Set {_ARNOLD_PATHMAP_ENV}={pathmap_file} with {len(entries)} rule(s)")

    def _cleanup_arnold_pathmapping(self) -> None:
        """Remove the pathmap file that _setup_arnold_pathmapping wrote, if it wrote one."""
        if self._arnold_pathmap_dir is None:
            return
        pathmap_file = os.path.join(self._arnold_pathmap_dir.name, "arnold_pathmap.json")
        if os.environ.get(_ARNOLD_PATHMAP_ENV) == pathmap_file:
            del os.environ[_ARNOLD_PATHMAP_ENV]
        try:
            self._arnold_pathmap_dir.cleanup()
        except OSError as e:
            _logger.warning(f"Could not remove {self._arnold_pathmap_dir.name}: {e}")
        self._arnold_pathmap_dir = None

    def _populate_action_queue(self) -> None:
        """
        Populates the adaptor server's action queue with actions from the init_data that the Max Client will
        request and perform. The action must be present in the _FIRST_MAX_ACTIONS or _MAX_INIT_KEYS set to be
        added to the action queue.
        """
        # Set up the renderer, this action decides which handler should be used
        self._action_queue.enqueue_action(
            Action("renderer", {"renderer": self.init_data["renderer"]})
        )

        # Only enqueue actions whose keys are actually present in init_data.
        # In Batch Render mode, "state_set" is absent (replaced by "scene_state"),
        # and in Default mode "scene_state" is absent.  Skipping missing keys
        # avoids a KeyError and keeps the two submission modes compatible with
        # the same ordered action list.
        for action_name in _FIRST_MAX_ACTIONS:
            if action_name in self.init_data:
                self._action_queue.enqueue_action(self._action_from_action_item(action_name))

        for action_name in _MAX_INIT_KEYS:
            if action_name in self.init_data:
                self._action_queue.enqueue_action(self._action_from_action_item(action_name))

        render_element_data = {}
        has_render_element_config = False

        # Only process render elements if modification is enabled from the submitter.
        if self.init_data.get(_ENABLED_MODIFY_RENDER_ELEMENTS_KEY, "false").lower() == "true":
            # If any render element parameters are present, enqueue the _CONFIGURE_RENDER_ELEMENTS_ACTION
            for key in _RENDER_ELEMENT_KEYS:
                if key in self.init_data:
                    render_element_data[key] = self.init_data[key]
                    has_render_element_config = True

            if has_render_element_config:
                _logger.info(
                    f"Queueing {_CONFIGURE_RENDER_ELEMENTS_ACTION} action with data: {render_element_data}"
                )
                self._action_queue.enqueue_action(
                    Action(_CONFIGURE_RENDER_ELEMENTS_ACTION, render_element_data)
                )
            else:
                _logger.info("No render element configuration found in init_data")
        else:
            _logger.info(
                "Render element modification is disabled, skipping render element configuration"
            )

    def _max_log_paths(self) -> list[str]:
        """Returns the 3ds Max network log files for this user."""
        local_appdata = os.environ.get("LOCALAPPDATA", "")
        if not local_appdata:
            _logger.warning("LOCALAPPDATA not set, cannot locate Max.log")
            return []

        pattern = os.path.join(
            local_appdata, "Autodesk", "3dsMax", "*", "ENU", "Network", "Max.log"
        )
        log_files = glob.glob(pattern)
        if not log_files:
            _logger.info("No Max.log files found at %s", pattern)
        return log_files

    def _find_license_error(self, since: datetime) -> tuple[str, str] | None:
        """
        Returns the product and log line for a license failure logged after ``since``.

        Max.log keeps history and is shared by every Max process running as this user, so only
        lines newer than ``since`` are this render's. It is read backwards because a failure is
        logged near the end, and the scan stops at the first line predating this render instead
        of walking the file, whose size is set by a user preference.
        """
        since_stamp = since.strftime(_MAX_LOG_TIMESTAMP_FORMAT)

        for log_file in self._max_log_paths():
            try:
                with open(log_file, "rb") as f:
                    for raw in _reversed_lines(f):
                        line = raw.decode("utf-8", errors="replace")
                        if not _MAX_LOG_TIMESTAMP_REGEX.match(line):
                            continue
                        # Lexicographic order matches chronological order for this format.
                        if line[:_MAX_LOG_TIMESTAMP_LENGTH] <= since_stamp:
                            break
                        for product, regex in _MAX_LOG_LICENSE_ERROR_REGEXES.items():
                            if regex.search(line):
                                return product, line.strip()
            except OSError as e:
                _logger.warning("Failed to read Max.log at %s: %s", log_file, e)
        return None

    def _dump_max_log_on_error(self) -> None:
        """
        Reads and logs the full 3ds Max network log file.

        MaxScript's log buffer truncates output at 512 characters per line, so the
        STDOUT captured by the adaptor may be incomplete. The on-disk Max.log contains
        the untruncated output. This method is called on failure so the full error
        context is available in the worker logs.

        Lines longer than _MAX_LOG_LINE_LENGTH are split into chunks to avoid any
        downstream truncation in log pipelines.
        """
        log_files = self._max_log_paths()
        if not log_files:
            return

        for log_file in log_files:
            try:
                _logger.info("--- Begin 3ds Max Full Log (%s) ---", log_file)
                with open(log_file, "r", errors="replace") as f:
                    line = f.readline()
                    while line != "":
                        line = line.rstrip("\n")
                        if len(line) <= _MAX_LOG_LINE_LENGTH:
                            _logger.info(line)
                        else:
                            # Split long lines into chunks to prevent truncation
                            for i in range(0, len(line), _MAX_LOG_LINE_LENGTH):
                                chunk = line[i : i + _MAX_LOG_LINE_LENGTH]
                                _logger.info(chunk if i == 0 else f"\t{chunk}")
                        line = f.readline()
                _logger.info("--- End 3ds Max Full Log ---")
            except OSError as e:
                _logger.warning("Failed to read Max.log at %s: %s", log_file, e)

    def on_start(self) -> None:
        """
        For job stickiness. Will start everything required for the Task.

        :raises:
          - jsonschema.ValidationError: When init_data fails validation against the adaptor schema.
          - jsonschema.SchemaError: When the adaptor schema itself is nonvalid.
          - RuntimeError: If Max did not complete initialization actions due to an exception
          - TimeoutError: If Max did not complete initialization actions due to timing out.
          - FileNotFoundError: If the max_client.py file could not be found.
        """
        # Validate init data against schema
        cur_dir = os.path.dirname(__file__)
        schema_dir = os.path.join(cur_dir, "schemas")
        validators = AdaptorDataValidators.for_adaptor(schema_dir)
        validators.init_data.validate(self.init_data)

        # The renderer is assigned during initialization and V-Ray checks out its license
        # then, so the scan floor has to predate that. Max.log timestamps are second
        # resolution, and a line from this second belongs to an earlier render.
        self._license_scan_since = datetime.now().replace(microsecond=0)

        self.update_status(progress=0, status_message="Initializing Max")
        self._start_max_server_thread()
        self._populate_action_queue()

        self._start_max_client()

        is_not_timed_out = self._get_timer(self._MAX_START_TIMEOUT_SECONDS)
        while (
            self._max_is_running
            and not self._has_exception
            and len(self._action_queue) > 0
            and is_not_timed_out()
        ):
            time.sleep(0.1)  # Busy wait for max to finish initialization

        if len(self._action_queue) > 0:
            self._dump_max_log_on_error()
            if is_not_timed_out():
                raise RuntimeError(
                    "Max encountered an error and was not able to complete initialization actions."
                )
            else:
                raise TimeoutError(
                    f"Max did not complete initialization actions in {self._MAX_START_TIMEOUT_SECONDS} seconds and "
                    "failed to start."
                )

    def on_run(self, run_data: dict) -> None:
        """
        This starts a render in Max for the given frame and performs a busy wait until the render completes.
        """
        if not self._max_is_running:
            raise MaxNotRunningError("Cannot render because Max is not running.")

        # Validate run data against schema
        cur_dir = os.path.dirname(__file__)
        schema_dir = os.path.join(cur_dir, "schemas")
        validators = AdaptorDataValidators.for_adaptor(schema_dir)
        validators.run_data.validate(run_data)

        self._max_is_rendering = True
        self._action_queue.enqueue_action(Action("start_render", run_data))

        while self._max_is_rendering and not self._has_exception:
            time.sleep(0.1)  # wait for the render to finish

        if (
            not self._max_is_running and self._max_client
        ):  # Max Client will always exist here. This is always an
            # error case because the Max Client should still be running and waiting for the next command.
            # If the thread finished, then we cannot continue
            exit_code = self._max_client.returncode
            self._dump_max_log_on_error()
            raise RuntimeError(
                f"Max exited early and did not render successfully, please check render logs. Exit code {exit_code}"
            )

        # A renderer license failure reports a completed render, so it has to be checked
        # even when the render appears to have succeeded.
        since = self._license_scan_since or datetime.now().replace(microsecond=0)
        license_error = self._find_license_error(since)
        if license_error is not None:
            product, line = license_error
            # The matched line names the product but rarely the cause. The surrounding log
            # separates an unreachable server from exhausted seats, which decides which half
            # of the guidance applies.
            self._dump_max_log_on_error()
            raise RuntimeError(
                f"{product} failed to acquire a license.\n{_LICENSE_GUIDANCE}\nError: {line}"
            )

    def on_stop(self) -> None:
        """
        No action needed but this function must be implemented
        """
        return

    def on_cleanup(self):
        """
        Cleans up the adaptor by closing the max client and adaptor server.
        """
        self._performing_cleanup = True

        # Restore render elements to their original state before closing Max.
        # This is done here (once per session) rather than after each frame,
        # so that render element configuration persists across tasks in the
        # same session.
        self._action_queue.enqueue_action(Action("close"), front=True)
        if self.init_data.get(_ENABLED_MODIFY_RENDER_ELEMENTS_KEY, "false").lower() == "true":
            self._action_queue.enqueue_action(Action("cleanup_render_elements", {}), front=True)
        is_not_timed_out = self._get_timer(self._MAX_END_TIMEOUT_SECONDS)
        while self._max_is_running and is_not_timed_out():
            time.sleep(0.1)
        if self._max_is_running and self._max_client:
            _logger.error(
                "Max did not complete cleanup actions and failed to gracefully shutdown. Terminating."
            )
            self._max_client.terminate()

        if self._server:
            self._server.shutdown()

        if self._server_thread and self._server_thread.is_alive():
            self._server_thread.join(timeout=self._SERVER_END_TIMEOUT_SECONDS)
            if self._server_thread.is_alive():
                _logger.error("Failed to shutdown the Max Adaptor server.")

        self._cleanup_arnold_pathmapping()
        self._performing_cleanup = False

    def on_cancel(self):
        """
        Cancels the current render if Max is rendering.
        """
        _logger.info("CANCEL REQUESTED")
        if not self._max_client or not self._max_is_running:
            _logger.info("Nothing to cancel because Max is not running")
            return

        # Terminate immediately since the Max client does not have a graceful shutdown
        self._max_client.terminate(grace_time_s=0)

    def _action_from_action_item(self, item_name: str) -> Action:
        _logger.debug(f"____action made for {item_name}_______")
        return Action(
            item_name,
            {item_name: self.init_data[item_name]},
        )
