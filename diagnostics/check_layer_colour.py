"""Swatch colours must be read as sRGB, in the baker's OSL stack as in the live BOX stack.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_layer_colour.py

The OSL stack used the raw bytes of the diffuse and remap textures as linear values. On
Deinosuchus capture 24480 the finished colour came out about 14/255 too bright. One flat layer
on a plane shows the same error without any game files.

A repeating swatch must also have no seam. The OSL stack blended each repeat's outer half texel with
black, which drew thin dark lines across the colour and roughness maps.
"""
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

root = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(root), str(root / 'vendor')]
import blender_layer_nodes as nodes

BYTE = 188                                     # 0.5029 once decoded, 0.7373 if read raw
EXPECTED = ((BYTE / 255 + .055) / 1.055) ** 2.4


def flat(path, width, height, value):
    image = bpy.data.images.new(path.stem, width, height)
    image.colorspace_settings.name = 'Non-Color'
    image.pixels.foreach_set(np.tile(np.float32([value] * 3 + [1]), width * height))
    image.filepath_raw, image.file_format = str(path), 'PNG'
    image.save()
    return str(path)


def measure(backend, remap, folder):
    paths = {'pDiffuseTexture': flat(folder / f'd{backend}{remap}.png', 512, 512, BYTE / 255)}
    if remap:
        paths['pRemapTexture'] = flat(folder / f'r{backend}{remap}.png', 32, 16, BYTE / 255)
    flat(folder / 'test.playered_blendweights_[00]_R.png', 512, 512, 1.)
    return float(bake(backend, paths, {'pRemapLutIndex': [3. if remap else -1.]}, folder, 'Albedo', 8)
                 [2:6, 2:6].mean())


def seam(backend, projected, output, folder):
    """How far a flat swatch, repeated 9 times, strays from flat."""
    path = flat(folder / 'repeat.png', 512, 512, .7)
    pixels = bake(backend, {'pDiffuseTexture': path, 'pPackedTexture': path},
                  {'pUVTile': [9., 9.], 'pUVEnableProjection': [float(projected)]}, folder, output, 1000)
    return float(np.ptp(pixels[2:-2, 2:-2]))


def bake(backend, paths, params, folder, output_name, size):
    nodes._slice_path = lambda layer, slot, suffix='': paths.get(slot)
    layer = {'layer_no': 1, 'swatch': 'Test', 'used': True, 'blend_texture': 0, 'blend_channel': 'R',
             'slices': {}, 'params': params}
    mat = nodes.build([layer], str(folder), 'test', mat_name=f'Test{backend}', layer_backend=backend)
    tree = mat.node_tree
    emission = tree.nodes.new('ShaderNodeEmission')
    output = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL')
    tree.links.new(tree.nodes[mat['jwe3_last_layer']].outputs[output_name], emission.inputs['Color'])
    tree.links.new(emission.outputs[0], output.inputs['Surface'])
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = bpy.data.images.new('target', size, size, float_buffer=True, is_data=True)
    tree.nodes.active = target
    plane.data.materials.clear()
    plane.data.materials.append(mat)
    bpy.ops.object.bake(type='EMIT')
    pixels = np.empty(size * size * 4, dtype='f')
    target.image.pixels.foreach_get(pixels)
    return pixels.reshape(size, size, 4)[..., :3]


scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.shading_system = True
scene.cycles.samples = 1
bpy.ops.object.select_all(action='DESELECT')
bpy.ops.mesh.primitive_plane_add()
plane = bpy.context.object
plane.data.uv_layers[0].name = 'UV0'
wrong = []
with tempfile.TemporaryDirectory() as temp:
    for backend in ('BOX', 'OSL'):
        for remap in (False, True):
            got = measure(backend, remap, Path(temp))
            print(f"{backend} remap={remap}: {got:.4f}, expected {EXPECTED:.4f}")
            if abs(got - EXPECTED) > .004:
                wrong.append(f"{backend} remap={remap}")
    seams = []
    for backend in ('BOX', 'OSL'):
        for projected in (False, True):
            for output in ('Albedo', 'Rough'):
                got = seam(backend, projected, output, Path(temp))
                print(f"{backend} projected={projected} {output}: flat swatch varies by {got:.4f}")
                if got > .004:
                    seams.append(f"{backend} projected={projected} {output}")
assert not wrong, "layer colour is not decoded from sRGB: " + ", ".join(wrong)
assert not seams, "dark lines where a swatch repeats: " + ", ".join(seams)
print("check_layer_colour ok")
