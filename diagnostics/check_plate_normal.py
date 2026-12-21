"""Run with Blender -b and -P against the Deinosuchus Plate Comparison file."""
import tempfile
from pathlib import Path

import bpy
import numpy as np


def check(folder):
    scene = bpy.context.scene
    scene.frame_set(1)
    obj = bpy.data.objects["deinosuchus_female_L0: "]
    tree = obj.active_material.node_tree
    base = tree.nodes["Group"]
    group = base.node_tree
    assert abs(group["jwe3_normal_contrast"] - .22) < 1e-6
    normal = next(n for n in group.nodes if n.type == "NORMAL_MAP")
    sep = next(n for n in group.nodes if n.type == "SEPARATE_COLOR"
               and "basenormaltexture_RG" in n.inputs[0].links[0].from_node.image.name)
    group.links.remove(sep.inputs[0].links[0])
    output = next(n for n in group.nodes if n.type == "GROUP_OUTPUT")
    group.links.new(normal.inputs["Color"].links[0].from_socket, output.inputs["Normal"])
    emission = tree.nodes.new("ShaderNodeEmission")
    tree.links.new(base.outputs["Normal"], emission.inputs[0])
    tree.links.new(emission.outputs[0], tree.nodes["Material Output"].inputs[0])
    scene.render.resolution_x = scene.render.resolution_y = 8
    scene.render.resolution_percentage = 100
    scene.camera.data.lens = 300
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    for r, g in [(127, 127), (193, 99), (95, 191), (231, 233)]:
        sep.inputs[0].default_value = (r/255, 1-g/255, 0, 1)
        scene.render.filepath = str(Path(folder) / "normal.exr")
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(scene.render.filepath, check_existing=False)
        actual = np.array(img.pixels[:]).reshape(-1, 4)[:, :3].mean(axis=0)*2 - 1
        bpy.data.images.remove(img)
        xy = np.array([r, g])/255 * 2.007874011993408 - .9999846816062927
        expected = np.array([xy[0], -xy[1], .78 * np.sqrt(max(0, 1 - xy @ xy))])
        expected /= np.linalg.norm(expected)
        print(r, g, "maximum channel error", abs(actual - expected).max())
        np.testing.assert_allclose(actual, expected, atol=1e-5)


if __name__ == "__main__":
    assert bpy.app.background
    with tempfile.TemporaryDirectory() as folder:
        check(folder)
