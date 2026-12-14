# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for the job bundles deadline.max_submitter.vray_standalone_submitter writes.

The module uses bare imports that only resolve inside 3ds Max, so it is loaded from its source
file with the 3ds Max and Qt imports replaced by stubs. The job templates, the embedded scripts
and the settings class are the real ones.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
import yaml

from deadline.client.job_bundle.submission import AssetReferences
from deadline.client.ui.dialogs._types import JobBundlePurpose
from deadline.max_submitter.utilities import vrscene_job_submission
from deadline.max_submitter.vrscene_settings import VRSceneRenderSubmitterUISettings

_SOURCE_FILE = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "deadline"
    / "max_submitter"
    / "vray_standalone_submitter.py"
)

_HOST_REQUIREMENTS = {
    "attributes": [
        {"name": "attr.worker.os.family", "anyOf": ["windows"]},
        {"name": "attr.site", "anyOf": ["cloud"]},
    ],
    "amounts": [{"name": "amount.worker.vcpu", "min": 8}],
}


def _module(name: str, **attrs) -> ModuleType:
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


@pytest.fixture
def submitter():
    """Load vray_standalone_submitter.py with its 3ds Max-only imports stubbed."""
    stubs = {
        "ui.submit_dialog": _module("ui.submit_dialog", SubmitMaxJobToDeadlineDialog=MagicMock()),
        "ui.vray_standalone_tab": _module(
            "ui.vray_standalone_tab", VRayStandaloneSettingsWidget=MagicMock()
        ),
        "utilities.vrscene_job_submission": vrscene_job_submission,
        "utilities.vrscene_utils": _module(
            "utilities.vrscene_utils",
            export_vrscene_local=MagicMock(return_value=(True, "C:/out/scene.vrscene")),
            get_output_format_from_scene=MagicMock(return_value="png"),
            get_vrscene_filename=MagicMock(return_value="C:/out/scene.vrscene"),
            normalize_output_format=MagicMock(side_effect=lambda fmt: fmt),
            validate_vrscene_export_settings=MagicMock(return_value=[]),
        ),
        "utilities.vray_executable_utils": _module(
            "utilities.vray_executable_utils",
            get_vray_executable_path=MagicMock(return_value="C:/V-Ray/vray.exe"),
            get_3dsmax_executable_path=MagicMock(return_value="C:/3ds Max/3dsmaxcmd.exe"),
        ),
        "vrscene_settings": _module(
            "vrscene_settings", VRSceneRenderSubmitterUISettings=VRSceneRenderSubmitterUISettings
        ),
        "_version": _module("_version", version="0.0.0"),
    }
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location("_test_vray_standalone", _SOURCE_FILE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        yield module


def _settings(columns: int = 1, rows: int = 1) -> VRSceneRenderSubmitterUISettings:
    settings = VRSceneRenderSubmitterUISettings()
    settings.name = "job"
    settings.scene_file = "C:/scenes/scene.max"
    settings.output_path = "C:/out"
    settings.frame_list = "1-3"
    settings.image_width = 640
    settings.image_height = 480
    settings.vrscene_render_region_columns = columns
    settings.vrscene_render_region_rows = rows
    return settings


def _steps(bundle: Path) -> list:
    template = yaml.safe_load((bundle / "template.yaml").read_text(encoding="utf8"))
    return template["steps"]


_BUNDLES = [
    pytest.param("_create_vrscene_render_job_bundle", 1, id="render"),
    pytest.param("_create_vrscene_render_job_bundle", 2, id="render-tiles"),
    pytest.param("_create_combined_export_render_job_bundle", 1, id="export-and-render"),
    pytest.param("_create_combined_export_render_job_bundle", 2, id="export-and-render-tiles"),
]


class TestHostRequirements:
    """The V-Ray Export route dropped the Host requirements tab value: neither V-Ray job bundle
    wrote hostRequirements, so the job ran on every fleet (review comment on #322)."""

    @pytest.mark.parametrize("builder, tiles", _BUNDLES)
    def test_every_step_gets_the_host_requirements(self, submitter, tmp_path, builder, tiles):
        getattr(submitter, builder)(
            tmp_path,
            _settings(columns=tiles),
            "C:/out/scene.vrscene",
            1,
            3,
            [],
            AssetReferences(),
            host_requirements=_HOST_REQUIREMENTS,
        )

        steps = _steps(tmp_path)
        # Tiles add a merge step, and the farm-export bundle adds the export step.
        assert len(steps) >= (2 if tiles > 1 else 1)
        assert [step["hostRequirements"] for step in steps] == [_HOST_REQUIREMENTS] * len(steps)

    @pytest.mark.parametrize("builder, tiles", _BUNDLES)
    def test_no_host_requirements(self, submitter, tmp_path, builder, tiles):
        getattr(submitter, builder)(
            tmp_path,
            _settings(columns=tiles),
            "C:/out/scene.vrscene",
            1,
            3,
            [],
            AssetReferences(),
        )

        assert all("hostRequirements" not in step for step in _steps(tmp_path))

    @pytest.mark.parametrize("export_mode", [1, 2], ids=["local-export", "farm-export"])
    def test_callback_writes_the_host_requirements(self, submitter, tmp_path, export_mode):
        settings = _settings()
        settings.export_mode = export_mode

        with patch.object(VRSceneRenderSubmitterUISettings, "save_sticky_settings"):
            submitter.on_create_vrscene_job_bundle_callback(
                MagicMock(),
                str(tmp_path),
                settings,
                [],
                AssetReferences(),
                _HOST_REQUIREMENTS,
                purpose=JobBundlePurpose.EXPORT,
            )

        steps = _steps(tmp_path)
        assert steps
        assert all(step["hostRequirements"] == _HOST_REQUIREMENTS for step in steps)
