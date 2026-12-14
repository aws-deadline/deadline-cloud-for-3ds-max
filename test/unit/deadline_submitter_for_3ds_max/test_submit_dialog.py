# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for deadline.max_submitter.ui.submit_dialog

The submit dialog subclasses deadline-cloud's Qt ``SubmitJobToDeadlineDialog`` and uses bare
imports that only resolve inside 3ds Max, so the module is loaded from its source file with those
imports replaced by stubs. The base dialog is replaced by a plain class: these tests call
``_on_create_job_bundle_wrapper`` directly, the way the base dialog's ``on_submit`` and
``_generate_export_bundle`` call ``on_create_job_bundle_callback``.
"""

import ast
import importlib.util
import inspect
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

from deadline.client.job_bundle.submission import AssetReferences
from deadline.client.ui.dialogs._types import JobBundlePurpose
from deadline.max_submitter.data_classes import RenderSubmitterUISettings

_SUBMITTER_DIR = Path(__file__).resolve().parents[3] / "src" / "deadline" / "max_submitter"
_SOURCE_FILE = _SUBMITTER_DIR / "ui" / "submit_dialog.py"

# The order deadline-cloud's SubmitJobToDeadlineDialog passes positional arguments in
# (OnCreateJobBundleCallback, on_submit and _generate_export_bundle).
_BASE_DIALOG_POSITIONAL_ORDER = [
    "widget",
    "job_bundle_dir",
    "settings",
    "queue_parameters",
    "asset_references",
    "host_requirements",
]

_HOST_REQUIREMENTS = {"attributes": [{"name": "attr.site", "anyOf": ["cloud"]}]}


class _StubBaseDialog:
    def __init__(self, **kwargs):
        pass


def _module(name: str, **attrs) -> ModuleType:
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


@pytest.fixture
def submit_dialog_module():
    """Load submit_dialog.py with its 3ds Max-only imports stubbed."""
    stubs = {
        "deadline.client.ui.dialogs.submit_job_to_deadline_dialog": _module(
            "deadline.client.ui.dialogs.submit_job_to_deadline_dialog",
            SubmitJobToDeadlineDialog=_StubBaseDialog,
        ),
        "maxcmd_settings": _module("maxcmd_settings", MaxCmdSubmitterUISettings=MagicMock()),
        "ui.maxcmd_tab": _module("ui.maxcmd_tab", MaxCmdSettingsWidget=MagicMock()),
        "ui.vray_standalone_tab": _module(
            "ui.vray_standalone_tab", VRayStandaloneSettingsWidget=MagicMock()
        ),
        "utilities.vrscene_utils": _module("utilities.vrscene_utils", is_vray_renderer=MagicMock()),
        "vrscene_settings": _module(
            "vrscene_settings", VRSceneRenderSubmitterUISettings=MagicMock()
        ),
        "maxcmd_submitter": _module(
            "maxcmd_submitter", on_create_maxcmd_job_bundle_callback=MagicMock()
        ),
        "vray_standalone_submitter": _module(
            "vray_standalone_submitter", on_create_vrscene_job_bundle_callback=MagicMock()
        ),
    }
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location("_test_submit_dialog", _SOURCE_FILE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module._stubs = stubs  # type: ignore[attr-defined]
        yield module


def _dialog(module, *, maxcmd_enabled=False, vray_export_enabled=False):
    """A dialog instance without running __init__ (which builds Qt tabs)."""
    dialog = object.__new__(module.SubmitMaxJobToDeadlineDialog)
    dialog._original_callback = MagicMock()
    if maxcmd_enabled:
        dialog.maxcmd_widget = MagicMock()
        dialog.maxcmd_widget.is_maxcmd_enabled.return_value = True
    if vray_export_enabled:
        dialog.vray_export_widget = MagicMock()
        dialog.vray_export_widget.is_vray_export_enabled.return_value = True
    return dialog


def _settings() -> MagicMock:
    settings = MagicMock(spec=RenderSubmitterUISettings)
    settings.name = "job"
    settings.description = ""
    return settings


class TestWrapperArgumentOrder:
    """Regression tests for GitHub issue #318: the Host requirements tab value was bound to
    output_directories because the wrapper declared it as the 7th positional parameter."""

    def test_positional_parameters_match_base_dialog(self, submit_dialog_module):
        signature = inspect.signature(
            submit_dialog_module.SubmitMaxJobToDeadlineDialog._on_create_job_bundle_wrapper
        )
        positional = [
            name
            for name, param in signature.parameters.items()
            if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD)
        ]
        assert positional == ["self"] + _BASE_DIALOG_POSITIONAL_ORDER

    @pytest.mark.parametrize("purpose", [JobBundlePurpose.SUBMISSION, JobBundlePurpose.EXPORT])
    def test_host_requirements_reach_render_callback(self, submit_dialog_module, purpose):
        dialog = _dialog(submit_dialog_module)
        asset_references = AssetReferences(output_directories={"C:/out"})
        settings = _settings()

        # Called exactly the way SubmitJobToDeadlineDialog calls the callback.
        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            settings,
            [],
            asset_references,
            _HOST_REQUIREMENTS,
            purpose=purpose,
        )

        kwargs = dialog._original_callback.call_args.kwargs
        assert kwargs["host_requirements"] == _HOST_REQUIREMENTS
        assert kwargs["purpose"] == purpose
        # The render callback saves every render sticky setting itself, so the wrapper doesn't.
        settings.update_sticky_settings.assert_not_called()

    def test_no_host_requirements(self, submit_dialog_module):
        dialog = _dialog(submit_dialog_module)

        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            _settings(),
            [],
            AssetReferences(),
            None,
            purpose=JobBundlePurpose.SUBMISSION,
        )

        assert dialog._original_callback.call_args.kwargs["host_requirements"] is None

    def test_host_requirements_reach_maxcmd_callback(self, submit_dialog_module):
        dialog = _dialog(submit_dialog_module, maxcmd_enabled=True)
        settings = _settings()
        maxcmd_callback = submit_dialog_module._stubs[
            "maxcmd_submitter"
        ].on_create_maxcmd_job_bundle_callback
        maxcmd_callback.reset_mock()

        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            settings,
            [],
            AssetReferences(),
            _HOST_REQUIREMENTS,
            purpose=JobBundlePurpose.SUBMISSION,
        )

        assert maxcmd_callback.call_args.kwargs["host_requirements"] == _HOST_REQUIREMENTS
        dialog._original_callback.assert_not_called()
        # This route does not write the render sticky file, so the field is merged on its own.
        assert settings.host_requirements == _HOST_REQUIREMENTS
        settings.update_sticky_settings.assert_called_once_with(["host_requirements"])

    def test_host_requirements_reach_vray_export_callback(self, submit_dialog_module):
        dialog = _dialog(submit_dialog_module, vray_export_enabled=True)
        settings = _settings()
        vray_callback = submit_dialog_module._stubs[
            "vray_standalone_submitter"
        ].on_create_vrscene_job_bundle_callback
        vray_callback.reset_mock()

        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            settings,
            [],
            AssetReferences(),
            _HOST_REQUIREMENTS,
            purpose=JobBundlePurpose.EXPORT,
        )

        assert vray_callback.call_args.kwargs["host_requirements"] == _HOST_REQUIREMENTS
        dialog._original_callback.assert_not_called()
        assert settings.host_requirements == _HOST_REQUIREMENTS
        settings.update_sticky_settings.assert_called_once_with(["host_requirements"])

    def test_failed_maxcmd_bundle_does_not_save_host_requirements(self, submit_dialog_module):
        dialog = _dialog(submit_dialog_module, maxcmd_enabled=True)
        settings = _settings()
        maxcmd_callback = submit_dialog_module._stubs[
            "maxcmd_submitter"
        ].on_create_maxcmd_job_bundle_callback
        maxcmd_callback.reset_mock()
        maxcmd_callback.side_effect = RuntimeError("cancelled")

        try:
            with pytest.raises(RuntimeError):
                dialog._on_create_job_bundle_wrapper(
                    dialog,
                    "/bundle",
                    settings,
                    [],
                    AssetReferences(),
                    _HOST_REQUIREMENTS,
                    purpose=JobBundlePurpose.SUBMISSION,
                )
        finally:
            maxcmd_callback.side_effect = None

        settings.update_sticky_settings.assert_not_called()

    def test_sticky_write_failure_does_not_fail_submission(self, submit_dialog_module):
        dialog = _dialog(submit_dialog_module, maxcmd_enabled=True)
        settings = _settings()
        settings.update_sticky_settings.side_effect = OSError("read-only scene folder")

        # Must not raise: the job bundle was written, only the sticky file failed.
        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            settings,
            [],
            AssetReferences(),
            _HOST_REQUIREMENTS,
            purpose=JobBundlePurpose.SUBMISSION,
        )

    def test_settings_without_host_requirements_are_left_alone(self, submit_dialog_module):
        """The V-Ray Standalone submitter opens this dialog with its own settings class and no
        Host requirements tab; a maxcmd job from that dialog must not touch its settings."""

        class _VRSceneSettings:
            name = "job"
            description = ""

        dialog = _dialog(submit_dialog_module, maxcmd_enabled=True)
        settings = _VRSceneSettings()

        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            settings,
            [],
            AssetReferences(),
            purpose=JobBundlePurpose.SUBMISSION,
        )

        assert not hasattr(settings, "host_requirements")


def _callbacks_the_dialog_is_opened_with() -> list:
    """(file, function) for each on_create_job_bundle_callback= passed to
    SubmitMaxJobToDeadlineDialog in the submitter's modules."""
    found = []
    for source in sorted(_SUBMITTER_DIR.glob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", None) == "SubmitMaxJobToDeadlineDialog"
            ):
                continue
            for keyword in node.keywords:
                if keyword.arg == "on_create_job_bundle_callback":
                    assert isinstance(keyword.value, ast.Name), source.name
                    found.append((source.name, keyword.value.id))
    return found


def _parameter_names(filename: str, function: str) -> set:
    tree = ast.parse((_SUBMITTER_DIR / filename).read_text(encoding="utf-8"))
    [node] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function]
    assert node.args.kwarg is None, "a **kwargs callback would accept anything"
    return {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}


class TestRenderRouteFitsEveryCallback:
    """The render route calls the callback the dialog was opened with. The V-Ray Standalone
    submitter opens it with on_create_vrscene_job_bundle_callback, which has no
    output_directories parameter, so passing output_directories= made Submit and Export bundle
    raise TypeError there."""

    def test_both_submitters_are_found(self):
        assert sorted(_callbacks_the_dialog_is_opened_with()) == [
            ("max_render_submitter.py", "on_create_job_bundle_callback"),
            ("vray_standalone_submitter.py", "on_create_vrscene_job_bundle_callback"),
        ]

    @pytest.mark.parametrize("filename, function", _callbacks_the_dialog_is_opened_with())
    @pytest.mark.parametrize("host_requirements", [None, _HOST_REQUIREMENTS])
    def test_callback_accepts_the_render_route_arguments(
        self, submit_dialog_module, filename, function, host_requirements
    ):
        dialog = _dialog(submit_dialog_module)

        dialog._on_create_job_bundle_wrapper(
            dialog,
            "/bundle",
            _settings(),
            [],
            AssetReferences(),
            host_requirements,
            purpose=JobBundlePurpose.EXPORT,
        )

        passed = set(dialog._original_callback.call_args.kwargs)
        assert passed <= _parameter_names(filename, function)
