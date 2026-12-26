"""Light mode must match the full layers' colours, stay under OpenGL's texture limit and touch nothing else.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_light_mode.py -- <species folder> <LayerJSON> <variant.fgm> [other variants]

Maps go to a temporary config folder, never the user's.
"""
import json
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
settings = jwe3_config.read()
tools = str(jwe3_config.get('cobra_tools', required=True))
temp = tempfile.mkdtemp()
os.environ.update(JWE3_CONFIG_DIR=temp, JWE3_COBRA_TOOLS=tools)
jwe3_config.write(**settings)
sys.path.insert(0, tools)
import bake_layers
import blender_layer_nodes as nodes
import blender_listener as live
import light_maps
from generated.formats.ms2 import Ms2File

folder, layers, *skins = sys.argv[sys.argv.index('--') + 1:]
# Work on copies of the masks, so one can be edited.
work = Path(temp) / 'body'
work.mkdir()
for path in Path(folder).iterdir():
    if path.suffix in ('.png', '.fgm'):
        shutil.copy2(path, work)
file = Ms2File()
file.load(str(Path(folder) / 'models.ms2'), read_editable=True)
part = max((p for i in file.model_infos if len(i.model.lods) for p in i.model.lods[0].objects),
           key=lambda p: p.mesh.tris_count)
prefix = part.material.name.lower()
obj, _ = bake_layers.make_mesh(part.mesh, bpy.context.scene)


def build(skin):
    mat = live._build_on_object(obj.name, str(work), prefix, layers)
    regrade(mat, skin)
    return mat


def regrade(mat, skin):
    import fgm_io
    from preview_bridge import model_to_block
    live._current_mat = mat
    live._grade_current(model_to_block(fgm_io.load_fgm(skin), 'Test', 'Female'))


def links(mat):
    return sorted((l.from_node.name, l.from_socket.identifier, l.to_node.name, l.to_socket.identifier)
                  for l in mat.node_tree.links)


def colour(mat, size=512):
    """The finished colour on the body's UVs, in 0-255 sRGB."""
    scene, tree = bpy.context.scene, mat.node_tree
    old = scene.render.engine
    scene.render.engine, scene.cycles.device, scene.cycles.samples = 'CYCLES', 'CPU', 32
    image = bpy.data.images.new('score', size, size, float_buffer=True, is_data=True)
    texture = tree.nodes.new('ShaderNodeTexImage')
    texture.image = image
    tree.nodes.active = texture
    nodes.preview_albedo(mat)
    for other in bpy.context.view_layer.objects:
        other.select_set(other == obj)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.bake(type='EMIT', uv_layer='UV0', margin=0)
    pixels = np.array(image.pixels, dtype='f').reshape(-1, 4)[:, :3]
    nodes.preview_albedo(mat, False)
    tree.nodes.remove(texture)
    bpy.data.images.remove(image)
    scene.render.engine = old
    return bake_layers.linear_to_srgb(pixels) * 255


def compare(mat, what):
    light = colour(mat)
    light_maps.clear(mat)
    full = colour(mat)
    used = full.sum(axis=1) > 0
    error = np.abs(light - full).mean(axis=1)[used]
    print(f"{what}: median {np.median(error):.2f}, 95% under {np.percentile(error, 95):.1f} of 255")
    assert np.median(error) < 1 and np.percentile(error, 95) < 6


def state():
    scene = bpy.context.scene
    return (scene.name, scene.render.engine, obj.mode, obj.hide_get(), obj.hide_viewport,
            [o.name for o in bpy.context.view_layer.objects if o.select_get()],
            [len(getattr(bpy.data, kind)) for kind in ('scenes', 'objects', 'meshes', 'materials')],
            list(obj.data.uv_layers.keys()), [m.name for m in obj.data.materials])


made = lambda: sorted(p.name for p in (Path(temp) / 'light_maps').glob('*'))
light_maps.set_enabled(True)
assert json.loads(Path(jwe3_config.config_path()).read_text())['light_mode'] is True
mat = build(skins[0])
before, count = links(mat), nodes.textures_used(mat)
assert light_maps.apply(obj, mat, bake=False) is None and links(mat) == before, "nothing is saved yet"

# A hidden object in Edit Mode must bake, and nothing of the user's may change.
bpy.context.view_layer.objects.active = obj
bpy.ops.object.mode_set(mode='EDIT')
obj.hide_viewport = True
was = state()
print(light_maps.apply(obj, mat))
assert state() == was, (was, state())
obj.hide_viewport = False
bpy.ops.object.mode_set(mode='OBJECT')
assert len(made()) == 2, made()
print(f"textures: {count} with full layers, {nodes.textures_used(mat)} in light mode")
assert nodes.textures_used(mat) + 2 <= 32
assert light_maps.apply(obj, mat) == ""
light_maps.clear(mat)
assert links(mat) == before, "clearing must restore every link"
assert light_maps.apply(obj, mat, bake=False).startswith("Light: colours from saved")
compare(mat, Path(skins[0]).stem)

# Other skins, on the same material as Apply to All Parts does it, and on a new one as an import does.
for skin in skins[1:]:
    light_maps.apply(obj, mat)
    group = mat.node_tree.nodes[nodes.BAKED_LAYERS].node_tree
    regrade(mat, skin)
    print(Path(skin).stem, "|", light_maps.apply(obj, mat) or "same maps", "|", len(made()) // 2, "pairs")
    assert mat.node_tree.nodes[nodes.BAKED_LAYERS].node_tree == group, "fur shares this group"
    regrade_key = mat[light_maps.MARK]
    compare(mat, Path(skin).stem)
    mat = build(skin)
    assert light_maps.apply(obj, mat, bake=False) and mat[light_maps.MARK] == regrade_key

# The user's own baked maps win.
light_maps.clear(mat)
own = [str(Path(temp) / name) for name in ('own_LayerColor.png', 'own_LayerData.exr')]
for source, target in zip(sorted((Path(temp) / 'light_maps').glob('*'))[:2], own):
    shutil.copy2(source, target)
nodes.use_baked_layers(mat, *own)
light_maps.apply(obj, mat)
assert light_maps.MARK not in mat
light_maps.clear(mat)
assert "jwe3_live_layer" in mat and "jwe3_live_normal" not in mat, "only light mode's own changes go"
nodes.clear_baked_layers(mat)

# An edited mask needs new maps, made from the edited file.
key = light_maps.cache_key(obj, mat)
mask = next(i for i in light_maps._layer_images(mat) if 'playered_blendweights' in i.name.lower())
path = bpy.path.abspath(mask.filepath)
flat = bpy.data.images.new('flat', *mask.size, is_data=True)
flat.filepath_raw, flat.file_format = path, 'PNG'
flat.save()
assert light_maps.cache_key(obj, mat) != key
pairs = len(made())
assert "made" in light_maps.apply(obj, mat) and len(made()) == pairs + 2
compare(mat, "edited mask")

# Failures say why and leave the full layers.
before = links(mat)
mask.pixels[0] = .5
shutil.rmtree(Path(temp) / 'light_maps')
(Path(temp) / 'light_maps').write_text('a file where the folder should go')
for setup, words in ((lambda: None, "save your changes"), (mask.reload, "light_maps")):
    setup()
    try:
        light_maps.apply(obj, mat)
        raise SystemExit("this bake had to fail")
    except light_maps.LightError as error:
        print("refused:", error)
        assert words in str(error)
    assert links(mat) == before and not made(), made()
    assert "Light mode failed" in live._apply_light(obj, mat) and links(mat) == before
    assert not [s for s in bpy.data.scenes if 'Light' in s.name]
(Path(temp) / 'light_maps').unlink()
import addon_utils
bpy.context.scene.render.engine = 'BLENDER_WORKBENCH'
addon_utils.disable('cycles')
note = live._apply_light(obj, mat)
print("without Cycles:", note)
assert "Cycles Render Engine" in note and links(mat) == before and not made()
shutil.rmtree(temp, ignore_errors=True)
print("check_light_mode ok")
