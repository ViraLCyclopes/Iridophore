"""The live layers must follow the skin's own layer settings.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_skin_layers.py -- <species folder> <LayerJSON> <skin.fgm>

Use a skin that changes layers, such as any Herrerasaurus one. Loading it must give the same layer
colours as a material built with those settings from the start.
"""
import os
import sys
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
import skin_layers
import variant_parts
from fgm_io import load_fgm
from generated.formats.ms2 import Ms2File
from preview_bridge import model_to_block

SIZE = 512
folder, layers_json, skin = sys.argv[sys.argv.index('--') + 1:]
file = Ms2File()
file.load(str(Path(folder) / 'models.ms2'), read_editable=True)
part = max((p for i in file.model_infos if len(i.model.lods) for p in i.model.lods[0].objects),
           key=lambda p: p.mesh.tris_count)
prefix = part.material.name.lower()
bpy.ops.object.select_all(action='DESELECT')
obj, _ = bake_layers.make_mesh(part.mesh, bpy.context.scene)
bpy.context.scene.render.engine = 'CYCLES'
bpy.context.scene.cycles.samples = 1


def layer_maps(mat):
    """The finished layer colour and palette weight, before the base texture and palette."""
    obj.data.materials[0] = mat
    tree = mat.node_tree
    stack = tree.nodes[mat['jwe3_last_layer']]
    out = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL').inputs['Surface']
    shader = out.links[0].from_socket
    emission = tree.nodes.new('ShaderNodeEmission')
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = bpy.data.images.new('Layer map', SIZE, SIZE, float_buffer=True, is_data=True)
    tree.nodes.active = target
    tree.links.new(emission.outputs[0], out)
    maps = []
    for name in ('Albedo', 'Weight'):
        tree.links.new(stack.outputs[name], emission.inputs['Color'])
        assert bpy.ops.object.bake(type='EMIT', uv_layer='UV0', margin=0) == {'FINISHED'}
        pixels = np.empty(SIZE * SIZE * 4, dtype='f')
        target.image.pixels.foreach_get(pixels)
        maps.append(pixels.reshape(-1, 4)[:, :3])
    tree.links.new(shader, out)
    tree.nodes.remove(emission)
    tree.nodes.remove(target)
    return np.stack(maps)


model = load_fgm(skin)
block = model_to_block(model, species='Test')
mat = live._build_on_object(obj.name, folder, prefix, layers_json)
own = layer_maps(mat)
assert live._grade_current(block)
got = layer_maps(mat)

layers = [layer for _, layer in nodes.live_layers(mat)]
settings = skin_layers.read_skin(skin)
changed = skin_layers.changed_layers(layers, {}, settings)
assert changed, "choose a skin that changes layers"
want = layer_maps(nodes.build(skin_layers.apply_skin(layers, settings), folder, prefix, 'Reference',
                              projection_position_scale=mat['jwe3_projection_position_scale'],
                              projection_position_center=tuple(mat['jwe3_projection_position_center'])))
print("skin changes layers %s. Colour moved by %.4f, weight by %.4f. Error against a fresh build: %.6f"
      % (changed, *abs(got - own).mean((1, 2)), abs(got - want).max()))
assert abs(want - own).mean() > .001, "the settings make no visible difference here"
assert abs(got - want).max() < 1e-5

fin = bpy.data.materials.new('Fin')
fin.use_nodes = True
variant_parts.mirror_layer_chain(mat, fin)
assert {t.name for t, _ in nodes.live_layers(fin)} == {t.name for t, _ in nodes.live_layers(mat)}, \
    "fur and fins must share the body's layers"

# A slider edit in the editor arrives as a new block for the same material.
number = changed[0]
model.layerColourWeights[number - 1] = .25
assert live._grade_current(model_to_block(model, species='Test'))
tree, layer = next(pair for pair in nodes.live_layers(mat) if pair[1]['layer_no'] == number)
weight = tree.nodes['JWE3 Layer Weight'].inputs[3].default_value
assert abs(weight - .25 * abs(layer['swatch_colour_weight'])) < 1e-6, weight

# A block without settings (an older editor) leaves the layers alone. Empty settings reset them.
before = layer_maps(mat)
assert live._grade_current({k: v for k, v in block.items() if k != 'layerSettings'})
assert abs(layer_maps(mat) - before).max() == 0
assert live._grade_current(dict(block, layerSettings={}))
assert abs(layer_maps(mat) - own).max() < 1e-5, "a skin without settings must restore the layers' own"
print("check_skin_layers ok")
