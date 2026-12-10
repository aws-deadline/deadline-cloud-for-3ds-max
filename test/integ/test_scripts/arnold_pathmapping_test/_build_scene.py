# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Runs inside 3ds Max (3dsmaxbatch). Builds the Arnold path mapping test scene under root:

    root/scene/arnold.max            the scene, rendered with Arnold
    root/assets/tex/green.bmp        emission map on a plane that fills the frame
    root/assets/vdb/smoke_000N.vdb   frames 1-3 of the sequence an Arnold Volume reads

The test moves root away before rendering, so the job only finds the texture and the VDB
through its path mapping rules. A texture Arnold can't open renders in its red error colour,
which is why the texture is green. The VDB files are empty: the test checks that the volume is
pointed at the mapped file, not what Arnold draws from it.

The Arnold RenderView is left on, as it is in a new scene: the adaptor has to turn it off, or
3ds Max crashes when it renders without an interactive desktop. The license check is skipped so
the render doesn't need an Arnold license.
"""

import json
import os
import struct
import traceback

from pymxs import runtime as rt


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


def main(root: str, result_file: str) -> None:
    result: dict = {}
    try:
        if not any(str(c) == "Arnold" for c in rt.RendererClass.classes):
            result["skip"] = "Arnold (MAXtoA) isn't installed"
            return
        rt.resetMaxFile(rt.name("noPrompt"))
        rt.animationRange = rt.interval(1, 3)
        rt.renderers.current = rt.Arnold()
        renderer = rt.renderers.current
        renderer.skip_license_check = True
        renderer.abort_on_error = False
        try:
            result["use_render_view"] = bool(renderer.use_render_view)
        except Exception:
            # MAXtoA versions without the Arnold RenderView setting.
            result["use_render_view"] = None

        assets = os.path.join(root, "assets")
        texture = _write_bmp(os.path.join(assets, "tex", "green.bmp"), (0, 255, 0))
        plane = rt.Plane(length=400, width=400)
        material = rt.PhysicalMaterial()
        material.base_color = rt.Color(0, 0, 0)
        material.reflectivity = 0.0
        material.emission = 1.0
        material.emit_color_map = rt.Bitmaptexture(filename=texture)
        plane.material = material

        frames = []
        for frame in (1, 2, 3):
            path = os.path.join(assets, "vdb", f"smoke_{frame:04d}.vdb")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").close()
            frames.append(path)
        volume = rt.Arnold_Volume_Object()
        volume.VDBFile = frames[0]
        volume.Animated = True
        volume.AnimSequenceStart = 1
        volume.AnimSequenceEnd = 3

        cam = rt.Freecamera(position=rt.Point3(0, 0, 300))
        cam.name = "Cam"
        rt.renderWidth = 32
        rt.renderHeight = 32

        scene_dir = os.path.join(root, "scene")
        os.makedirs(scene_dir, exist_ok=True)
        result["scene"] = os.path.join(scene_dir, "arnold.max")
        result["texture"] = texture
        result["vdb"] = frames[0]
        result["saved"] = bool(rt.saveMaxFile(result["scene"], quiet=True))
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        with open(result_file, "w", encoding="utf8") as fh:
            json.dump(result, fh, indent=1)


if __name__ == "__main__":
    opts = rt.maxops.mxsCmdLineArgs
    main(
        os.path.normpath(str(opts[rt.name("root")])),
        os.path.normpath(str(opts[rt.name("result_file")])),
    )
