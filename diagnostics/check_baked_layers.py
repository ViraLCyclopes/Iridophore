"""The live material must take its layer colours from baked maps and still accept any skin.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_baked_layers.py -- <species folder> <LayerJSON> <baked normal.png> <skin.fgm> <pattern.fgm>

The PNG must be a colour bake made with that skin and pattern. With the maps in place the live
material, palette and pattern included, has to give the same colour as the finished base colour map.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

root = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(root), str(root / 'vendor')]
import jwe3_config
tools = str(jwe3_config.get('cobra_tools', required=True))
os.environ['JWE3_COBRA_TOOLS'] = tools
sys.path.insert(0, tools)
import bake_layers
import blender_layer_nodes as nodes
import blender_listener as live
from fgm_io import load_fgm
from generated.formats.ms2 import Ms2File
from preview_bridge import model_to_block

folder, layers, baked, skin, pattern = sys.argv[sys.argv.index('--') + 1:]
file = Ms2File()
file.load(str(Path(folder) / 'models.ms2'), read_editable=True)
part = max((p for i in file.model_infos if len(i.model.lods) for p in i.model.lods[0].objects),
           key=lambda p: p.mesh.tris_count)
prefix = part.material.name.lower()
bpy.ops.object.select_all(action='DESELECT')
obj, _ = bake_layers.make_mesh(part.mesh, bpy.context.scene)
block = model_to_block(load_fgm(skin), species='Test')


def build():
    assert live._build_on_object(obj.name, folder, prefix, layers) is not None
    assert live._grade_current(block)


def sources():
    """Which node feeds the base overlay, the roughness overlay and the palette."""
    mat = obj.active_material
    tree = mat.node_tree
    grade = next(n for n in tree.nodes if n.name.startswith('JWE3_Grade'))
    sockets = (tree.nodes[mat['jwe3_albedo_node']].inputs[7],
               tree.nodes['JWE3 Roughness Overlay'].inputs['LayerRoughness'],
               grade.inputs['Height'], grade.inputs['ColourWeight'])
    names = {socket.links[0].from_node.name for socket in sockets}
    assert len(names) == 1, names
    return names.pop()


build()
stack = sources()

with tempfile.TemporaryDirectory() as temp:
    alone = Path(temp) / 'alone.png'
    shutil.copy(baked, alone)
    ok, message = live.use_baked_normal(obj.name, str(alone), prefix)
    assert ok and sources() == stack, "a normal map without colour maps must leave the colours live"
    live.clear_baked_normal(obj.name)

    # A skin that changes a layer cannot be shown by maps baked for another skin.
    changed = Path(temp) / 'changed.fgm'
    text = Path(skin).read_text(encoding='utf-8')
    start = text.index('name="u_globalColourWeight6"')
    begin = text.index('<value>', start) + 7
    changed.write_text(text[:begin] + '0.11' + text[text.index('</value>', begin):], encoding='utf-8')
    live.use_baked_normal(obj.name, baked, prefix)
    assert live.baked_skin_warning(obj, str(changed)) == '', "an unknown bake skin gives no warning"
    obj['jwe3_baked_skin'] = skin
    assert live.baked_skin_warning(obj, skin) == ''
    assert 'layer 6' in live.baked_skin_warning(obj, str(changed))
    obj['jwe3_baked_skin'] = ''
    assert live.baked_skin_warning(obj, skin) == '', "this skin keeps the layers' own settings"
    assert 'layer 6' in live.baked_skin_warning(obj, str(changed)), "maps baked without a skin"
    obj['jwe3_baked_skin'] = skin
    records = [(tree, tree.pop('jwe3_layer')) for tree, _ in nodes.live_layers(obj.active_material)]
    assert live.baked_skin_warning(obj, str(changed)) == '', "a material from an older version has no record"
    for tree, record in records:
        tree['jwe3_layer'] = record

name = sources()
assert name != stack, "colour maps beside the normal must be used"
live.use_baked_normal(obj.name, baked, prefix)
assert sources() == name, "applying twice must not stack nodes"
assert live._grade_current(block) and sources() == name, "a new palette must keep the maps"
build()
assert sources() == name, "switching skins rebuilds the material and must keep the maps"

import variant_parts
fin = bpy.data.materials.new('Fin')
fin.use_nodes = True
_, _, height, weight = variant_parts.mirror_layer_chain(obj.active_material, fin)
assert {height.node.name, weight.node.name} == {variant_parts.MIRROR_PREFIX + name}, "fur and fins copy the body"

live.clear_baked_normal(obj.name)
assert sources() == stack and live.baked_skin_warning(obj, str(changed)) == ''
assert name not in obj.active_material.node_tree.nodes
build()
assert sources() == stack, "cleared maps must stay cleared"

live.use_baked_normal(obj.name, baked, prefix)
bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
ok, message = live.import_pattern(pattern)
assert ok, message
mat = obj.active_material
mat['jwe3_variant_path'] = skin
arguments = [os.path.normpath(value) for value in live.skin_arguments(mat, folder)]
assert arguments == ['--skin', os.path.normpath(skin), '--pattern', os.path.normpath(pattern)], arguments
assert live.skin_arguments(mat, str(Path(folder).parent)) == [], "another dinosaur's skin must not be baked"
assert live.skin_arguments(None, folder) == []
tree = mat.node_tree
# The game's albedo has no AO in it. The pattern sits after the AO node, so switch AO off in place.
next(n for n in tree.nodes if n.label == 'JWE3 AO').inputs['Factor'].default_value = 0
# The baker reads the exact packed UVs. Imported UVs are rounded, by up to a pixel at 4K.
for node in tree.nodes:
    if node.type == 'UVMAP':
        node.uv_map = 'JWE3_CapturedUV'
emission = tree.nodes.new('ShaderNodeEmission')
bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
tree.links.new(bsdf.inputs['Base Color'].links[0].from_socket, emission.inputs['Color'])
tree.links.new(emission.outputs[0], next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL').inputs[0])
expected = bpy.data.images.load(str(bake_layers.map_paths(Path(baked))['base']))
expected.colorspace_settings.name = 'Non-Color'
size = expected.size[0]
target = tree.nodes.new('ShaderNodeTexImage')
target.image = bpy.data.images.new('Live colour', size, size, float_buffer=True, is_data=True)
tree.nodes.active = target
bpy.context.scene.render.engine = 'CYCLES'
bpy.context.scene.cycles.samples = 1
bpy.ops.object.bake(type='EMIT', uv_layer='UV0', margin=round(12 * size / 4096), margin_type='EXTEND')
got, want = np.empty(size * size * 4, dtype='f'), np.empty(size * size * 4, dtype='f')
target.image.pixels.foreach_get(got)
expected.pixels.foreach_get(want)
error = abs(bake_layers.linear_to_srgb(got) - want).reshape(-1, 4)[:, :3].max(1) * 255
used = want.reshape(-1, 4)[:, :3].max(1) > 0
print("live colour against the baked map: mean %.2f, 99%% under %.1f of 255"
      % (error[used].mean(), np.percentile(error[used], 99)))
assert error[used].mean() < 1 and np.percentile(error[used], 99) < 4
print("check_baked_layers ok")
