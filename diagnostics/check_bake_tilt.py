"""Steep normals must survive the bake.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_bake_tilt.py

Cycles bends a Principled normal steeper than 45 degrees back toward the surface so that
reflections stay valid, and a NORMAL bake records the bent value (70 came out as 56.3 in
Blender 5.2.6). Deep wrinkles and scale edges were flattened by this.
"""
import sys
from pathlib import Path

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bake_layers


def baked_tilt(degrees):
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 1
    for old in list(bpy.data.objects):
        bpy.data.objects.remove(old)
    bpy.ops.mesh.primitive_plane_add()
    plane = bpy.context.object
    mat = bpy.data.materials.new('Tilt')
    mat.use_nodes = True
    plane.data.materials.append(mat)
    tree = mat.node_tree
    bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
    # Offset the geometry normal. A constant input would be folded away by Cycles.
    geometry = tree.nodes.new('ShaderNodeNewGeometry')
    tilt = tree.nodes.new('ShaderNodeVectorMath')
    angle = np.radians(degrees)
    tilt.inputs[1].default_value = (np.sin(angle), 0, np.cos(angle) - 1)
    tree.links.new(geometry.outputs['Normal'], tilt.inputs[0])
    tree.links.new(tilt.outputs[0], bsdf.inputs['Normal'])
    bake_layers.use_diffuse_surface(tree)
    image = bpy.data.images.new('Tilt', 16, 16, float_buffer=True, is_data=True)
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = image
    tree.nodes.active = target
    bpy.context.view_layer.update()
    assert bpy.ops.object.bake(type='NORMAL', normal_space='TANGENT', use_clear=True) == {'FINISHED'}
    pixels = np.empty(16 * 16 * 4, dtype='f')
    image.pixels.foreach_get(pixels)
    x, y, z = pixels.reshape(-1, 4)[136, :3] * 2 - 1
    return float(np.degrees(np.arctan2(np.hypot(x, y), z)))


failed = []
for wanted in (20, 44, 50, 60, 70):
    got = baked_tilt(wanted)
    print(f"TILT {wanted} baked {got:.2f}", flush=True)
    if abs(got - wanted) > .1:
        failed.append(wanted)
if failed:
    raise SystemExit(f"Bake changed the tilt of {failed}")
print("TILT OK")
