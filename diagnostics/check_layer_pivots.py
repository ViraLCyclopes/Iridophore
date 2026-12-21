"""Run with Blender -b --factory-startup --python-exit-code 1 -P diagnostics/check_layer_pivots.py."""
import json
import math
from pathlib import Path
import sys
import tempfile

import bpy

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root / "vendor")]
import blender_layer_nodes as layers


def probe():
    # Shader 0300, projected %941-%972 and mesh %1834-%1850 (zero extra UV offset).
    # Exercise both branches at each angle so a common pivot cannot pass.
    body = ["shader PivotProbe(output color Result = color(0)) {",
            "float uu, vv; float err = 0.0;"]
    data = json.loads((root / "LayerJSON/Deinosuchus_Female.json").read_text())
    # Captured half-float height values from frame 13174 (layers 6 and 10).
    for index, scale, offset in ((5, 0.0200042724609375, 0.0),
                                 (9, 0.00800323486328125, -0.005001068115234375)):
        params = data["layers"][index]["params"]
        tile = params["pUVTile"]
        assert layers._osl_height_params(params, tile) == (scale / max(tile), offset * 0.01)
        assert layers._osl_height_params(params, tile, 0.8) == (
            scale / max(tile) * 0.8, offset * 0.01 * 0.8)
    for sample, byte in ((-0.1, 0), (0.0039, 0), (0.5, 127), (0.9999, 254), (1.1, 255)):
        body.append(f"err = max(err, abs(mask_unorm8({sample}) - {byte}.0 / 255.0));")
    for layer in data["layers"]:
        p = layer["params"]
        angle = math.pi * p["pUVRotationAngle"][0]
        tu, tv = p["pUVTile"]
        ou, ov = p["pUVOffset"]
        pu, pv = 0.23, 0.71
        x, y = -0.137, 1.372
        for fn, shift in (("projected_uv", 0), ("layer_uv", -1)):
            a = (x - ou) * tu - pu + (0.02 if shift else 0)
            b = (y - ov) * tv - (pv + shift) - (0.03 if shift else 0)
            u = (a * math.cos(angle) - b * math.sin(angle) + pu) % 1
            v = (a * math.sin(angle) + b * math.cos(angle) + pv + (1 if not shift else -1)) % 1
            args = ", ".join(map(str, (x, y, ou, ov, tu, tv, pu, pv, angle)))
            warp = "vector(0.02,-0.03,0.0), " if shift else ""
            body.append(f"{fn}({warp}{args}, uu, vv);")
            body.append(f"err = max(err, max(abs(uu - {u}), abs(vv - {v})));")
    # Green is a sentinel against a failed shader returning all black.
    body.append("Result = color(err, 1.0, 0.0); }")
    return layers._OSL_COORDINATES + "\n".join(body)


def main():
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.shading_system = True
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = 8
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    scene.camera.location.z = 100
    scene.camera.rotation_euler = (math.pi, 0, 0)
    scene.world.use_nodes = True
    tree = scene.world.node_tree
    script = tree.nodes.new("ShaderNodeScript")
    script.mode = "INTERNAL"
    source = bpy.data.texts.new("PivotProbe.osl")
    source.write(probe())
    script.script = source
    script.update()
    tree.links.new(script.outputs["Result"], tree.nodes["Background"].inputs["Color"])
    tree.nodes["Background"].inputs["Strength"].default_value = 1.0
    with tempfile.TemporaryDirectory() as folder:
        scene.render.filepath = str(Path(folder) / "probe.exr")
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath)
        error, green = image.pixels[:2]
        assert abs(green - 1) < 1e-5 and error < 1e-5, (error, green)
        print("32 pivot, 5 mask and 2 height checks passed. Maximum shader error", error)


if __name__ == "__main__":
    main()
