# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Runs inside 3ds Max (3dsmaxbatch). Builds a scene in work_dir, opens the submitter, sets the Host
requirements tab, exports a job bundle through the dialog's own callback (the call that Export
bundle and Submit make), then reopens the submitter. Writes what it saw to result_file as JSON
for test_3dsmax_submitter_fixes.py to check.

The scene is built here rather than checked in, so the test runs on every 3ds Max version:
- a plane with a bitmap texture,
- an Arnold Volume reading frame 1 of a three-frame VDB sequence (when MAXtoA is installed),
- a tyCache object reading one partition of a partitioned PRT sequence, only when the test run
  asks for the tyFlow test (DEADLINE_TEST_TYFLOW=1) and tyFlow is installed,
- a render output path, which must not be attached as an input.
Cache files only need to exist for these checks, so they are written as empty files.
"""

import json
import os
import struct
import traceback

from pymxs import runtime as rt


def _touch(path: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").close()
    return path


def _write_bmp(path: str, rgb: tuple, size: int = 8) -> str:
    """Writes a solid-colour 24-bit BMP."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    row = bytes([rgb[2], rgb[1], rgb[0]]) * size + b"\x00" * ((4 - (size * 3) % 4) % 4)
    pixels = row * size
    header = struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, size, size, 1, 24, 0, len(pixels), 2835, 2835, 0, 0)
    with open(path, "wb") as fh:
        fh.write(header + info + pixels)
    return path


def _class_loaded(superclass: str, name: str) -> bool:
    return any(str(c).lower() == name.lower() for c in getattr(rt, superclass).classes)


def _build_scene(work_dir: str, result: dict) -> str:
    scene_dir = os.path.join(work_dir, "scene")
    assets = os.path.join(work_dir, "assets")
    rt.resetMaxFile(rt.name("noPrompt"))
    rt.animationRange = rt.interval(1, 3)

    plane = rt.Plane(length=100, width=100)
    texture = _write_bmp(os.path.join(assets, "tex", "green.bmp"), (0, 255, 0))
    material = rt.StandardMaterial()
    material.diffuseMap = rt.Bitmaptexture(filename=texture)
    plane.material = material

    result["vdb_frames"] = [
        _touch(os.path.join(assets, "vdb", f"smoke_{frame:04d}.vdb")) for frame in (1, 2, 3)
    ]
    result["arnold_volume"] = _class_loaded("GeometryClass", "Arnold_Volume_Object")
    if result["arnold_volume"]:
        volume = rt.Arnold_Volume_Object()
        volume.VDBFile = result["vdb_frames"][0]

    result["tyflow"] = os.environ.get("DEADLINE_TEST_TYFLOW") == "1" and _class_loaded(
        "GeometryClass", "tyCache"
    )
    if result["tyflow"]:
        # File names as tyFlow's Particle Export operator writes a PRT sequence in two partitions.
        cache_dir = os.path.join(assets, "prt")
        result["prt_files"] = [
            _touch(os.path.join(cache_dir, f"dust__part00{part}of002_0000{frame}.prt"))
            for part in (1, 2)
            for frame in (1, 2)
        ]
        reader = rt.tyCache()
        reader.filename = result["prt_files"][0]

    cam = rt.Freecamera(position=rt.Point3(0, 0, 200))
    cam.name = "Cam"
    result["render_output"] = os.path.join(scene_dir, "render", "beauty_####.exr")
    rt.rendOutputFilename = result["render_output"]
    rt.rendSaveFile = True

    os.makedirs(scene_dir, exist_ok=True)
    scene = os.path.join(scene_dir, "fixes.max")
    rt.saveMaxFile(scene, quiet=True)
    result["scene"] = scene
    return scene


def main(work_dir: str, result_file: str) -> None:
    result: dict = {}
    try:
        scene = _build_scene(work_dir, result)

        import deadline.max_submitter.max_render_submitter as max_render_submitter
        from deadline.client.ui.dataclasses import (
            CustomAttributeRequirement,
            CustomRequirements,
            HostRequirements,
            OsRequirements,
        )
        from deadline.client.ui.dialogs._types import JobBundlePurpose

        class _AnswerYes:
            """A warning box can't be answered in a batch session."""

            Yes, No = 1, 0
            warning = critical = information = question = staticmethod(lambda *a, **k: 1)

        max_render_submitter.QMessageBox = _AnswerYes

        widget = max_render_submitter.show_job_bundle_submitter()
        assert widget is not None, "the submitter did not open"
        result["auto_detected_inputs"] = sorted(
            widget.job_attachments.auto_detected_attachments.input_filenames
        )

        widget.host_requirements.set_requirements(
            HostRequirements(
                os_requirements=OsRequirements(operating_systems=["windows"]),
                custom_requirements=CustomRequirements(
                    attributes=[
                        CustomAttributeRequirement(name="site", option="anyOf", values=["cloud"])
                    ]
                ),
            )
        )
        result["requirements"] = widget.host_requirements.get_requirements()

        settings = widget.job_settings_type()
        widget.shared_job_settings.update_settings(settings)
        widget.job_settings.update_settings(settings)
        settings.include_adaptor_wheels = False
        bundle_dir = os.path.join(work_dir, "bundle")
        os.makedirs(bundle_dir, exist_ok=True)
        # The callback is called exactly as SubmitJobToDeadlineDialog calls it for Export bundle:
        # the Host requirements tab value is its 6th positional argument.
        widget.on_create_job_bundle_callback(
            widget,
            bundle_dir,
            settings,
            widget.shared_job_settings.get_parameters(),
            widget.job_attachments.get_asset_references(),
            result["requirements"],
            purpose=JobBundlePurpose.EXPORT,
        )
        result["bundle_dir"] = bundle_dir

        sticky_file = os.path.splitext(scene)[0] + ".deadline_render_settings.json"
        with open(sticky_file, encoding="utf8") as fh:
            result["sticky_host_requirements"] = json.load(fh).get("host_requirements", "<absent>")
        widget.close()

        reopened = max_render_submitter.show_job_bundle_submitter()
        result["reopened_requirements"] = reopened.host_requirements.get_requirements()
        reopened.close()
    except Exception:
        result["error"] = traceback.format_exc()

    with open(result_file, "w", encoding="utf8") as fh:
        json.dump(result, fh, indent=1, default=str)


if __name__ == "__main__":
    opts = rt.maxops.mxsCmdLineArgs
    main(
        os.path.normpath(str(opts[rt.name("work_dir")])),
        os.path.normpath(str(opts[rt.name("result_file")])),
    )
