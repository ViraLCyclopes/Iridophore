"""Isolated Cycles normal baker for extracted JWE3 LOD0 body materials."""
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
    if not np.isfinite(original).all() or original.min() < -.0005:
        raise ValueError("Expected non-negative Cobra UV tiles")
    faces = original.reshape(-1, 3, 2)
    if not np.any((faces <= 1.0005).all(axis=(1, 2))):
        raise ValueError("No faces in the primary UV0 square")
    if np.any((faces.min(axis=1) < .9995) & (faces.max(axis=1) > 1.0005)):
        raise ValueError("UV0 faces cross the primary square boundary")


def uv_squares(original):
    """List the horizontal UV0 squares the body uses, as whole U offsets from the primary square."""
    validate_uv0(original)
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


def run(folder, path, size, detail, directx, all_squares=False):
    import bpy
    import blender_layer_nodes as nodes
    import layer_chain
    from generated.formats.ms2 import Ms2File
    if path.exists() or path.suffix.lower() != '.png' or not path.parent.is_dir():
        raise ValueError("Choose a new PNG in an existing folder")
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
    scene = bpy.context.scene
    bpy.ops.object.select_all(action='DESELECT')
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.shading_system = True
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    obj, uv = make_mesh(part.mesh, scene)
    outputs = {0: path}
    if all_squares:
        original = np.empty((len(obj.data.loops), 2), dtype='f')
        obj.data.uv_layers['UV0'].data.foreach_get('uv', original.ravel())
        outputs = square_paths(path, uv_squares(original))
        taken = [target.name for target in outputs.values() if target.exists()]
        if taken:
            raise ValueError("Already exists: " + ", ".join(taken))
    mat = nodes.build(layers, str(folder), prefix, mat_name='LayerBake', fgm_path=fgm,
                      projection_position_scale=1/radius, projection_position_center=centre,
                      gradient_scale=radius, projection_object=obj, captured_warp=(0, 0, 0),
                      layer_backend='OSL', screen_slopes=True)
    obj.data.materials.append(mat)
    bind_warp(mat, root, folder)
    tree = mat.node_tree
    height = tree.nodes['JWE3 Layer Height Normal']
    if detail:
        geometry = tree.nodes.new('ShaderNodeNewGeometry')
        tree.links.new(geometry.outputs['Normal'], height.inputs['BaseNormal'])
    elif not tree.nodes[mat['jwe3_base_node']].node_tree.get('jwe3_has_normal'):
        raise ValueError("Missing base normal RG texture for combined bake")
    use_diffuse_surface(tree)
    image = bpy.data.images.new('Baked normal', size, size, alpha=False, float_buffer=True, is_data=True)
    image.colorspace_settings.name = 'Non-Color'
    target = tree.nodes.new('ShaderNodeTexImage')
    target.image = image
    tree.nodes.active = target
    settings = scene.render.image_settings
    settings.file_format = 'PNG'
    settings.color_mode = 'RGB'
    settings.color_depth = '16'
    scene.view_settings.view_transform = 'Raw'
    scene.view_settings.look = 'None'
    scene.view_settings.exposure = 0
    scene.view_settings.gamma = 1
    scene.render.dither_intensity = 0
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        finished = []
        for square, output in outputs.items():
            if square:
                # Slide this square over the bake target. The material still reads the original UVs.
                layer = obj.data.uv_layers.get('Bake square') or obj.data.uv_layers.new(name='Bake square')
                layer.data.foreach_set('uv', (original - np.float32([square, 0])).ravel())
                obj.data.update()
                uv = layer.name
            result = bpy.ops.object.bake(type='NORMAL', normal_space='TANGENT', normal_r='POS_X',
                                         normal_g='NEG_Y' if directx else 'POS_Y', normal_b='POS_Z',
                                         uv_layer=uv, margin=round(12 * size / 4096), margin_type='EXTEND',
                                         use_selected_to_active=False, use_clear=True)
            if result != {'FINISHED'}:
                raise RuntimeError("Cycles could not bake the normal map")
            pixels = np.empty(size * size * 4, dtype='f')
            image.pixels.foreach_get(pixels)
            if (not np.isfinite(pixels).all() or np.mean(pixels[2::4] < .5) > .05
                    or np.ptp(pixels[0::4]) < .001 and np.ptp(pixels[1::4]) < .001):
                raise ValueError("Invalid tangent normals. Check mesh normals and UV layout")
            del pixels
            png = Path(temp) / f'normal{square}.png'
            image.save_render(str(png), scene=scene)
            finished.append((png, output))
        publish(finished)
    names = ", ".join(output.name for output in outputs.values())
    print(f"BAKED {prefix} | {size} x {size} | {used} layers | {names}", flush=True)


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
    args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
    run(args.folder.resolve(), args.output.resolve(), args.size, args.detail, args.directx,
        args.all_squares)
