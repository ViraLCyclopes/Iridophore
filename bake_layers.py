"""Isolated Cycles baker for the normals and colours of extracted JWE3 LOD0 body materials."""
import argparse
import os
from pathlib import Path
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

import numpy as np


def projection(info):
    """Frame 13174 uses the AABB midpoint and longest diameter, not the bounding sphere."""
    low, high = [np.array([p.x, p.y, p.z], dtype=float) for p in (info.bounds_min, info.bounds_max)]
    diameter = max(high - low)
    if diameter <= 0 or not np.all(np.isfinite([low, high])) or np.any(low > high):
        raise ValueError("Invalid MS2 bounds")
    x, y, z = (high + low) * .5
    return (-x, -z, y), diameter * .5


def decode(mesh):
    """The GPU reads the original packed fields before skinning (VS 0299)."""
    positions, uv, flips = [], [], []
    for chunk in mesh.vert_chunks:
        bits = chunk.packed_verts.view('uint64')
        xyz = np.column_stack([(bits >> shift) & 0x1fffff for shift in (0, 21, 42)])
        p = xyz.astype('f') * np.float32(chunk.precision) - np.float32(chunk.pack_base)
        positions.append(p[:, [0, 2, 1]] * [-1, -1, 1])
        uv.append(chunk.meta['uvs'][:, 0].astype('f') * np.float32(.0004882961511611938) - 16)
        flips.append(bits >> 63)
    pos, coords, flip = map(np.concatenate, (positions, uv, flips))
    if len(pos) != len(mesh.vertices) or not np.allclose(coords, mesh.uvs[:, 0], atol=.001):
        raise ValueError("Unsupported MS2 vertex layout")
    coords[:, 1] = 1 - coords[:, 1]
    return pos, coords, flip


def make_mesh(source, scene):
    import bpy
    pos, coords, flip = decode(source)
    # Match Cobra's merging while retaining the original per-corner attributes.
    vertices, indices, inverse = np.unique(source.vertices, axis=0, return_index=True, return_inverse=True)
    triangles = inverse.reshape(-1)[source.tris]
    keep = np.all(triangles != np.roll(triangles, 1, axis=1), axis=1)
    loops = source.tris[keep].reshape(-1)
    mesh = bpy.data.meshes.new("Rest mesh")
    mesh.from_pydata(vertices.tolist(), [], triangles[keep].tolist())
    mesh.polygons.foreach_set("use_smooth", np.ones(len(mesh.polygons), dtype=bool))
    # Cobra reserves normals_custom for SpeedTree meshes.
    mesh.normals_split_custom_set(source.normals[loops].tolist())

    def flat(values):
        return np.ascontiguousarray(values, dtype='f').ravel()

    def attribute(name, domain, data):
        scalar = data.ndim == 1
        attr = mesh.attributes.new(name, 'FLOAT' if scalar else 'FLOAT_VECTOR', domain)
        attr.data.foreach_set('value' if scalar else 'vector', flat(data))

    attribute('ct_normals', 'CORNER', source.normals[loops])
    attribute('JWE3_CapturedPosition', 'POINT', pos[indices])
    attribute('JWE3_GameTangent', 'CORNER', source.tangents[loops][:, [0, 2, 1]] * [-1, 1, -1])
    attribute('JWE3_FlipBitangent', 'CORNER', flip[loops])
    original = source.uvs[loops, 0].copy()
    original[:, 1] = 1 - original[:, 1]
    mesh.uv_layers.new(name='UV0').data.foreach_set('uv', flat(original))
    mesh.uv_layers.new(name='JWE3_CapturedUV').data.foreach_set('uv', flat(coords[loops]))
    # A single non-UDIM target rasterizes only the original 0..1 square.
    # Keep offset faces intact for shading. Folding them back would double-write pixels.
    validate_uv0(original)
    uv = mesh.uv_layers['UV0']
    mesh.uv_layers.active = uv
    uv.active_render = True
    mesh.update()
    obj = bpy.data.objects.new("Bake body", mesh)
    scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj, uv.name


def bind_warp(mat, root, folder):
    import bpy
    if root.findtext(".//attribinfo[@name='pLayered_EnableWarp']/value") not in ('1', 'true', 'True'):
        return
    slot = root.find(".//textureinfo[@name='pLayered_WarpOffset']")
    dep = slot.findtext('dependency_name')
    if not dep:
        c = slot.find('value/bytecolor')
        offset = tuple(int(c.get(k)) / 510 - .25 for k in ('r', 'g')) + (0.,)
    else:
        path = folder / (Path(dep).stem + '_RG.png')
        if not path.is_file():
            raise FileNotFoundError(path)
        image = bpy.data.images.load(str(path))
        image.colorspace_settings.name = 'Non-Color'
    tree = mat.node_tree
    for script in (tree.nodes['JWE3 OSL Layer Stack'],
                   tree.nodes['JWE3 Layer Height Normal'].node_tree.nodes['JWE3 OSL Height Normal']):
        if not dep:
            script.inputs['WarpOffset'].default_value = offset
            continue
        group = script.id_data
        tex = group.nodes.new('ShaderNodeTexImage')
        tex.image = image
        group.links.new(script.inputs['UV'].links[0].from_socket, tex.inputs['Vector'])
        # Cobra's RG export complements G. Convert back to DX before PS %713-716.
        scale = group.nodes.new('ShaderNodeVectorMath')
        scale.operation = 'MULTIPLY_ADD'
        scale.inputs[1].default_value = (.5, -.5, 0)
        scale.inputs[2].default_value = (-.25, .25, 0)
        group.links.new(tex.outputs[0], scale.inputs[0])
        group.links.new(scale.outputs[0], script.inputs['WarpOffset'])


def validate_uv0(original):
    if not np.isfinite(original).all():
        raise ValueError("Expected finite UV0 coordinates")
    faces = original.reshape(-1, 3, 2)
    if not np.any(((faces >= -.0005) & (faces <= 1.0005)).all(axis=(1, 2))):
        raise ValueError("No faces in the primary UV0 square")
    low, high = faces.min(axis=1), faces.max(axis=1)
    if any(np.any((low < edge - .0005) & (high > edge + .0005)) for edge in (0, 1)):
        raise ValueError("UV0 faces cross the primary square boundary")


def uv_squares(original):
    """List the horizontal UV0 squares the body uses, as whole U offsets from the primary square."""
    validate_uv0(original)
    if original.min() < -.0005:
        raise ValueError("This body uses UVs left of or below the first square, which UDIM cannot number. "
                         "Turn off Separate map per UV square")
    faces = original.reshape(-1, 3, 2)
    low = np.floor(faces.min(axis=1) + .0005).astype(int)
    high = np.maximum(low, np.ceil(faces.max(axis=1) - .0005).astype(int) - 1)
    if high[:, 1].any():
        raise ValueError("Expected a single row of UV0 squares")
    if np.any(low != high):
        raise ValueError("UV0 faces cross a square boundary")
    return np.unique(low[:, 0]).tolist()


def square_paths(path, squares):
    """Several squares take Blender's UDIM numbers, so Blender can load them as one tiled image."""
    if len(squares) == 1:
        return {squares[0]: path}
    stem = re.sub(r'\.10(0[1-9]|10)$', '', path.stem)
    return {square: path.with_name(f"{stem}.{1001 + square}{path.suffix}") for square in squares}


def map_paths(normal):
    """The colour maps that go with a normal map. Any square number stays at the end of the name."""
    stem, number = re.fullmatch(r'(.*?)(\.10\d\d)?', normal.stem).groups()
    stem = re.sub(r'[ _]normal$', '', stem, flags=re.IGNORECASE)
    return {kind: normal.with_name(f"{stem}_{name}{number or ''}{suffix}") for kind, name, suffix in (
        ('base', 'BaseColor', '.png'), ('rough', 'Roughness', '.png'),
        ('layer', 'LayerColor', '.png'), ('data', 'LayerData', '.exr'))}


def colour_samples(size):
    """Samples per pixel for the colour maps. With too few, fine scratches break into dots."""
    return min(16, max(1, (8192 // size) ** 2))


def linear_to_srgb(values):
    values = np.clip(values, 0, 1)
    return np.where(values <= .0031308, values * 12.92, 1.055 * values ** (1 / 2.4) - .055)


def publish(pairs):
    """Move finished maps into place together. Never replace an existing map."""
    done = []
    try:
        for source, target in pairs:
            if os.name == 'nt':
                os.rename(source, target)  # Windows refuses to overwrite an existing file.
            else:
                os.link(source, target)
            done.append(target)
    except OSError:
        for target in done:
            target.unlink()
        raise


def keep_vertex_normal_side(tree, socket):
    """Undo the flip Cycles gives a triangle that faces away from its own vertex normals.

    Tight creases have such triangles. Undo it on the base normal, before the layer slopes are
    added, or the slopes would end up reversed there.
    """
    normal = socket.links[0].from_socket
    geometry = tree.nodes.new('ShaderNodeNewGeometry')
    side = tree.nodes.new('ShaderNodeMapRange')          # back face 1 -> -1, front face 0 -> 1
    side.inputs['To Min'].default_value, side.inputs['To Max'].default_value = 1, -1
    turn = tree.nodes.new('ShaderNodeVectorMath')
    turn.operation = 'SCALE'
    tree.links.new(geometry.outputs['Backfacing'], side.inputs['Value'])
    tree.links.new(normal, turn.inputs[0])
    tree.links.new(side.outputs['Result'], turn.inputs['Scale'])
    tree.links.new(turn.outputs[0], socket)


def use_diffuse_surface(tree):
    """Bake through a Diffuse BSDF so Cycles records the normal unchanged.

    Cycles bends a Principled normal steeper than 45 degrees to keep reflections valid, and the
    NORMAL bake returns the bent value. See diagnostics/check_bake_tilt.py.
    """
    bsdf = next(node for node in tree.nodes if node.type == 'BSDF_PRINCIPLED')
    normal = bsdf.inputs['Normal'].links[0].from_socket
    diffuse = tree.nodes.new('ShaderNodeBsdfDiffuse')
    tree.links.new(normal, diffuse.inputs['Normal'])
    for link in list(bsdf.outputs[0].links):
        tree.links.new(diffuse.outputs[0], link.to_socket)


def colour_sockets(mat, folder, skin, pattern):
    """What each colour map is baked from, with the skin and pattern applied in the game's order.

    Returns the sockets and a note on what the base colour shows. The layer maps are taken before
    the skin's palette, so a live material can put any palette on top of them.
    """
    import blender_layer_nodes as nodes
    tree = mat.node_tree
    stack = tree.nodes[mat['jwe3_last_layer']]
    data = tree.nodes.new('ShaderNodeCombineColor')
    for name, socket in zip(nodes.LAYER_OUTPUTS[1:], data.inputs):
        tree.links.new(stack.outputs[name], socket)
    note = 'no skin'
    if skin:
        import blender_palette_nodes
        import variant_parts
        from fgm_io import load_fgm
        from preview_bridge import model_to_block
        block = model_to_block(load_fgm(str(skin)), species=folder.name)
        grade = blender_palette_nodes.apply_to(mat, block)
        variant_parts._wire_fur_mask(grade, str(folder))
        note = skin.stem + ('' if block['gradientEnabled'] else ' (palette not measured)')
    if pattern:
        import blender_listener
        import blender_pattern_nodes
        import export_pattern
        with tempfile.TemporaryDirectory() as temp:
            model = export_pattern.export(str(pattern), os.path.join(temp, 'pattern.json'))
        blender_pattern_nodes.apply_pattern(
            mat, model, index_map=blender_listener._pattern_index_map(str(folder), ''), tag='body',
            patchwork_map=blender_listener._pattern_patchwork_map(str(folder), ''))
        note += ' + ' + pattern.stem
    bsdf = next(node for node in tree.nodes if node.type == 'BSDF_PRINCIPLED')
    return {'base': bsdf.inputs['Base Color'].links[0].from_socket,
            'rough': tree.nodes['JWE3 Roughness Overlay'].outputs[0],
            'layer': stack.outputs['Albedo'], 'data': data.outputs[0]}, note


def run(folder, path, size, detail, directx, all_squares=False, colour=False, skin=None,
        pattern=None, base_diffuse=None):
    import bpy
    import blender_layer_nodes as nodes
    import layer_chain
    from generated.formats.ms2 import Ms2File
    if path.exists() or path.suffix.lower() != '.png' or not path.parent.is_dir():
        raise ValueError("Choose a new PNG in an existing folder")
    for source in (skin, pattern, base_diffuse):
        if source and not source.is_file():
            raise FileNotFoundError(source)
    file = Ms2File()
    file.load(str(folder / 'models.ms2'), read_editable=True)
    candidates = []
    for info in file.model_infos:
        if not len(info.model.lods):
            continue
        for part in info.model.lods[0].objects:
            prefix = part.material.name.lower()
            fgm = nodes.find_base_fgm(str(folder), prefix)
            if fgm and ET.parse(fgm).getroot().find(".//textureinfo[@name='pLayered_BlendWeights']") is not None:
                candidates.append((info, part, prefix, fgm))
    if not candidates:
        raise ValueError("No layered LOD0 material. Extract the body FGM alongside models.ms2")
    info, part, prefix, fgm = max(candidates, key=lambda item: item[1].mesh.tris_count)
    centre, radius = projection(info)
    layers = layer_chain.resolve_from_folder(str(folder), info.name.split('_')[-1])
    root = ET.parse(fgm).getroot()
    dep = root.findtext(".//textureinfo[@name='pLayered_BlendWeights']/dependency_name")
    stem = Path(dep).stem if dep else prefix + '.playered_blendweights'
    used = 0
    for layer in layers:
        if not layer['used'] or layer['blend_texture'] is None:
            continue
        used += 1
        mask = folder / f"{stem}_[{layer['blend_texture']:02d}]_{layer['blend_channel']}.png"
        if not mask.is_file():
            raise FileNotFoundError(mask)
        if layer['transform_fgm'] and not layer['params']:
            raise ValueError("Missing layer FGM " + layer['transform_fgm'])
        idx = layer['slices'].get('pHeightTexture')
        if not layer['slices'] or (idx is not None and 0 <= idx < 255 and not nodes._slice_path(layer, 'pHeightTexture')):
            raise ValueError("Check the swatch library for " + layer['swatch'])
    if not used:
        raise ValueError("No active layers")
    if skin:
        import skin_layers
        layers = skin_layers.apply_skin(layers, skin_layers.read_skin(skin))
    scene = bpy.context.scene
    bpy.ops.object.select_all(action='DESELECT')
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.shading_system = True
    scene.cycles.use_denoising = False
    obj, uv = make_mesh(part.mesh, scene)
    squares = [0]
    if all_squares:
        original = np.empty((len(obj.data.loops), 2), dtype='f')
        obj.data.uv_layers['UV0'].data.foreach_get('uv', original.ravel())
        squares = uv_squares(original)
    outputs = {'normal': square_paths(path, squares)}
    if colour:
        outputs.update((kind, square_paths(target, squares)) for kind, target in map_paths(path).items())
    taken = [target.name for targets in outputs.values() for target in targets.values() if target.exists()]
    if taken:
        raise ValueError("Already exists: " + ", ".join(taken))
    mat = nodes.build(layers, str(folder), prefix, mat_name='LayerBake', fgm_path=fgm,
                      projection_position_scale=1/radius, projection_position_center=centre,
                      gradient_scale=radius, projection_object=obj, captured_warp=(0, 0, 0),
                      layer_backend='OSL', screen_slopes=True, use_ao=False,
                      base_diffuse_override=str(base_diffuse) if base_diffuse else None)
    obj.data.materials.append(mat)
    bind_warp(mat, root, folder)
    tree = mat.node_tree
    height = tree.nodes['JWE3 Layer Height Normal']
    if detail:
        geometry = tree.nodes.new('ShaderNodeNewGeometry')
        tree.links.new(geometry.outputs['Normal'], height.inputs['BaseNormal'])
    elif not tree.nodes[mat['jwe3_base_node']].node_tree.get('jwe3_has_normal'):
        raise ValueError("Missing base normal RG texture for combined bake")
    keep_vertex_normal_side(tree, height.inputs['BaseNormal'])
    sockets, note = colour_sockets(mat, folder, skin, pattern) if colour else ({}, '')
    use_diffuse_surface(tree)
    surface = next(node for node in tree.nodes if node.type == 'OUTPUT_MATERIAL').inputs['Surface']
    diffuse = surface.links[0].from_socket
    emission = tree.nodes.new('ShaderNodeEmission')
    image = bpy.data.images.new('Baked map', size, size, alpha=False, float_buffer=True, is_data=True)
    image.colorspace_settings.name = 'Non-Color'
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = image
    tree.nodes.active = target
    scene.view_settings.view_transform = 'Raw'
    scene.view_settings.look = 'None'
    scene.view_settings.exposure = 0
    scene.view_settings.gamma = 1
    scene.render.dither_intensity = 0

    def bake(kind, samples, **options):
        scene.cycles.samples = samples
        result = bpy.ops.object.bake(type=kind, uv_layer=uv, margin=round(12 * size / 4096),
                                     margin_type='EXTEND', use_selected_to_active=False,
                                     use_clear=True, **options)
        if result != {'FINISHED'}:
            raise RuntimeError("Cycles could not bake the map")
        pixels = np.empty(size * size * 4, dtype='f')
        image.pixels.foreach_get(pixels)
        if not np.isfinite(pixels).all():
            raise ValueError("The bake produced invalid pixels")
        return pixels

    def save(target, mode, depth):
        settings = scene.render.image_settings
        settings.file_format = 'OPEN_EXR' if target.suffix == '.exr' else 'PNG'
        settings.color_mode = mode
        settings.color_depth = depth
        file = Path(temp) / f'{len(finished)}{target.suffix}'
        image.save_render(str(file), scene=scene)
        finished.append((file, target))

    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        finished = []
        for square in squares:
            if square:
                # Slide this square over the bake target. The material still reads the original UVs.
                layer = obj.data.uv_layers.get('Bake square') or obj.data.uv_layers.new(name='Bake square')
                layer.data.foreach_set('uv', (original - np.float32([square, 0])).ravel())
                obj.data.update()
                uv = layer.name
            tree.links.new(diffuse, surface)
            pixels = bake('NORMAL', 1, normal_space='TANGENT', normal_r='POS_X',
                          normal_g='NEG_Y' if directx else 'POS_Y', normal_b='POS_Z')
            if (np.mean(pixels[2::4] < .5) > .05
                    or np.ptp(pixels[0::4]) < .001 and np.ptp(pixels[1::4]) < .001):
                raise ValueError("Invalid tangent normals. Check mesh normals and UV layout")
            save(outputs['normal'][square], 'RGB', '16')
            for kind, socket in sockets.items():
                tree.links.new(socket, emission.inputs['Color'])
                tree.links.new(emission.outputs[0], surface)
                pixels = bake('EMIT', colour_samples(size))
                if kind in ('base', 'layer'):
                    image.pixels.foreach_set(linear_to_srgb(pixels).astype('f'))
                save(outputs[kind][square], 'BW' if kind == 'rough' else 'RGB',
                     '16' if kind == 'data' else '8')
            del pixels
        publish(finished)
    names = ", ".join(target.name for targets in outputs.values() for target in targets.values())
    print(f"BAKED {prefix} | {size} x {size} | {used} layers | {names}" + (f" | {note}" if note else ''),
          flush=True)


if __name__ == '__main__':
    here = Path(__file__).resolve().parent
    sys.path[:0] = [str(here), str(here / 'vendor')]
    import jwe3_config
    tools = Path(jwe3_config.get('cobra_tools', required=True))
    if tools.parent.name.lower() == 'main mod kit':
        tools = tools.parent / 'Cobra Dev' / 'cobra-tools-master'
    if not (tools / 'generated' / 'formats' / 'ms2').is_dir():
        raise ValueError("Configure the maintained Cobra Tools folder in Variant Tools preferences")
    os.environ['JWE3_COBRA_TOOLS'] = str(tools)
    sys.path.insert(0, str(tools))
    parser = argparse.ArgumentParser()
    parser.add_argument('folder', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--size', type=int, choices=(256, 2048, 4096, 8192), default=4096)
    parser.add_argument('--detail', action='store_true')
    parser.add_argument('--directx', action='store_true')
    parser.add_argument('--all-squares', action='store_true')
    parser.add_argument('--colour', action='store_true', help='also bake base colour, roughness and layer maps')
    parser.add_argument('--skin', type=Path, help='variant FGM for the colours')
    parser.add_argument('--pattern', type=Path, help='pattern FGM for the colours')
    parser.add_argument('--base-diffuse', type=Path, help='replacement base diffuse PNG')
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
    run(args.folder.resolve(), args.output.resolve(), args.size, args.detail, args.directx,
        args.all_squares, args.colour, *(path and path.resolve() for path in
                                         (args.skin, args.pattern, args.base_diffuse)))
