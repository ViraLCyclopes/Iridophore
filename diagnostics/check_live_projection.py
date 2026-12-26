"""The live layers must place, turn and stretch a swatch as the game does, on every side of the body.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_live_projection.py

The live stack turned a projected layer once about the vertical axis and let Blender's BOX mode split
the result into three planes. The shader splits first and turns each plane. On an animal's flank a
layer turned by 106 degrees kept only cos(106) of its detail along the body, so round scales became
long bands. The baker's OSL stack follows the shader, so a ball must look the same through both. Roughness is
compared because it holds plain values: the two stacks mix sRGB colours in a different order.

Heights are stored from -1 to 1. The live stack read them as 0 to 1, so its relief had half the
game's strength, and it left out the material's own height scale.
"""
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

root = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(root), str(root / 'vendor')]
import blender_layer_nodes as nodes

SIZE = 256
CASES = {'plain': {}, 'uneven tile': {'pUVTile': [3., 2.]}, 'turned': {'pUVRotationAngle': [-.59]},
         'all of it': {'pUVTile': [3., 2.], 'pUVRotationAngle': [-.59], 'pUVOffset': [.13, .27],
                       'pUVRotationPosition': [.2, .4]}}


def swatch(path):
    """A smooth repeating pattern that looks different when turned or mirrored."""
    y, x = np.mgrid[:512, :512] / 512 * 2 * np.pi
    pixels = np.ones((512, 512, 4), 'f')
    pixels[..., :3] = (.5 + .2 * np.sin(x) + .15 * np.sin(y + .7) + .1 * np.sin(x + 2 * y))[..., None]
    image = bpy.data.images.new(path.stem, 512, 512)
    image.colorspace_settings.name = 'Non-Color'
    image.pixels.foreach_set(pixels.ravel())
    image.filepath_raw, image.file_format = str(path), 'PNG'
    image.save()
    return str(path)


def bake(backend, params, folder, paths, output_name='Rough'):
    nodes._slice_path = lambda layer, slot, suffix='': paths.get(slot)
    layer = {'layer_no': 1, 'swatch': 'Test', 'used': True, 'blend_texture': 0, 'blend_channel': 'R',
             'slices': {}, 'params': {'pUVTile': [2., 2.], 'pRemapLutIndex': [-1.], **params}}
    mat = nodes.build([layer], str(folder), 'test', mat_name=f'Test{backend}', layer_backend=backend)
    tree = mat.node_tree
    emission = tree.nodes.new('ShaderNodeEmission')
    output = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL')
    tree.links.new(tree.nodes[mat['jwe3_last_layer']].outputs[output_name], emission.inputs['Color'])
    tree.links.new(emission.outputs[0], output.inputs['Surface'])
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = bpy.data.images.new('target', SIZE, SIZE, float_buffer=True, is_data=True)
    tree.nodes.active = target
    ball.data.materials.clear()
    ball.data.materials.append(mat)
    bpy.ops.object.bake(type='EMIT', margin=0)
    pixels = np.empty(SIZE * SIZE * 4, 'f')
    target.image.pixels.foreach_get(pixels)
    return pixels.reshape(SIZE, SIZE, 4)[..., :3]


def inside(pixels):
    """Pixels baked from the ball (the pattern is never black), without the two outermost rows of each UV island."""
    seen = pixels.max(-1) > 0
    for _ in range(2):
        seen = seen & np.roll(seen, 1, 0) & np.roll(seen, -1, 0) & np.roll(seen, 1, 1) & np.roll(seen, -1, 1)
    return seen


scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.device = 'CPU'
scene.cycles.shading_system = True
scene.cycles.samples = 1
bpy.ops.object.select_all(action='DESELECT')
# A rounded cube: a UV sphere's poles pinch the UVs, and each stack filters those its own way.
bpy.ops.mesh.primitive_cube_add()
ball = bpy.context.object
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.subdivide(number_cuts=15)
bpy.ops.object.mode_set(mode='OBJECT')
for vertex in ball.data.vertices:
    vertex.co.normalize()
bpy.ops.object.shade_smooth()
ball.data.uv_layers[0].name = 'UV0'

wrong = []
with tempfile.TemporaryDirectory() as temp:
    folder = Path(temp)
    pattern = swatch(folder / 'pattern.png')
    white = bpy.data.images.new('white', 1024, 1024)      # small masks fade at the edge
    white.pixels.foreach_set(np.ones(1024 * 1024 * 4, 'f'))
    white.filepath_raw, white.file_format = str(folder / 'test.playered_blendweights_[00]_R.png'), 'PNG'
    white.save()
    for projected in (True, False):
        for name, params in CASES.items():
            params = dict(params, pUVEnableProjection=[float(projected)])
            live = bake('BOX', params, folder, {'pPackedTexture': pattern})
            game = bake('OSL', params, folder, {'pPackedTexture': pattern})
            error = np.abs(live - game).max(-1)[inside(game)]
            label = f"{'projected' if projected else 'UV'}, {name}"
            assert error.size > SIZE * SIZE / 5, "the ball did not bake"
            print(f"{label}: median difference {np.median(error):.4f}, 99% within {np.percentile(error, 99):.4f}")
            if np.percentile(error, 99) > .03:
                wrong.append(label)
    # Two planes at once compete by height in the shader, which the live stack only averages.
    nodes._layered_float = lambda path, name: .8
    params = {'pUVEnableProjection': [0.], 'pHeightScale': [40.], 'pHeightOffset': [30.]}
    live, game = [bake(backend, params, folder, {'pHeightTexture': pattern}, 'Height') for backend in ('BOX', 'OSL')]
    here = np.abs(game).max(-1) > 0
    error = np.abs(live - game).max(-1)[here]
    print(f"height: range {game[here].min():.3f} to {game[here].max():.3f}, 99% within {np.percentile(error, 99):.4f}")
    if np.ptp(game[here]) < 1 or np.percentile(error, 99) > .01 * np.ptp(game[here]):
        wrong.append("height")
assert not wrong, "the live layers do not match the shader: " + "; ".join(wrong)
print("check_live_projection ok")
