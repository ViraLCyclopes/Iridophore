import json
import os
import sys

import bpy


repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
vendor_dir = os.path.join(repo, "vendor")
for path in (vendor_dir, repo):
    if path not in sys.path:
        sys.path.insert(0, path)

import blender_layer_nodes as bln


source_dir = (
    r"D:\JWE2 Stuff\Personal Mods\JWE3\Images and Models\Dinosaurs"
    r"\Land (Base)\Deinosuchus\Female"
)
with open(os.path.join(repo, "LayerJSON", "Deinosuchus_Female.json"), encoding="utf-8") as stream:
    layers = json.load(stream)["layers"]

old_material = bpy.data.materials["JWE3_Deino_OSL_MaskWrapFixed"]
position_scale = float(old_material.get("jwe3_projection_position_scale", 1.0))
position_center = tuple(old_material.get("jwe3_projection_position_center", (0.0, 0.0, 0.0)))
material = bln.build(
    layers,
    source_dir,
    "deinosuchus_female",
    mat_name="JWE3_Production_Native_Test",
    bump_distance=1.0,
    fgm_path=os.path.join(source_dir, "deinosuchus_female.fgm"),
    projection_position_scale=position_scale,
    projection_position_center=position_center,
    layer_backend="OSL",
)

obj = bpy.data.objects["deinosuchus_female_L0: "]
obj.data.materials[0] = material
scene = bpy.context.scene
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = os.path.join(
    repo, "diagnostics", "renders", "deinosuchus_52_production_native_build.png"
)
scene.cycles.samples = 4
scene.cycles.use_denoising = False
bpy.ops.render.render(write_still=True)
