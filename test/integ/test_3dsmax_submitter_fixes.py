# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Integration tests for the job bundle the submitter exports: host requirements, auto-detected
cache files and render outputs.

One 3ds Max session (test_scripts/submitter_fixes_test/_test_max.py) builds a scene, exports a
bundle through the submitter dialog's own callback and reopens the dialog. Each test checks one
behavior in what that session recorded, so one 3ds Max start covers them all.

The tyCache test needs tyFlow, a third-party plugin that CI machines don't have, so it is skipped
unless DEADLINE_TEST_TYFLOW=1 is set. Developers with tyFlow installed set it to run the test.
"""

import json
import os
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from deadline.max_adaptor.executable_handler import MaxExecutableHandler

from .helpers.test_runners import run_command
from .test_const import ASSET_REFERENCES, TEMPLATE

_SCRIPT = Path(__file__).parent / "test_scripts" / "submitter_fixes_test" / "_test_max.py"

# Read by the 3ds Max script too, through the environment it inherits.
_RUN_TYFLOW_TESTS = os.environ.get("DEADLINE_TEST_TYFLOW") == "1"


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


@pytest.fixture(scope="module")
def session(setup_max_executable, tmp_path_factory) -> Dict[str, Any]:
    """Runs the submitter script in 3ds Max once and returns what it recorded."""
    work_dir = tmp_path_factory.mktemp("submitter_fixes")
    result_file = work_dir / "result.json"
    # The submitter modules import each other by bare name, as they do inside 3ds Max, so 3ds Max
    # gets their folder on PYTHONPATH. The change is undone after the run, so later tests in this
    # pytest process don't inherit it.
    submitter_path = str(Path(__file__).resolve().parents[2] / "src" / "deadline" / "max_submitter")
    entries = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    with pytest.MonkeyPatch.context() as monkeypatch:
        if submitter_path not in entries:
            monkeypatch.setenv("PYTHONPATH", os.pathsep.join(entries + [submitter_path]))
        # -mxsString values are read as MAXScript string literals, so a backslash path can lose
        # characters ("\\result.json" starts with the escape "\\r"). Forward slashes avoid that.
        run_command(
            [
                MaxExecutableHandler().max_executable.full_path,
                str(_SCRIPT),
                "-mxsString",
                f"work_dir:{work_dir.as_posix()}",
                "-mxsString",
                f"result_file:{result_file.as_posix()}",
                "-v",
                "5",
            ]
        )
    assert result_file.exists(), "the 3ds Max script didn't write its result"
    result = json.loads(result_file.read_text(encoding="utf8"))
    assert "error" not in result, result["error"]

    bundle_dir = Path(result["bundle_dir"])
    result["template"] = yaml.safe_load((bundle_dir / TEMPLATE).read_text(encoding="utf8"))
    references = yaml.safe_load((bundle_dir / ASSET_REFERENCES).read_text(encoding="utf8"))
    result["bundle_inputs"] = {
        _norm(p) for p in references["assetReferences"]["inputs"]["filenames"]
    }
    result["auto_detected"] = {_norm(p) for p in result["auto_detected_inputs"]}
    return result


@pytest.mark.submitter
class TestSubmitterFixes:
    def test_host_requirements_reach_the_job(self, session: Dict[str, Any]) -> None:
        """GitHub issue #318: the Host requirements tab value must reach every step."""
        requirements = session["requirements"]
        assert requirements, "the Host requirements tab returned no requirements"
        steps = session["template"]["steps"]
        assert steps
        for step in steps:
            assert step.get("hostRequirements") == requirements, step["name"]

    def test_host_requirements_restored_on_reopen(self, session: Dict[str, Any]) -> None:
        """GitHub issue #319: the tab keeps its values when the submitter opens again."""
        assert session["sticky_host_requirements"] == session["requirements"]
        assert session["reopened_requirements"] == session["requirements"]

    def test_render_output_is_not_attached(self, session: Dict[str, Any]) -> None:
        output = _norm(session["render_output"])
        assert output not in session["auto_detected"]
        assert output not in session["bundle_inputs"]

    def test_every_frame_of_a_cache_sequence_is_attached(self, session: Dict[str, Any]) -> None:
        """3ds Max reports one frame of a VDB sequence; the job needs all of them."""
        if not session["arnold_volume"]:
            pytest.skip("Arnold (MAXtoA) isn't installed, so the scene has no VDB volume")
        frames = {_norm(p) for p in session["vdb_frames"]}
        assert frames <= session["auto_detected"]
        assert frames <= session["bundle_inputs"]

    @pytest.mark.skipif(
        not _RUN_TYFLOW_TESTS, reason="needs tyFlow; set DEADLINE_TEST_TYFLOW=1 to run it"
    )
    def test_tycache_files_are_attached(self, session: Dict[str, Any]) -> None:
        """Every partition and frame of the PRT sequence a tyCache object reads."""
        assert session["tyflow"], "DEADLINE_TEST_TYFLOW=1 is set, but 3ds Max didn't load tyFlow"
        files = {_norm(p) for p in session["prt_files"]}
        assert files <= session["auto_detected"]
        assert files <= session["bundle_inputs"]
