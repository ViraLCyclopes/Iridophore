"""Blender -b live.blend -P bake_layer_normal.py -- output.png [--size 4096]

For the Deinosuchus Surface Detail or Acrocanthosaurus Live Layers scenes.
Runs only in background. The source blend is never saved.
"""
import argparse
from pathlib import Path
import sys

import bpy
import numpy as np


def bake(path, size):
    if not bpy.app.background or path.exists() or path.suffix.lower() != ".png":
        raise ValueError("Use background Blender and a new PNG path")
    scene = bpy.context.scene
    scene.frame_set(1)
    obj, = [o for o in scene.objects if o.type == "MESH" and o.active_material
            and o.active_material.node_tree and "JWE3 Layer Height Normal" in o.active_material.node_tree.nodes]
    tree = obj.active_material.node_tree
    mesh = obj.data
    uv = mesh.uv_layers["UV0"]
    coords = np.empty(2 * len(mesh.loops), dtype=np.float32)
    uv.data.foreach_get("uv", coords)
    if coords.min() < 0 or coords[1::2].max() > 1 or coords[::2].max() > 2:
        raise ValueError("Expected UV0 in the first one or two horizontal tiles")
    if coords[::2].max() > 1:
        uv = mesh.uv_layers.new(name="LayerBake")
        coords[::2] *= .5
        uv.data.foreach_set("uv", coords)
        print("Reapply with LayerBake (UV0 U divided by two)")
    mesh.uv_layers.active = uv
    uv.active_render = True
    mesh.update()
    bpy.ops.object.select_all(action="DESELECT")
    obj.hide_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.shading_system = True
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    image = bpy.data.images.new("Layer normal", size, size, alpha=False, float_buffer=True, is_data=True)
    image.colorspace_settings.name = "Non-Color"
    target = tree.nodes.new("ShaderNodeTexImage")
    target.image = image
    tree.nodes.active = target
    result = bpy.ops.object.bake(type="NORMAL", normal_space="TANGENT", normal_r="POS_X",
                                 normal_g="POS_Y", normal_b="POS_Z", uv_layer=uv.name,
                                 use_selected_to_active=False, use_clear=True, margin=12, margin_type="EXTEND")
    if result != {"FINISHED"}:
        raise RuntimeError(result)
    settings = scene.render.image_settings
    settings.file_format = "PNG"
    settings.color_mode = "RGB"
    settings.color_depth = "16"
    scene.view_settings.view_transform = "Raw"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0
    scene.view_settings.gamma = 1
    scene.render.dither_intensity = 0
    image.save_render(str(path), scene=scene)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--size", type=int, default=4096)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:])
    bake(args.path.resolve(), args.size)
