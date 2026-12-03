# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Integration test for Arnold jobs on a worker: path mapping and rendering without a desktop.

A 3ds Max session (test_scripts/arnold_pathmapping_test/_build_scene.py) builds a scene whose
texture and VDB volume are in a separate folder. The scene and its files are then copied into a
session folder and the originals moved away, as job attachments leaves them on a worker, and the
adaptor renders a frame with the job's path mapping rules.
"""

import json
import shutil
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from deadline.max_adaptor.executable_handler import MaxExecutableHandler

from .helpers.test_runners import run_adaptor_test, run_command

_TEST_DIR = Path(__file__).parent / "test_scripts" / "arnold_pathmapping_test"


def _rule(source: Path, destination: Path) -> dict:
    return {
        "source_path_format": "WINDOWS",
        "source_path": str(source),
        "destination_path": str(destination),
    }


@pytest.mark.adaptor
@pytest.mark.pathmapping
def test_arnold_job_uses_mapped_texture_and_volume(setup_max_executable, tmp_path: Path) -> None:
    artist = tmp_path / "artist"
    result_file = tmp_path / "build.json"
    # -mxsString values are read as MAXScript string literals, so a backslash path can lose
    # characters ("\\result.json" starts with the escape "\\r"). Forward slashes avoid that.
    run_command(
        [
            MaxExecutableHandler().max_executable.full_path,
            str(_TEST_DIR / "_build_scene.py"),
            "-mxsString",
            f"root:{artist.as_posix()}",
            "-mxsString",
            f"result_file:{result_file.as_posix()}",
            "-v",
            "5",
        ]
    )
    build = json.loads(result_file.read_text(encoding="utf8"))
    if "skip" in build:
        pytest.skip(build["skip"])
    assert "error" not in build, build["error"]
    assert build["saved"]
    # A new scene has the Arnold RenderView on; the adaptor must turn it off itself.
    assert build["use_render_view"] in (True, None)

    session = tmp_path / "session"
    shutil.copytree(artist / "scene", session / "scene-root")
    shutil.copytree(artist / "assets", session / "asset-root")
    artist.rename(tmp_path / "artist-moved")
    rules = {
        "version": "pathmapping-1.0",
        "path_mapping_rules": [
            _rule(artist / "scene", session / "scene-root"),
            _rule(artist / "assets", session / "asset-root"),
        ],
    }

    output_dir = tmp_path / "output"
    output = run_adaptor_test(
        _TEST_DIR / "template.yaml",
        {
            "MaxSceneFile": str(session / "scene-root" / "arnold.max"),
            "State01_Frames": "2",
            "State01_ImageWidth": 32,
            "State01_ImageHeight": 32,
            "State01_OutputFilePath": str(output_dir),
            "State01_OutputFileName": "frame_####",
            "State01_OutputFileFormat": ".png",
        },
        path_mapping_rules=rules,
    )

    assert "Set ARNOLD_PATHMAP=" in output
    if build["use_render_view"]:
        assert "Turned off the Arnold RenderView for this render" in output
    for name in ("texture", "vdb"):
        original = Path(build[name])
        mapped = session / "asset-root" / original.relative_to(artist / "assets")
        assert f"Retargeted asset: {original} -> {mapped}" in output, name

    # The texture is green. A texture Arnold can't open renders in its red error colour, so
    # most of the frame has as much green as red only if Arnold read the mapped texture.
    frame = np.asarray(PIL.Image.open(output_dir / "frame_0002.png").convert("RGB"), dtype=float)
    red, green = frame[..., 0], frame[..., 1]
    found = green >= 0.7 * np.maximum(red, 1.0)
    assert found.mean() > 0.5, f"mean colour {frame.reshape(-1, 3).mean(axis=0)}"
