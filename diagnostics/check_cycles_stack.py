"""Does every body fit in Cycles' shader stack? One that does not renders solid BLACK.

Cycles only prints "out of SVM stack space" to the console and carries on, so a broken material looks
like a finished render. Blender 4.5 has the smallest stack and is the one to test; 5.2 has more room.
1.7.0 and 1.8.0 were black on 4.5 because they were only checked on 5.2.

    blender --background --python check_cycles_stack.py -- <species folder> [<species folder> ...]

For each folder: imports models.ms2, puts a variant on every part, adds a pattern if there is one,
and renders one small Cycles picture. Then it holds more and more values in the stack until the
material stops fitting, to say how much room is left.
"""
import glob
import os
import sys
import traceback

import addon_utils
import bpy
import numpy as np
from mathutils import Vector

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MARGIN = 24                     # values that must still fit
BLACK = 0.01                    # edge pixels keep an empty shader just above 0


def use_this_copy():
    """Test the files beside this one, not a Variant Tools add-on installed in Blender."""
    ours = {os.path.splitext(n)[0] for d in (ROOT, os.path.join(ROOT, "vendor")) for n in os.listdir(d)
            if n.endswith(".py")} - {"__init__"}
    for name in list(addon_utils.addons_fake_modules):
        if name == "VariantEditor" or name.startswith("Iridophore"):
            addon_utils.disable(name, default_set=False)
    for name in ours & set(sys.modules):
        del sys.modules[name]
    sys.path[:] = [ROOT, os.path.join(ROOT, "vendor")] + [
        p for p in sys.path if not os.path.isfile(os.path.join(p, "blender_layer_nodes.py"))
        and not os.path.isfile(os.path.join(p, "blender_listener.py"))]


def render(body, path):
    """Mean brightness of the body's own pixels. 0 is the empty shader."""
    scene = bpy.context.scene
    for obj in bpy.data.objects:
        obj.hide_render = obj != body
    corners = [body.matrix_world @ Vector(v) for v in body.bound_box]
    low = Vector([min(c[i] for c in corners) for i in range(3)])
    high = Vector([max(c[i] for c in corners) for i in range(3)])
    size = max(high - low)
    cam = scene.camera
    if cam is None:
        cam = bpy.data.objects.new("Check", bpy.data.cameras.new("Check"))
        scene.collection.objects.link(cam)
        scene.camera = cam
    cam.hide_render = False
    cam.data.type, cam.data.ortho_scale, cam.data.clip_end = "ORTHO", size * 1.05, size * 10
    side = Vector((1, 0, 0)) if (high - low).y > (high - low).x else Vector((0, 1, 0))
    cam.location = (low + high) / 2 + side * size * 2
    cam.rotation_euler = (-side).to_track_quat("-Z", "Y").to_euler()
    world = bpy.data.worlds.get("Check") or bpy.data.worlds.new("Check")
    world.use_nodes = True
    back = world.node_tree.nodes.get("Background") or world.node_tree.nodes.new("ShaderNodeBackground")
    back.inputs[0].default_value = (1, 1, 1, 1)
    scene.world = world
    scene.render.engine = "CYCLES"
    scene.cycles.device, scene.cycles.samples, scene.cycles.use_denoising = "CPU", 1, False
    scene.render.film_transparent = True
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 200, 100, 100
    scene.view_settings.view_transform = "Raw"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(path)
    pixels = np.empty(len(image.pixels), "f")
    image.pixels.foreach_get(pixels)
    bpy.data.images.remove(image)
    pixels = pixels.reshape(-1, 4)
    seen = pixels[:, 3] > 0.9
    return float(pixels[seen, :3].mean()) if seen.any() else None


def hold(mat, count):
    """Keep `count` extra values alive through the whole layer stack. Returns the added nodes."""
    tree = mat.node_tree
    bsdf = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
    link = bsdf.inputs["Roughness"].links[0]
    value, added = link.from_socket, []
    for i in range(count):
        held = tree.nodes.new("ShaderNodeAttribute")
        held.attribute_name = "jwe3_held_%d" % i
        add = tree.nodes.new("ShaderNodeMath")
        tree.links.new(value, add.inputs[0])
        tree.links.new(held.outputs["Fac"], add.inputs[1])
        value = add.outputs[0]
        added += [held, add]
    tree.links.new(value, bsdf.inputs["Roughness"])
    return added


def check(folder, listener, out):
    bpy.data.batch_remove([*bpy.data.objects, *bpy.data.materials, *bpy.data.node_groups, *bpy.data.images])
    bpy.ops.import_scene.cobra_ms2(directory=folder + os.sep, files=[{"name": "models.ms2"}])
    bpy.context.view_layer.objects.active = None
    variants = [p for p in sorted(glob.glob(os.path.join(glob.escape(folder), "*_variant_*.fgm")))]
    if not variants:
        return "no variant"
    ok, message = listener.import_variant(variants[0])
    if not ok:
        return "not imported: " + message.splitlines()[0][:110]
    body = max((o for o in bpy.data.objects if o.type == "MESH" and o.active_material
                and "jwe3_variant_fgm" in o.active_material), key=lambda o: len(o.data.polygons))
    patterns = sorted(glob.glob(os.path.join(glob.escape(folder), "*_pattern_*.fgm")))
    note = ""
    if patterns:
        ok, _message = listener.import_pattern(patterns[0], body.name)
        note = "with a pattern" if ok else "pattern refused"
    level = render(body, out)
    assert level is None or level > BLACK, "BLACK: the material does not fit in Cycles' stack"
    mat, room = body.active_material, 0
    for count in (8, 16, 24, 32, 48, 64, 96, 128):
        added = hold(mat, count)
        fits = render(body, out) > BLACK
        link = added[0], added[1].inputs[0].links[0].from_socket
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        mat.node_tree.links.new(link[1], bsdf.inputs["Roughness"])
        for node in added:
            mat.node_tree.nodes.remove(node)
        if not fits:
            break
        room = count
    assert room >= MARGIN, "only %d more values fit" % room
    return "ok, brightness %.3f, room for %d+ more values %s" % (level, room, note)


def main():
    folders = sys.argv[sys.argv.index("--") + 1:]
    use_this_copy()
    addon_utils.enable("cobra-tools-master", default_set=False)
    import blender_layer_nodes
    import blender_listener as listener
    for module in (listener, blender_layer_nodes):
        assert os.path.normcase(module.__file__).startswith(os.path.normcase(ROOT)), module.__file__
    out, failed = os.path.join(bpy.app.tempdir, "stack.png"), 0
    for folder in folders:
        name = "/".join(os.path.normpath(folder).split(os.sep)[-2:])
        try:
            result = check(os.path.normpath(folder), listener, out)
        except Exception as e:
            failed += 1
            result = "FAILED %s: %s" % (type(e).__name__, e)
            if not isinstance(e, AssertionError):
                traceback.print_exc()
        print("STACK", bpy.app.version_string, name, "|", result, flush=True)
    print("STACK check_cycles_stack:", "FAILED %d" % failed if failed else "ok", flush=True)
    os._exit(1 if failed else 0)


main()
