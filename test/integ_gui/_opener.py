# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""Executed by GUI 3ds Max's -U PythonHost startup switch.

Only prepares the scene and opens the normal submitter entry point. The external
pytest process operates the dialog through Windows UI Automation.
"""

import os
import runpy
import sys
import traceback
from pathlib import Path


def main():
    status = Path(os.environ["MAX_GUI_STATUS_FILE"])
    try:
        expected = os.environ["MAX_GUI_PYTHON_VERSION"]
        actual = f"{sys.version_info.major}.{sys.version_info.minor}"
        if actual != expected:
            raise RuntimeError(f"Max embeds Python {actual}; test environment uses {expected}")

        # Keep Max's bundled Qt; expose the checked-out submitter and the test
        # environment's Deadline dependencies without installing into Max's Python.
        for path in reversed(os.environ["MAX_GUI_PYTHONPATH"].split(os.pathsep)):
            if path:
                sys.path.insert(0, path)
        import botocore
        from pymxs import runtime as rt

        if tuple(map(int, botocore.__version__.split(".")[:3])) < (1, 37, 5):
            raise RuntimeError("botocore >= 1.37.5 is required to disable host-prefix injection")

        scene = os.environ["MAX_GUI_SCENE_FILE"]
        if not rt.loadMaxFile(scene, quiet=True):
            raise RuntimeError(f"Could not open test scene: {scene}")
        output = Path(scene).parent / "renders"
        output.mkdir(exist_ok=True)
        rt.rendOutputFilename = str(output / "smoke_###.png")
        rt.saveMaxFile(scene, quiet=True)

        # Same run_ui.py entry point as AWSDeadline-SubmitToDeadlineCloud.mcr.
        entry = Path(os.environ["MAX_GUI_REPO_ROOT"]) / "src/deadline/max_submitter/run_ui.py"
        runpy.run_path(str(entry), run_name="__main__")
        loaded_file = sys.modules["max_render_submitter"].__file__
        if loaded_file is None:
            raise RuntimeError("Submitter module has no source file")
        loaded = Path(loaded_file).resolve()
        expected_source = entry.with_name("max_render_submitter.py").resolve()
        if loaded != expected_source:
            raise RuntimeError(f"Loaded submitter from {loaded}; expected {expected_source}")
        report = f"OK\nmax_version={rt.maxVersion()}\npython_version={actual}\n"
    except Exception:
        report = "ERROR\n" + traceback.format_exc()
    partial = status.with_suffix(".partial")
    partial.write_text(report, encoding="utf-8")
    partial.replace(status)


if __name__ == "__main__":
    main()
