"""The live material must be able to take its normals from a baked map.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_baked_normal.py -- <species folder> <LayerJSON> <baked normal.png> [score.png]

The live layers cannot place projected scales correctly without Cycles CPU, so on Deinosuchus
capture 24480 their relief scored no better than the base normal alone. The baked map does.
With score.png the finished live material is baked again, for scoring against a capture.
"""
import os
import sys
from pathlib import Path

import bpy

root = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(root), str(root / 'vendor')]
import jwe3_config
tools = str(jwe3_config.get('cobra_tools', required=True))
os.environ['JWE3_COBRA_TOOLS'] = tools
sys.path.insert(0, tools)
import bake_layers
import blender_listener as live
from generated.formats.ms2 import Ms2File

folder, layers, baked, *score = sys.argv[sys.argv.index('--') + 1:]
file = Ms2File()
file.load(str(Path(folder) / 'models.ms2'), read_editable=True)
part = max((p for i in file.model_infos if len(i.model.lods) for p in i.model.lods[0].objects),
           key=lambda p: p.mesh.tris_count)
prefix = part.material.name.lower()
bpy.ops.object.select_all(action='DESELECT')
obj, _ = bake_layers.make_mesh(part.mesh, bpy.context.scene)


def source():
    tree = obj.active_material.node_tree
    bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
    return bsdf.inputs['Normal'].links[0].from_node


def build():
    assert live._build_on_object(obj.name, folder, prefix, layers) is not None


def uses_map():
    node = source()
    if node.type != 'NORMAL_MAP':
        return False
    image = node.inputs['Color'].links[0].from_node
    uv = image.inputs['Vector'].links[0].from_node
    assert (node.space, node.uv_map, uv.uv_map) == ('TANGENT', 'UV0', 'UV0')
    assert image.extension == 'REPEAT' and image.image.colorspace_settings.name == 'Non-Color'
    assert os.path.samefile(bpy.path.abspath(image.image.filepath), baked)
    return True


build()
assert source().type == 'BUMP', "layer relief stays the default without a map"

ok, message = live.use_baked_normal(obj.name, baked, "some_other_dinosaur")
assert not ok and source().type == 'BUMP', "a map for another body must be refused"

ok, message = live.use_baked_normal(obj.name, baked, prefix)
assert ok and uses_map(), message
ok, message = live.use_baked_normal(obj.name, baked, prefix)
count = sum(n.type == 'NORMAL_MAP' for n in obj.active_material.node_tree.nodes)
assert ok and uses_map() and count == 1, "applying twice must not stack nodes"

build()
assert uses_map(), "switching skins rebuilds the material and must keep the map"

live.clear_baked_normal(obj.name)
assert source().type == 'BUMP'
build()
assert source().type == 'BUMP', "a cleared map must stay cleared"

live.use_baked_normal(obj.name, baked, prefix)
obj['jwe3_baked_normal'] = str(Path(folder) / 'moved away.png')
build()
assert source().type == 'BUMP', "a missing map must fall back to the layer relief"

if score:
    live.use_baked_normal(obj.name, baked, prefix)
    bpy.context.scene.render.engine = 'CYCLES'
    bpy.context.scene.cycles.samples = 1
    tree = obj.active_material.node_tree
    bake_layers.use_diffuse_surface(tree)
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = bpy.data.images.new('Live normal', 4096, 4096, float_buffer=True, is_data=True)
    tree.nodes.active = target
    bpy.ops.object.bake(type='NORMAL', uv_layer='UV0', margin=12, margin_type='EXTEND')
    settings = bpy.context.scene.render.image_settings
    settings.file_format, settings.color_mode, settings.color_depth = 'PNG', 'RGB', '16'
    bpy.context.scene.view_settings.view_transform = 'Raw'
    target.image.save_render(score[0])
print("check_baked_normal ok")
