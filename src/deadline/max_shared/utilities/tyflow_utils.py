# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Find and repoint the cache files that tyFlow's cache readers load, when tyFlow is installed.

tyFlow is a third-party 3ds Max plugin, so it may not be installed where the submitter or the
adaptor runs. Every function here first looks the tyFlow classes up by name among the classes the
running 3ds Max has loaded, and does nothing when they aren't there. A 3ds Max without tyFlow, or a
scene without tyFlow objects, is unaffected, and no tyFlow name is ever evaluated as MAXScript.

Two tyFlow classes read a cache from the file named by their ``filename`` property
(https://docs.tyflow.com/tyflow_objects/tyCache/, https://docs.tyflow.com/tyflow_modifiers/tyCache/).
Their MAXScript class names were checked against tyFlow 2.101 in 3ds Max 2026:

* The tyCache object, ``tyCache`` (a ``GeometryClass``). Its filename is any one file of a
  ``.tyc`` or ``.prt`` sequence, or an Alembic file, and tyFlow loads the rest of the sequence from
  the same folder. tyFlow's Particle Export operator splits a PRT sequence into partitions named
  ``<name>_partXXXofYYY_<frame>.prt`` (``smoke__part001of100_00001.prt``), and the tyCache object
  loads every partition it finds.
* The tyCache modifier, ``tyCachemodifier`` (a ``Modifier``), which reads its cache from an
  external ``.tycm`` file when its ``mode`` is 1 ("Save in external file"); with ``mode`` 0 the
  cache is stored in the .max file and ``filename`` isn't read. When the modifier is instanced
  across objects, tyFlow appends a 6-character hash in square brackets to that filename for each
  object (``cache [P1TV39].tycm``).

Asset Tracking lists the one file each reader names, but not the other files tyFlow loads with it
(the other partitions of a PRT frame, the per-object files of an instanced modifier), so the
submitter and the adaptor read these paths from the tyFlow objects themselves.
"""

from __future__ import annotations

import logging
import ntpath
import os
import re
from typing import Any, Callable, Iterable, List, Optional, Set, Tuple

from pymxs import runtime as rt

_logger = logging.getLogger(__name__)

# (MAXScript superclass, class name) of each tyFlow class that reads a cache file.
TYFLOW_CACHE_READER_CLASSES: Tuple[Tuple[str, str], ...] = (
    ("GeometryClass", "tyCache"),
    ("Modifier", "tyCachemodifier"),
)

# The property of a tyFlow cache reader that names the cache file.
TYFLOW_FILENAME_PROPERTY = "filename"

# tyCachemodifier.mode value for "Save in external file", the only mode that reads ``filename``.
_MODIFIER_EXTERNAL_FILE_MODE = 1

_MODIFIER_CACHE_EXTENSION = ".tycm"
_PRT_PARTITION = re.compile(r"^(?P<head>.*_part)\d+(?P<tail>of\d+_.*\.prt)$", re.IGNORECASE)


def find_max_class(superclass_name: str, class_name: str) -> Optional[Any]:
    """
    Return the 3ds Max class named ``class_name`` among ``superclass_name``'s classes, or None.

    Classes are looked up in ``<superclass>.classes``, the classes 3ds Max has loaded, so a plugin
    that isn't installed gives None rather than an error. Names are compared without regard to
    case, as MAXScript compares them.
    """
    try:
        classes = list(getattr(rt, superclass_name).classes)
    except Exception as e:
        _logger.debug(f"Could not list the {superclass_name} classes: {e}")
        return None
    wanted = class_name.lower()
    for cls in classes:
        try:
            if str(cls).lower() == wanted:
                return cls
        except Exception:
            continue
    return None


def is_tyflow_available() -> bool:
    """Return True if this 3ds Max has loaded either of tyFlow's cache reader classes."""
    return any(
        find_max_class(superclass, name) is not None
        for superclass, name in TYFLOW_CACHE_READER_CLASSES
    )


def _reader_instances() -> List[Tuple[str, Any]]:
    """Return ``(superclass name, instance)`` for every tyFlow cache reader in the scene."""
    readers: List[Tuple[str, Any]] = []
    for superclass, name in TYFLOW_CACHE_READER_CLASSES:
        cls = find_max_class(superclass, name)
        if cls is None:
            continue
        try:
            readers.extend((superclass, r) for r in rt.getClassInstances(cls))
        except Exception as e:
            _logger.debug(f"Could not list the {superclass} {name} instances: {e}")
    return readers


def get_tyflow_cache_readers() -> List[Any]:
    """
    Return every tyCache object and tyCache modifier in the scene, or an empty list when tyFlow
    isn't loaded.
    """
    return [reader for _, reader in _reader_instances()]


def _reads_external_file(superclass: str, reader: Any) -> bool:
    """A tyCache modifier reads ``filename`` only in "Save in external file" mode."""
    if superclass != "Modifier":
        return True
    try:
        return int(rt.getProperty(reader, "mode")) == _MODIFIER_EXTERNAL_FILE_MODE
    except Exception as e:
        _logger.debug(f"Could not read the mode of {reader}: {e}")
        return False


def get_reader_filename(reader: Any) -> str:
    """Return the cache file a tyFlow cache reader loads, or "" when it has none."""
    try:
        value = rt.getProperty(reader, TYFLOW_FILENAME_PROPERTY)
    except Exception as e:
        _logger.debug(f"Could not read the filename of {reader}: {e}")
        return ""
    if not isinstance(value, str) or value.lower() == "undefined":
        return ""
    return value


def _siblings(path: str, pattern: "re.Pattern[str]") -> List[str]:
    directory = os.path.dirname(path)
    try:
        entries = os.listdir(directory)
    except OSError:
        return []
    return [os.path.join(directory, entry) for entry in entries if pattern.match(entry)]


def _companion_files(path: str) -> List[str]:
    """
    Return the other files tyFlow loads with ``path``: every partition of a partitioned PRT file,
    or the per-object files of an instanced tyCache modifier's ``.tycm`` file.
    """
    filename = os.path.basename(path)
    partition = _PRT_PARTITION.match(filename)
    if partition:
        pattern = re.compile(
            rf"^{re.escape(partition['head'])}\d+{re.escape(partition['tail'])}$", re.IGNORECASE
        )
        return _siblings(path, pattern)
    stem, ext = os.path.splitext(filename)
    if ext.lower() == _MODIFIER_CACHE_EXTENSION:
        pattern = re.compile(
            rf"^{re.escape(stem)}[ _]?\[[0-9A-Za-z]{{6}}\]{re.escape(ext)}$", re.IGNORECASE
        )
        return _siblings(path, pattern)
    return []


def get_tyflow_cache_files(base_dir: str) -> Set[str]:
    """
    Return the cache files the scene's tyFlow cache readers load, as absolute paths, or an empty
    set when tyFlow isn't loaded.

    Relative paths are resolved against ``base_dir`` (the scene's folder). Each reader's file is
    returned with the partitions or per-object files tyFlow loads with it. Pass the result through
    ``expand_file_sequences`` to add the other frames of each sequence. A tyCache modifier that
    keeps its cache in the .max file is left out. A file that doesn't exist is left out too, but
    the partitions or per-object files found with it are still returned: an instanced tyCache
    modifier can write only ``cache [P1TV39].tycm``-style files and no ``cache.tycm``.
    """
    files: Set[str] = set()
    for superclass, reader in _reader_instances():
        if not _reads_external_file(superclass, reader):
            continue
        value = get_reader_filename(reader)
        if not value:
            continue
        path = os.path.abspath(os.path.normpath(os.path.join(base_dir, value)))
        companions = _companion_files(path)
        if os.path.isfile(path):
            files.add(path)
        elif not companions:
            _logger.debug(f"Skipping the missing tyFlow cache file {path}")
            continue
        files.update(companions)
    if files:
        _logger.info(f"Found {len(files)} tyFlow cache file(s) referenced by the scene")
    return files


def retarget_tyflow_cache_readers(
    map_path: Callable[[str], str],
    skip: Iterable[str] = (),
    log: Callable[[str], None] = _logger.info,
) -> int:
    """
    Point every tyFlow cache reader in the scene at its path-mapped file, and return how many were
    changed. Does nothing when tyFlow isn't loaded.

    A reader whose file is in ``skip`` is left alone: pass the paths that another step, such as an
    Asset Tracking retarget, has already mapped, so they aren't mapped a second time. Paths are
    compared with Windows rules, as 3ds Max runs on Windows only. Failures are logged and skipped.
    """
    skipped = {ntpath.normcase(ntpath.normpath(p)) for p in skip}
    changed = 0
    for superclass, reader in _reader_instances():
        if not _reads_external_file(superclass, reader):
            continue
        original = get_reader_filename(reader)
        if not original or ntpath.normcase(ntpath.normpath(original)) in skipped:
            continue
        try:
            mapped = map_path(original)
        except Exception as e:
            log(f"Warning: path mapping failed for tyFlow cache '{original}': {e}")
            continue
        if not mapped or mapped == original:
            continue
        try:
            rt.setProperty(reader, TYFLOW_FILENAME_PROPERTY, mapped)
        except Exception as e:
            log(f"Warning: failed to repoint tyFlow cache '{original}': {e}")
            continue
        changed += 1
        log(f"Retargeted tyFlow cache: {original} -> {mapped}")
    return changed
