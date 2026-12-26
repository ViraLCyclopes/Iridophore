"""Light mode: show skins from one small baked layer map, for PCs that cannot run the full layers.

The full material samples about 70 textures, which EEVEE on OpenGL draws pink and a weak PC draws
slowly. Here the layer stack is baked once, at 1K, into the same `_LayerColor` and `_LayerData` maps
that Bake Layer Maps makes. The base texture, palette and pattern stay live, so skins, sliders and
patterns still work. The scale relief is left out: only the body's own normal map remains.

The maps are kept in `light_maps` beside the config file, one pair per body and layer settings. Most
skins of a species share a pair. The folder can be deleted at any time.
"""
import hashlib
import os
import time

SIZE = 1024
SAMPLES = 4
VERSION = 1             # raise this when the layer nodes change what a bake gives
MARK = "jwe3_light"     # on the material: the key of the light maps it shows

_enabled = None


class LightError(RuntimeError):
    """Light mode cannot show this body. The message is for the user."""


def enabled():
    """The user's choice, kept in the shared config so it survives without saving preferences."""
    global _enabled
    if _enabled is None:            # the panel asks on every redraw
        import jwe3_config
        _enabled = jwe3_config.read().get("light_mode") is True
    return _enabled


def set_enabled(on):
    global _enabled
    import jwe3_config
    jwe3_config.write(light_mode=True if on else None)
    _enabled = bool(on)


def live_stack(mat):
    """The node that ends the live layers, or None if `mat` has none."""
    if mat is None or mat.node_tree is None or "jwe3_mask_prefix" not in mat:
        return None
    return mat.node_tree.nodes.get(mat.get("jwe3_live_layer") or mat.get("jwe3_last_layer") or "")


def _images(tree, found):
    for node in tree.nodes:
        if node.type == "TEX_IMAGE" and node.image:
            found[node.image.name] = node.image
        elif node.type == "GROUP" and node.node_tree:
            _images(node.node_tree, found)
    return found


def _layer_images(mat):
    import blender_layer_nodes
    found = {}
    for tree, _layer in blender_layer_nodes.live_layers(mat):
        _images(tree, found)
    return [found[name] for name in sorted(found)]


def cache_key(obj, mat):
    """Changes with anything the bake depends on: mesh, layers, the skin's settings, texture files."""
    import blender_layer_nodes
    import bpy
    import numpy as np
    mesh = obj.data
    if "UV0" not in mesh.uv_layers:
        raise LightError("%s has no UV0" % obj.name)
    digest = hashlib.sha1()

    def add(*values):
        digest.update(repr(values).encode())

    add(VERSION, SIZE, SAMPLES, mat["jwe3_mask_prefix"], mat.get("jwe3_projection_position_scale"),
        tuple(mat.get("jwe3_projection_position_center", ())))
    editing = obj.mode == "EDIT"
    if editing:
        mesh = mesh.copy()          # Blender gives no UVs for a mesh in Edit Mode, but a copy has them
    points = np.empty(len(mesh.vertices) * 3, "f")
    mesh.vertices.foreach_get("co", points)
    uv = np.empty(len(mesh.loops) * 2, "f")
    mesh.uv_layers["UV0"].data.foreach_get("uv", uv)
    digest.update(points.tobytes())
    digest.update(uv.tobytes())
    if editing:
        bpy.data.meshes.remove(mesh)
    layers = blender_layer_nodes.live_layers(mat)
    for tree, layer in sorted(layers, key=lambda item: item[1]["layer_no"]):
        colour, row = tree.nodes["JWE3 Layer Colour"], tree.nodes.get("JWE3 Remap Row")
        add(tree["jwe3_layer"], [link.from_node.name for link in colour.inputs["Color"].links],
            row and round(row.inputs["Y"].default_value, 5),
            round(tree.nodes["JWE3 Layer Weight"].inputs[3].default_value, 5))
    for image in _layer_images(mat):
        path = bpy.path.abspath(image.filepath)
        try:
            info = os.stat(path)
            add(os.path.basename(path), info.st_size, info.st_mtime_ns)
        except OSError:
            add(os.path.basename(path), "no file")
    return digest.hexdigest()[:16]


def map_paths(mat, key):
    import jwe3_config
    stem = os.path.join(jwe3_config.config_dir(), "light_maps", "%s_%s" % (mat["jwe3_mask_prefix"], key))
    return stem + "_LayerColor.png", stem + "_LayerData.exr"


def apply(obj, mat, bake=True):
    """Show `mat` from light maps. Returns what was done, "" if nothing had to be, or None if the
    maps are not made yet and `bake` is off. Raises LightError, leaving the material as it was.

    Maps the user baked are better than these, so they stay.
    """
    import blender_layer_nodes as nodes
    if live_stack(mat) is None or not nodes.live_layers(mat):
        return ""
    done = ""
    if MARK in mat or "jwe3_live_layer" not in mat:
        key = cache_key(obj, mat)
        if mat.get(MARK) != key:
            paths = map_paths(mat, key)
            if all(map(os.path.isfile, paths)):
                done = "Light: colours from saved maps"
            elif not bake:
                return None
            else:
                start = time.time()
                _bake(obj, mat, paths)
                done = "Light: made colour maps in %.0f s" % (time.time() - start)
            nodes.use_baked_layers(mat, *paths)
            mat[MARK] = key
    if "jwe3_live_normal" not in mat:
        nodes.use_base_normal(mat)
    return done


def clear(mat):
    """Go back to the live layers. Maps the user baked stay."""
    import blender_layer_nodes as nodes
    if live_stack(mat) is None:
        return
    if MARK in mat:
        nodes.clear_baked_layers(mat)
    if not any(node.name.startswith(nodes.BAKED_NORMAL) for node in mat.node_tree.nodes):
        nodes.clear_baked_normal(mat)


def _bake(obj, mat, paths):
    """Bake the live stack's four outputs into `paths`.

    Everything happens on copies in a scene of its own, so the user's selection, mode, pose, hidden
    objects and render engine do not matter and do not change.
    """
    import bpy
    import numpy as np
    from bake_layers import linear_to_srgb

    images = _layer_images(mat)
    unsaved = [image.name for image in images if image.is_dirty]
    if unsaved:
        raise LightError("save your changes to %s first" % ", ".join(unsaved))
    for image in images:
        image.reload()              # the key describes the files, so bake the files

    waiting = ["%s.%d%s" % (os.path.splitext(path)[0], os.getpid(), os.path.splitext(path)[1])
               for path in paths]
    scene = bpy.data.scenes.new("JWE3 Light Bake")
    mesh, copy = obj.data.copy(), mat.copy()
    body = bpy.data.objects.new("JWE3 Light Bake", mesh)
    image = bpy.data.images.new("JWE3 Light Bake", SIZE, SIZE, alpha=False, float_buffer=True, is_data=True)
    try:
        os.makedirs(os.path.dirname(paths[0]), exist_ok=True)
        scene.collection.objects.link(body)
        try:
            scene.render.engine = "CYCLES"
        except TypeError:
            raise LightError("turn on the Cycles Render Engine add-on. Only the bake needs it") from None
        scene.cycles.device = "CPU"
        scene.cycles.samples = SAMPLES
        scene.cycles.use_denoising = False
        scene.render.dither_intensity = 0
        scene.view_settings.view_transform = "Raw"
        mesh.materials.clear()
        mesh.materials.append(copy)

        # Bodies can spread over several UV squares that share one set of masks. Bake them on top of
        # each other, as the map repeats too. The layers still read the untouched UV0.
        uv = np.empty(len(mesh.loops) * 2, "f")
        mesh.uv_layers["UV0"].data.foreach_get("uv", uv)
        uv = uv.reshape(-1, 2)
        starts = np.empty(len(mesh.polygons), "i")
        sizes = np.empty(len(mesh.polygons), "i")
        mesh.polygons.foreach_get("loop_start", starts)
        mesh.polygons.foreach_get("loop_total", sizes)
        order = np.argsort(starts)
        centres = np.add.reduceat(uv, starts[order], axis=0) / sizes[order][:, None]
        uv -= np.repeat(np.floor(centres), sizes[order], axis=0)
        target = mesh.uv_layers.new(name="JWE3 Light Bake", do_init=False)
        if target is None:
            raise LightError("%s has no room for another UV map" % obj.name)
        target.data.foreach_set("uv", uv.ravel())

        tree, stack = copy.node_tree, live_stack(copy)
        output = next(n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output)
        emission = tree.nodes.new("ShaderNodeEmission")
        tree.links.new(emission.outputs[0], output.inputs["Surface"])
        data = tree.nodes.new("ShaderNodeCombineColor")
        for i, name in enumerate(("Height", "Weight", "Rough")):
            tree.links.new(stack.outputs[name], data.inputs[i])
        texture = tree.nodes.new("ShaderNodeTexImage")
        texture.image = image
        tree.nodes.active = texture

        pixels = np.empty(SIZE * SIZE * 4, "f")
        settings = scene.render.image_settings
        for socket, path in zip((stack.outputs["Albedo"], data.outputs[0]), waiting):
            tree.links.new(socket, emission.inputs["Color"])
            with bpy.context.temp_override(scene=scene, view_layer=scene.view_layers[0], object=body,
                                           active_object=body, selected_objects=[body],
                                           selected_editable_objects=[body]):
                result = bpy.ops.object.bake(type="EMIT", uv_layer=target.name, margin=8, margin_type="EXTEND",
                                             use_selected_to_active=False, use_clear=True)
            image.pixels.foreach_get(pixels)
            if result != {"FINISHED"} or not np.isfinite(pixels).all() or not pixels.reshape(-1, 4)[:, :3].any():
                raise LightError("Cycles could not bake the layers")
            picture = path.endswith(".png")
            if picture:
                image.pixels.foreach_set(linear_to_srgb(pixels).astype("f"))
            settings.file_format = "PNG" if picture else "OPEN_EXR"
            settings.color_mode = "RGB"
            settings.color_depth = "8" if picture else "16"
            if not picture:
                settings.exr_codec = "ZIP"
            image.save_render(path, scene=scene)
        for path, final in zip(waiting, paths):
            os.replace(path, final)
    except LightError:
        raise
    except (RuntimeError, OSError) as e:
        raise LightError(str(e).strip()) from e
    finally:
        for path in waiting:
            if os.path.exists(path):
                os.remove(path)
        bpy.data.objects.remove(body)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(copy)
        bpy.data.images.remove(image)
        bpy.data.scenes.remove(scene)
        for source in images:
            source.buffers_free()       # about 50 swatches that light mode does not need again
