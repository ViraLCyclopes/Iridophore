"""Build the JWE3 16-layer skin stack as a Blender NODE graph. Run inside Blender.

WHY NODES AND NOT A BAKE. JWE3 pairs low-resolution per-layer masks with a 512x512 swatch tiled up
to ~32x, so surface detail is resolution-independent by design. Baking the composite to a fixed
texture throws that away: at a 1024 bake each pixel swallows ~16 swatch texels and the scales
disappear into grey. Tiling in nodes lets every layer resolve at render resolution.

TRANSCRIBED FROM shader container 300, the per-layer loop at %858-%2187. Five things this file
gets right that the earlier numpy bake did not:

1.  **The visible relief comes from the HEIGHT texture, not from `pPackedTexture`.** At %1915-%1954
    the shader takes four extra height samples at +-1 texel and forms a central difference, so the
    per-layer normal is literally the gradient of that layer's height slice. `pPackedTexture.r` is
    ROUGHNESS (its default when a layer has no packed slice is 0.3, matching the accumulator's
    initial value). An earlier note in this project claimed the opposite; it was wrong.

2.  **The gradients are blended, the offsets are not.** The shader blends per-layer *gradients*
    (%1904/%1905), and a gradient cannot see `pHeightOffset` because the offset is constant. Our
    bake blended the offset-carrying heights and then differentiated, which turns every mask seam
    into a cliff -- exactly the "harsh transitions" artefact seen on Spinosaurus. So this file
    carries TWO height accumulators through the same blend factor:
        Height   = with pHeightOffset   -> drives the palette (t = height*100*scale + offset)
        Bump     = without              -> drives the Bump node
    Differentiating the offset-free blend is not identical to blending the gradients (it keeps a
    `(h_new - h_prev) * grad(blend)` term the shader drops) but the term is small once the offsets
    are gone, and Blender's Bump node uses the same screen-space derivatives the shader does.

3.  **Four array slices per layer, one byte each**, packed in block +32 w3:
    `&255` diffuse, `>>8 &255` packed/roughness, `>>16 &255` height, `>>24` remap LUT. 255 means
    "this layer has no such texture" -- not "skip the layer". A layer with no diffuse still blends,
    contributing a flat 0.5.

4.  **Two weight curves off one blend factor** (%1899-%1914). Height, bump and roughness use the
    raw `blend`; albedo uses `smoothstep(blend)`.

5.  `pDiffuseSaturation` / `pDiffuseContrast` are applied per layer around a *perceptual* luma,
    `sqrt(dot(rgb, rgb*(0.2126,0.7152,0.0722)))` (%2077-%2100), not the usual linear dot.

6.  **Nearly all of the colour comes from the per-layer remap LUT**, not from the diffuse slices,
    which are close to greyscale. `pRemapTexture` is a 32x16 array slice read at
    (luma*0.96875 + 0.015625, pRemapLutIndex*0.0625 + 0.03125) -- see `_remap`.

STRUCTURE: each layer is its own node group, and the material is a left-to-right chain of them
carrying five sockets. The first version put all 293 nodes in one flat strip and was unreadable.

NOT IMPLEMENTED YET: the palette itself (`jwe3_palette.py`), which grades the final albedo using
the composited Height and the 16 `pGlobalColouringWeight` values.

Usage, from outside Blender:  python export_layers.py Lokiceratops
Then inside Blender:          build_from_json(".../LayerJSON/Lokiceratops_Female.json",
                                              mask_dir, "lokiceratops")
"""
import json
import math
import os
import struct
import xml.etree.ElementTree as ET

import bpy

HERE = os.path.dirname(os.path.abspath(__file__))
import _paths  # noqa: E402  (vendored: replaces a hard-coded absolute path that only ever
               # resolved on one machine -- the Swatch Library now comes from the shared config)
import skin_layers  # noqa: E402
import part_manifest  # noqa: E402  (fgm_slots / texture_files -- name-driven texture resolution)


def find_base_fgm(tex_dir, prefix):
    """The species' base `<prefix>.fgm` in `tex_dir`, or None.

    This is the file that NAMES the body's textures (`pBaseDiffuseTexture ->
    pyroraptor.pbasediffusetexture.tex`, `pLayered_BlendWeights -> pyroraptor.playered_blendweights
    .tex`). Matching cobra-tools, the .fgm is the authority on what to load; the prefix-built
    filenames are only a fallback for folders that do not ship one.
    """
    if not tex_dir or not os.path.isdir(tex_dir) or not prefix:
        return None
    want = f"{prefix}.fgm".lower()
    for f in sorted(os.listdir(tex_dir)):
        if f.lower() == want:
            return os.path.join(tex_dir, f)
    return None

# All 54 slices of each shared array texture carry ONE filename prefix -- the name of whichever
# swatch the array happens to be attributed to. Only `array_index` picks the slice.
ARRAY_PREFIX = "swatch_anky_ankylo_backplates"

# Fallback for direct script calls that do not supply mesh bounds. The Blender listener supplies
# the model-derived value: object position is centred and divided by the model radius before tile.
DEFAULT_PROJECTION_POSITION_SCALE = 1.0

SHARPNESS = 2.0e4       # %1885: (h*B - prevHeight*A) * 20000

# `%97` -- a per-draw float at byte 44 of the material block (handle %12, index %60), sitting
# immediately after the float3 at 32/36/40 that scales object position. It multiplies EVERY
# layer's height, both the texture term (%977) and the offset term (%979).
#
# NOT YET READ FROM A CAPTURE. It matters far more than its size suggests: the palette gradient
# walks one full cosine cycle per 0.00112 of composited height, while Lokiceratops layer 1 only
# spans 0.000385 at %97 = 1. So at 1.0 the gradient traverses a third of a cycle over the whole
# body and lays down one near-constant pale cyan-green -- the "light green that unifies
# everything". Raising it makes the gradient cycle per scale instead.
HEIGHT_SCALE = 1.0

# Mip level to sample the height slices at. DEFAULT 0 -- mipping was tested and REJECTED.
#
# The idea was that the shader gets hardware mips (`SampleBias(..., -0.5)` at %985) while Cycles
# samples full resolution, and since the palette gradient is a cosine, averaging before it is not
# the same as averaging after it. A flatten test seemed to confirm it: replacing every height tap
# with its texture mean made the game's green patches appear and moved chroma from 0.0262 to
# 0.0414 against the game's 0.0384.
#
# But a real mip sweep, 0 through 6, moved chroma by 0.0001 -- nothing. The reason is that
# flattening is NOT what a mip does. A mip smooths detail inside each tile but barely narrows the
# DISTRIBUTION of height values, because the slice is tiled 7-26x across the body; even an 8x8
# mip still spans nearly the full 0..1 range and the gradient still sweeps the same number of
# cycles. Collapsing to a single mean is a different operation entirely, and it is that collapse,
# not mip filtering, that produced the patches.
#
# The user independently confirmed the rejection from the game side: up close, at the highest
# resolution and therefore the lowest mip, the patches are still there. A mip artefact would
# vanish there.
#
# `_mip_img` is kept because it is a correct and useful tool, but nothing should switch this on
# without new evidence.
HEIGHT_MIP = 0
MIP_TAG = "#mip"      # marks a downsampled copy so `_img` never mistakes one for the original
LUMA = (0.2126, 0.7152, 0.0722)
ROUGHNESS_DEFAULT = 0.3     # %2196 initial value, and %2116's fallback


# --------------------------------------------------------------------------- helpers

def _img(path, noncolor=True):
    """Load once and reuse; Blender will happily hold twenty copies of the same file otherwise.

    The colour space is re-asserted on the REUSE path too, not just on load. An image datablock is
    shared, so any throwaway diagnostic material that sets `colorspace_settings` mutates it for
    every material at once -- that happened on 2026-07-25 (a key-mask probe forced the Loki base
    diffuse to Non-Color) and turned the whole animal brown. Rebuilding did not fix it because the
    reuse path returned early. Now a rebuild always repairs the setting.
    """
    tgt = os.path.normcase(os.path.abspath(path))
    want = "Non-Color" if noncolor else "sRGB"
    for i in bpy.data.images:
        # `_mip_img` copies carry the SAME filepath as their base, so they would match here and be
        # handed back as if they were full resolution. Skip them by name.
        if MIP_TAG in i.name:
            continue
        if i.filepath and os.path.normcase(bpy.path.abspath(i.filepath)) == tgt:
            if i.colorspace_settings.name != want:
                i.colorspace_settings.name = want
            return i
    im = bpy.data.images.load(path)
    im.colorspace_settings.name = want
    return im


def _mip_img(path, lod, noncolor=True):
    """The height slice box-filtered down `lod` mip levels, cached as its own datablock.

    WHY THIS EXISTS. The shader samples the height texture through mips -- `SampleBias(..., -0.5)`
    for the accumulator (`%985`) and an explicit `SampleLevel(LOD=%940)` for the 4-tap normal
    (`%1077-%1087`). Cycles does no mip-mapping on an Image Texture node: it samples full
    resolution and relies on many pixel samples for antialiasing.

    That difference is not cosmetic, because the palette gradient is a COSINE of the height.
    Averaging the height and then taking the cosine (what mips do) is not the same as taking the
    cosine and then averaging (what pixel-filtering does). The first gives every layer region one
    coherent colour -- the game's patches. The second sweeps 0.3-1.7 cycles inside each region and
    averages to grey, which is what we rendered for weeks.

    `lod` is in mip levels and is ROUNDED TO AN INTEGER: the image is reduced by 2x box filtering
    `round(lod)` times, exactly as a mip chain is built. Trilinear's fractional blend between two
    levels is not modelled -- it would need two texture nodes and a mix, and the difference is far
    below what we can currently measure against a screenshot.

    NOTE ON THE IMPLEMENTATION. This builds a GENERATED image and writes pixels into it rather
    than `base.copy()` + `Image.scale()`. A copy of a FILE-source image keeps its filepath, so
    Blender reloads the full-resolution pixels from disk and silently discards the scaling -- the
    first attempt did that and produced byte-identical renders at every mip level.
    """
    import numpy as np

    base = _img(path, noncolor=noncolor)
    n = int(round(lod))
    if n <= 0:
        return base
    name = f"{base.name}{MIP_TAG}{n}"
    existing = bpy.data.images.get(name)
    if existing is not None:
        return existing

    w, h = base.size
    buf = np.empty(w * h * 4, dtype=np.float32)
    base.pixels.foreach_get(buf)
    a = buf.reshape(h, w, 4)
    for _ in range(n):
        if a.shape[0] < 2 or a.shape[1] < 2:
            break
        hh, ww = a.shape[0] // 2 * 2, a.shape[1] // 2 * 2
        a = a[:hh, :ww].reshape(hh // 2, 2, ww // 2, 2, 4).mean(axis=(1, 3))

    img = bpy.data.images.new(name, a.shape[1], a.shape[0], alpha=True, float_buffer=True)
    img.pixels.foreach_set(np.ascontiguousarray(a, dtype=np.float32).ravel())
    img.update()        # without this the buffer is not committed and reads back as zeros
    img.colorspace_settings.name = "Non-Color" if noncolor else "sRGB"
    return img


def _sock(tree, node, key, value):
    """Set a default, accepting either an index or a socket name."""
    node.inputs[key].default_value = value
    return tree


def _new_group(name, inputs, outputs):
    """(group, group-input node, group-output node), rebuilt from scratch each run.

    An existing group of the same name is REMOVED, not reused, so an edit to this file always
    takes effect.

    That removal is destructive to anything already pointing at the group, which is fine for the
    per-material trees (they are rebuilt in the same call) but was NOT fine for the two shared
    helpers -- see `_shared`, which now adopts an in-use datablock rather than letting this run.
    """
    if name in bpy.data.node_groups:
        bpy.data.node_groups.remove(bpy.data.node_groups[name])
    g = bpy.data.node_groups.new(name, "ShaderNodeTree")
    for n, t in inputs:
        g.interface.new_socket(n, in_out="INPUT", socket_type=t)
    for n, t in outputs:
        g.interface.new_socket(n, in_out="OUTPUT", socket_type=t)
    return g, g.nodes.new("NodeGroupInput"), g.nodes.new("NodeGroupOutput")


def _mk(tree):
    """A tiny node factory: `m("ADD", a, b)` where a/b are sockets or numbers."""
    def m(op, *args, clamp=False, kind="ShaderNodeMath"):
        n = tree.nodes.new(kind)
        if kind == "ShaderNodeMath":
            n.operation = op
            n.use_clamp = clamp
        elif kind == "ShaderNodeVectorMath":
            n.operation = op
        for i, v in enumerate(args):
            if v is None:
                continue
            if hasattr(v, "is_output"):
                tree.links.new(v, n.inputs[i])
            else:
                n.inputs[i].default_value = v
        return n.outputs[0]
    return m


def layout(tree, dx=210, dy=200):
    """Spread a tree left-to-right by dependency depth. Call it after building.

    Nodes made in bulk never get a location, so without this every Math node lands on top of every
    other one at the origin and the graph is unreadable even though it is correct. Depth is the
    longest path from an unconnected input, which is what puts a node to the right of everything it
    consumes; the Group Output is forced to the last column so it never sits mid-graph.
    """
    nodes = list(tree.nodes)
    src = {n: [l.from_node for i in n.inputs for l in i.links] for n in nodes}
    depth = {}

    def d(n, seen=()):
        if n in depth:
            return depth[n]
        if n in seen:                      # shader trees are acyclic, but never hang on a cycle
            return 0
        depth[n] = 0 if not src[n] else 1 + max(d(s, seen + (n,)) for s in src[n])
        return depth[n]

    for n in nodes:
        d(n)
    last = max(depth.values(), default=0)
    for n in nodes:
        if n.type in ("GROUP_OUTPUT", "OUTPUT_MATERIAL"):
            depth[n] = last + 1
        elif n.type == "GROUP_INPUT":
            depth[n] = 0
    cols = {}
    for n in sorted(nodes, key=lambda n: (depth[n], n.name)):
        cols.setdefault(depth[n], []).append(n)
    for col, members in cols.items():
        for i, n in enumerate(members):
            n.location = (col * dx, -i * dy + (len(members) - 1) * dy * 0.5)
    return tree


_SHARED = {}


# The datablock name each shared-helper builder writes. Needed because `_shared` has to look the
# group up in `bpy.data` BEFORE calling the builder -- see below.
SHARED_GROUP_NAMES = {
    "blend_group": "JWE3_LayerBlend",
    "satcon_group": "JWE3_SatContrast",
    "roughness_overlay_group": "JWE3_RoughnessOverlay",
    "projection_group": "JWE3_Projection",
    "plane_blend_group": "JWE3_PlaneBlend",
}


def _shared(fn):
    """The shared helper group, ADOPTING an existing one that other materials still use.

    This used to rebuild unconditionally whenever the in-process cache was cold, and `build()`
    clears that cache on entry. `_new_group` REMOVES the datablock of the same name -- so building
    any material silently destroyed `JWE3_LayerBlend` and `JWE3_SatContrast` out from under every
    material built earlier, leaving each of their layer groups holding a socketless GROUP node.

    The damage was invisible and severe. With the blend group gone, a layer's mask reached nothing
    and `smoothstep` ran on the literal 0.5 default, so all eight layers composited at a flat 50%
    across the whole animal instead of within their masks. Everything still rendered; it just
    rendered an average of every swatch, and regions no layer covers -- eyes, teeth -- got graded
    when the game leaves them alone. Reloading this module in Blender did it too, since the cache
    lives in module state.

    So: reuse whatever is already in `bpy.data` and in use. The cost is that an edit to
    `blend_group`/`satcon_group` no longer takes effect on a rebuild within the same session --
    delete the datablock (or restart Blender) to pick one up. That is a far smaller trap than
    silently breaking every material already in the file.
    """
    key = fn.__name__
    cached = _SHARED.get(key)
    try:
        if cached is not None and cached.name:      # raises if the datablock was removed
            return cached
    except ReferenceError:
        pass
    name = SHARED_GROUP_NAMES.get(key)
    existing = bpy.data.node_groups.get(name) if name else None
    if existing is not None and existing.users:
        _SHARED[key] = existing
    else:
        _SHARED[key] = fn()
    return _SHARED[key]


def _smoothstep(m, x):
    """`x*x*(3 - 2*x)`. Blender's Math node has no SMOOTHSTEP; Map Range has one but drags in a
    clamp and two extra sockets. Both the mask term (%859-%862) and the albedo weight (%1906-%1909)
    are already in [0,1], so the bare polynomial is exact."""
    return m("MULTIPLY", m("MULTIPLY", x, x), m("SUBTRACT", 3.0, m("MULTIPLY", x, 2.0)))


# --------------------------------------------------------------------------- node groups

def blend_group():
    """One layer's height blend. Outputs the blend factor and both height accumulators.

        delta = (h*B - prevHeight*A) * 20000          # %1880-%1885
        t     = 2*smoothstep(mask) - 1                # %859-%862, %1882-%1883
        soft  = 1 - saturate(|t|)                     # %1886-%1888
        blend = saturate(((delta - t)*soft + t)*0.5 + 0.5)

    NOTE ON `pHeightBlendScaleA == pHeightBlendScaleB == 0`, which is most of Lokiceratops and a
    third of Spinosaurus. `delta` is then identically zero and the expression collapses to
    `blend = t*|t|/2 + 0.5` -- a smooth ramp driven by the mask alone, with the later layer winning
    wherever its mask is high. That IS what the shader computes; there is no hidden fallback in the
    GPU block (`hunt_layer_block.py` reads A and B straight out of memory and they match the FGM).
    cobra-tools' importer substitutes B=1.0 in this case, which is a JWE1/JWE2-era convenience and
    is NOT what JWE3 does -- keep the zero.
    """
    g, gin, gout = _new_group(
        "JWE3_LayerBlend",
        [("PrevHeight", "NodeSocketFloat"), ("LayerHeight", "NodeSocketFloat"),
         ("PrevBump", "NodeSocketFloat"), ("LayerBump", "NodeSocketFloat"),
         ("Mask", "NodeSocketFloat"), ("ScaleA", "NodeSocketFloat"),
         ("ScaleB", "NodeSocketFloat")],
        [("Blend", "NodeSocketFloat"), ("Height", "NodeSocketFloat"),
         ("Bump", "NodeSocketFloat")])
    m = _mk(g)
    sm = _smoothstep(m, gin.outputs["Mask"])
    t = m("MULTIPLY_ADD", sm, 2.0, -1.0)
    delta = m("MULTIPLY",
              m("SUBTRACT",
                m("MULTIPLY", gin.outputs["LayerHeight"], gin.outputs["ScaleB"]),
                m("MULTIPLY", gin.outputs["PrevHeight"], gin.outputs["ScaleA"])),
              SHARPNESS)
    soft = m("SUBTRACT", 1.0, m("ABSOLUTE", t), clamp=True)
    blend = m("MULTIPLY_ADD",
              m("ADD", m("MULTIPLY", m("SUBTRACT", delta, t), soft), t),
              0.5, 0.5, clamp=True)
    g.links.new(blend, gout.inputs["Blend"])
    for src, dst, out in (("PrevHeight", "LayerHeight", "Height"),
                          ("PrevBump", "LayerBump", "Bump")):
        mix = g.nodes.new("ShaderNodeMix")
        mix.data_type = "FLOAT"
        g.links.new(blend, mix.inputs["Factor"])
        g.links.new(gin.outputs[src], mix.inputs[2])
        g.links.new(gin.outputs[dst], mix.inputs[3])
        g.links.new(mix.outputs[0], gout.inputs[out])
    return layout(g)


def satcon_group():
    """Per-layer pDiffuseSaturation / pDiffuseContrast, around the shader's perceptual luma.

        lum = sqrt(dot(rgb, rgb*(0.2126,0.7152,0.0722)))      # %2077-%2081
        out = saturate( (((rgb - lum)*sat + lum - 0.5) * contrast) + 0.5 )

    The luma is a SQRT of a weighted sum of squares, not the usual linear dot product. Using the
    linear form desaturates strongly coloured layers noticeably.
    """
    g, gin, gout = _new_group(
        "JWE3_SatContrast",
        [("Color", "NodeSocketColor"), ("Saturation", "NodeSocketFloat"),
         ("Contrast", "NodeSocketFloat")],
        [("Color", "NodeSocketColor")])
    m = _mk(g)
    sep = g.nodes.new("ShaderNodeSeparateColor")
    g.links.new(gin.outputs["Color"], sep.inputs["Color"])
    weighted = m("MULTIPLY", gin.outputs["Color"], LUMA, kind="ShaderNodeVectorMath")
    dot = m("DOT_PRODUCT", gin.outputs["Color"], weighted, kind="ShaderNodeVectorMath")
    # VectorMath DOT_PRODUCT puts its scalar on the "Value" output, which is outputs[1].
    dot = dot.node.outputs["Value"]
    lum = m("SQRT", dot)
    comb = g.nodes.new("ShaderNodeCombineColor")
    for i, ch in enumerate(("Red", "Green", "Blue")):
        v = m("SUBTRACT", sep.outputs[i], lum)
        v = m("MULTIPLY", v, gin.outputs["Saturation"])
        v = m("ADD", v, m("SUBTRACT", lum, 0.5))
        v = m("MULTIPLY", v, gin.outputs["Contrast"])
        g.links.new(m("ADD", v, 0.5, clamp=True), comb.inputs[ch])
    g.links.new(comb.outputs["Color"], gout.inputs["Color"])
    return layout(g)


def roughness_overlay_group():
    """Exact JWE3 base/layer roughness Overlay, hidden behind one top-level node.

    The shader branches on the base-normal alpha:
        base < .5 -> 2*layer*base
        otherwise -> 1 - 2*(1-layer)*(1-base)

    Keeping the arithmetic inside a shared group prevents seven implementation-detail Math/Mix
    nodes from obscuring the material's top-level data flow.
    """
    g, gin, gout = _new_group(
        "JWE3_RoughnessOverlay",
        [("BaseRoughness", "NodeSocketFloat"), ("LayerRoughness", "NodeSocketFloat")],
        [("Roughness", "NodeSocketFloat")])
    m = _mk(g)
    base = gin.outputs["BaseRoughness"]
    layer = gin.outputs["LayerRoughness"]
    low = m("MULTIPLY", m("MULTIPLY", layer, base), 2.0)
    high = m(
        "SUBTRACT", 1.0,
        m("MULTIPLY",
          m("MULTIPLY", m("SUBTRACT", 1.0, layer), m("SUBTRACT", 1.0, base)), 2.0))
    base_is_low = m("LESS_THAN", base, 0.5)
    mix = g.nodes.new("ShaderNodeMix")
    mix.data_type = "FLOAT"
    g.links.new(base_is_low, mix.inputs["Factor"])
    g.links.new(high, mix.inputs[2])
    g.links.new(low, mix.inputs[3])
    g.links.new(mix.outputs[0], gout.inputs["Roughness"])
    return layout(g)


# --------------------------------------------------------------------------- the stack

def _swatch_uv(nt, source, p, mesh_uv, x, y):
    """Tile, offset and rotate the mesh UV, or one projection plane, into a layer's swatch space.

    The shader's steps (`projected_uv` and `layer_uv` in `_OSL_COORDINATES`), in game texture space:

        a = (uv - pUVOffset) * pUVTile
        p = rotate(a - pivot, angle) + pivot,  pivot = pUVRotationPosition, or y - 1 for mesh UVs

    `pUVRotationAngle` is a FRACTION OF 180 DEGREES, not radians (%1846-%1850 hold precomputed
    sin/cos; Spinosaurus layer 4 has angle -0.49 and the GPU block holds cos 0.03141 = cos(-0.49pi)).
    The -1 on the pivot's v is %1840 and is easy to miss.

    Blender's V runs the other way, so the turn is by -angle and the V terms change sign. That folds
    into one Mapping node: scale, turn, move. Checked against the shader by check_live_projection.
    """
    off = p.get("pUVOffset", [0.0, 0.0])
    tile = p.get("pUVTile", [1.0, 1.0])
    pivot = p.get("pUVRotationPosition", [0.0, 0.0])
    angle = -p.get("pUVRotationAngle", [0.0])[0] * math.pi
    a = -off[0] * tile[0] - pivot[0]
    # Mesh V arrives as 1 - v. A projection plane arrives as -v (see `projection_group`).
    b = (off[1] - 1.0) * tile[1] + pivot[1] - 1.0 if mesh_uv else off[1] * tile[1] + pivot[1]
    node = nt.nodes.new("ShaderNodeMapping")
    node.location = (x, y)
    nt.links.new(source, node.inputs["Vector"])
    node.inputs["Scale"].default_value = (tile[0], tile[1], 0.0)
    node.inputs["Rotation"].default_value = (0.0, 0.0, angle)
    node.inputs["Location"].default_value = (
        a * math.cos(angle) - b * math.sin(angle) + pivot[0],
        a * math.sin(angle) + b * math.cos(angle) - pivot[1], 0.0)
    return node.outputs[0]


PLANES = ("Top", "Side", "End")


def projection_group():
    """Split a position into the shader's three planes, with its weight for each.

    Shader 0300 samples (-X,-Z)*|Ny|, (-Z,-Y)*|Nx| and (-X,-Y)*|Nz| in game space, and Blender holds
    game (X,Y,Z) as (-X,-Z,Y). V is negated here to suit Blender's images.
    """
    g, gin, gout = _new_group(
        "JWE3_Projection", [("Position", "NodeSocketVector"), ("Normal", "NodeSocketVector")],
        [(name, "NodeSocketVector") for name in PLANES + ("Weights",)])
    m = _mk(g)
    split = g.nodes.new("ShaderNodeSeparateXYZ")
    g.links.new(gin.outputs["Position"], split.inputs[0])
    x, y, z = split.outputs
    for name, u, v in (("Top", x, m("MULTIPLY", y, -1.0)), ("Side", y, z), ("End", x, z)):
        g.links.new(m(None, u, v, kind="ShaderNodeCombineXYZ"), gout.inputs[name])

    def vec(op, *args):
        return m(op, *args, kind="ShaderNodeVectorMath")
    size = vec("ABSOLUTE", vec("NORMALIZE", gin.outputs["Normal"]))
    raw = vec("MULTIPLY", vec("SUBTRACT", size, (0.5735764503,) * 3), (4.0720658302,) * 3)
    raw = vec("MINIMUM", vec("MAXIMUM", raw, (0.0,) * 3), (1.0,) * 3)
    total = vec("DOT_PRODUCT", raw, (1.0,) * 3).node.outputs["Value"]
    g.links.new(vec("DIVIDE", raw, m("MAXIMUM", total, 1.0e-8)), gout.inputs["Weights"])
    return layout(g)


def plane_blend_group():
    """Mix the three planes' samples: Blender normal Z weighs Top, X weighs Side and Y weighs End."""
    g, gin, gout = _new_group(
        "JWE3_PlaneBlend", [(name, "NodeSocketColor") for name in PLANES] + [("Weights", "NodeSocketVector")],
        [("Color", "NodeSocketColor")])
    m = _mk(g)
    split = g.nodes.new("ShaderNodeSeparateXYZ")
    g.links.new(gin.outputs["Weights"], split.inputs[0])
    side, end, top = split.outputs
    out = (0.0, 0.0, 0.0)
    for name, weight in zip(PLANES, (top, side, end)):
        out = m("MULTIPLY_ADD", gin.outputs[name], weight, out, kind="ShaderNodeVectorMath")
    g.links.new(out, gout.inputs["Color"])
    return layout(g)


def _swatch_sample(g, image, uvs, weights, x, y, name=None):
    """One layer texture: a single sample on mesh UVs, or the three planes mixed by the shader's weights."""
    samples = []
    for i, uv in enumerate(uvs):
        tex = g.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.extension = "REPEAT"
        tex.location = (x - 300 * (len(uvs) > 1), y - 60 * i)
        g.links.new(uv, tex.inputs["Vector"])
        samples.append(tex)
    node = samples[0]
    if len(samples) > 1:
        node = g.nodes.new("ShaderNodeGroup")
        node.node_tree = _shared(plane_blend_group)
        node.location = (x, y)
        for tex, plane in zip(samples, PLANES):
            g.links.new(tex.outputs["Color"], node.inputs[plane])
        g.links.new(weights, node.inputs["Weights"])
    if name:
        node.name = name
    return node.outputs["Color"]


def _projection_position(nt, object_out, position_scale, position_center, x, y):
    """Centre and radius-normalise object position ONCE for the whole material.

    The old builder repeated these two nodes inside every projected layer.  JWE3 computes its
    cluster/object position before entering the 16-layer loop, so sharing it is both closer to the
    shader and materially cheaper for Cycles' per-shader stack.
    """
    centre = nt.nodes.new("ShaderNodeVectorMath")
    centre.operation = "SUBTRACT"
    centre.label = "JWE3 projection: model centre"
    centre.location = (x, y)
    nt.links.new(object_out, centre.inputs[0])
    centre.inputs[1].default_value = tuple(position_center)
    scale = nt.nodes.new("ShaderNodeVectorMath")
    scale.operation = "SCALE"
    scale.label = "JWE3 projection: 1 / model radius"
    scale.location = (x + 190, y)
    nt.links.new(centre.outputs[0], scale.inputs[0])
    scale.inputs[3].default_value = position_scale
    return scale.outputs[0]


_SWATCH_LOOKUP = {}


def _legacy_swatch_info(name):
    """Resolve old LayerJSONs that predate embedded custom-library metadata."""
    key = (name or "").lower()
    if key in _SWATCH_LOOKUP:
        return _SWATCH_LOOKUP[key]
    want = key + ("" if key.endswith(".fgm") else ".fgm")
    for folder in _paths.swatch_dirs():
        try:
            match = next((f for f in os.listdir(folder) if f.lower() == want), None)
            if not match:
                continue
            root = ET.parse(os.path.join(folder, match)).getroot()
            textures = {n.get("name", ""): (n.findtext("dependency_name") or "").strip()
                        for n in root.findall("./textures/textureinfo")}
            _SWATCH_LOOKUP[key] = (folder, textures)
            return _SWATCH_LOOKUP[key]
        except (OSError, ET.ParseError):
            continue
    _SWATCH_LOOKUP[key] = (None, {})
    return _SWATCH_LOOKUP[key]


def _slice_path(layer, slot, suffix=""):
    idx = layer.get("slices", {}).get(slot)
    if idx is None or idx < 0 or idx > 254:
        return None
    preferred = layer.get("swatch_library")
    dependencies = layer.get("swatch_textures", {})
    if not preferred or not dependencies:
        old_folder, old_dependencies = _legacy_swatch_info(layer.get("swatch"))
        preferred = preferred or old_folder
        dependencies = dependencies or old_dependencies
    dependency = dependencies.get(slot, "")
    prefix = os.path.splitext(dependency)[0] if dependency else f"{ARRAY_PREFIX}.{slot.lower()}"
    folders = ([preferred] if preferred else []) + _paths.swatch_dirs()
    seen = set()
    for folder in folders:
        if not folder:
            continue
        key = os.path.normcase(os.path.abspath(folder))
        if key in seen:
            continue
        seen.add(key)
        p = os.path.join(folder, f"{prefix}_[{idx:02d}]{suffix}.png")
        if os.path.isfile(p):
            return p
    return None


def missing_swatches(layers):
    """The swatches of the used layers whose height or colour texture is in none of the libraries."""
    return [layer["swatch"] for layer in layers if layer.get("used")
            and not (_slice_path(layer, "pHeightTexture") and _slice_path(layer, "pDiffuseTexture"))]


def _osl_quote(path):
    """Return an OSL string literal for a local texture path."""
    return '"' + os.path.abspath(path).replace("\\", "/").replace('"', '\\"') + '"'


def _osl_height_params(params, tile, material_scale=1.0):
    # Frame 13174, layer record +40. Shader 0300 %974-%979 expands two half floats.
    packed = struct.pack("<ee", params.get("pHeightScale", [0.0])[0],
                         params.get("pHeightOffset", [0.0])[0])
    scale, offset = struct.unpack("<ee", packed)
    # PS 0300 %977-979 and %1879 apply material scale after half decoding.
    factor = HEIGHT_SCALE * material_scale
    return scale / max(max(tile), 1e-6) * factor, offset * 0.01 * factor


_OSL_COORDINATES = r'''
float sat(float x) { return clamp(x, 0.0, 1.0); }
// 0300 %575-%595 and %802-%822 pack the filtered samples before %844-%846.
float mask_unorm8(float x) { return floor(sat(x) * 255.0) / 255.0; }
float smooth01(float x) { float t = sat(x); return t*t*(3.0 - 2.0*t); }
float wrap01(float x) { return x - floor(x); }

// 0300 %922-%940 and %1851-%1864. Take derivatives before wrapping.
float height_lod(vector coord)
{
    float footprint = max(length(Dx(coord)), length(Dy(coord)));
    return clamp(log2(max(1.0, footprint*512.0))-0.5, 0.0, 8.0);
}

// Frame 13174, SRV 3601: BC4_SNORM. Cobra PNGs store signed bytes biased by 128.
float signed_height(float h) { return clamp((255.0*h-128.0)/127.0, -1.0, 1.0); }
color height_colour(color sample_value) { return color(signed_height(sample_value[0])); }

float plane_mix(float prev, float next_h, float weight)
{
    float t = 2.0*weight - 1.0;
    float d = (next_h-prev)*10000.0;
    return mix(prev, next_h, sat(((d-t)*(1.0-sat(abs(t)))+t)*0.5+0.5));
}

// 0300 %987-%1029 uses height competition only for the blend accumulator.
// Slopes and roughness still use the original normal weights.
float plane_height(float hy, float hx, float hz, vector w, float amp, float bias)
{
    float yx = plane_mix(hy*amp+bias*w[1], hx*amp+bias*w[0], w[0]);
    return plane_mix(yx, hz*amp+bias*w[2], w[2]);
}

void projected_uv(float raw_u, float raw_v, float offset_u, float offset_v,
              float tile_u, float tile_v, float pivot_u, float pivot_v, float angle,
              output float uo, output float vo)
{
    // 0300 %941-%972 rotates about the unshifted pivot. The final +1
    // in %967 cancels under repeat wrapping only AFTER the rotation.
    float a = (raw_u - offset_u) * tile_u - pivot_u;
    float b = (raw_v - offset_v) * tile_v - pivot_v;
    float c = cos(angle);
    float s = sin(angle);
    uo = wrap01(a*c - b*s + pivot_u);
    vo = wrap01(a*s + b*c + pivot_v);
}

void layer_uv(vector warp, float raw_u, float raw_v, float offset_u, float offset_v,
              float tile_u, float tile_v, float pivot_u, float pivot_v, float angle,
              output float uo, output float vo)
{
    // Only the mesh UV branch shifts the pivot before rotation (%1840).
    projected_uv((raw_u-offset_u)*tile_u + warp[0], (raw_v-offset_v)*tile_v + warp[1],
                 0.0, 0.0, 1.0, 1.0,
                 pivot_u, pivot_v - 1.0, angle, uo, vo);
}
'''


def _osl_coordinates():
    # Cobra converts V to 1-V on import. Work in game UVs until the texture
    # lookup. Probed with PNG texel centres in Cycles CPU 4.5.9 and 5.2.6.
    row = "1.0-v" if bpy.app.version >= (5, 0, 0) else "v"
    return _OSL_COORDINATES + "float png_v(float v) { return " + row + "; }\n" + r'''
// Optional captured BC4 levels 0..8, stacked with one periodic texel on all edges.
float atlas_raw(string filename, float su, float tv, float level)
{
    float dim = 512.0 / exp2(level);
    float top = 1024.0-2.0*dim+2.0*level;
    float x = (1.0+wrap01(su)*dim)/514.0;
    float y = (top+1.0+wrap01(tv)*dim)/1040.0;
    color h = texture(filename, x, png_v(y), "width", 0.0, "interp", "bilinear");
    return h[0];
}

float atlas_level(string filename, float su, float tv, float level)
{
    return signed_height(atlas_raw(filename, su, tv, level));
}

float atlas_rough(string filename, float su, float tv)
{
    float lod = height_lod(vector(su, tv, 0.0));
    float lo = floor(lod);
    float a = atlas_raw(filename, su, tv, lo);
    if (lo == lod) return a;
    return mix(a, atlas_raw(filename, su, tv, lo+1.0), lod-lo);
}

float atlas_height(string filename, float su, float tv, float lod)
{
    float lo = floor(lod);
    float a = atlas_level(filename, su, tv, lo);
    if (lo == lod) return a;
    return mix(a, atlas_level(filename, su, tv, lo+1.0), lod-lo);
}

// OSL blends with black past the image edge, and ignores "wrap" for these files.
color repeat_sample(string filename, float su, float tv)
{
    // 512-square swatches. Explicitly interpolate across the last and first
    // texel centres when the bilinear footprint straddles a tile boundary.
    float edge = 0.5 / 512.0;
    float u0 = wrap01(su), v0 = png_v(wrap01(tv));
    float u1 = clamp(u0, edge, 1.0-edge);
    float v1 = clamp(v0, edge, 1.0-edge);
    float wu = abs(u0-u1)*512.0, wv = abs(v0-v1)*512.0;
    color row = texture(filename, u1, v1, "width", 0.0,
                        "missingcolor", color(1.0, 0.0, 1.0));
    if (wu > 0.0)
        row = mix(row, texture(filename, 1.0-u1, v1, "width", 0.0), wu);
    if (wv > 0.0) {
        color other = texture(filename, u1, 1.0-v1, "width", 0.0);
        if (wu > 0.0)
            other = mix(other, texture(filename, 1.0-u1, 1.0-v1, "width", 0.0), wu);
        row = mix(row, other, wv);
    }
    return row;
}
'''


def _height_lod_expr(projected, tile):
    if projected:
        return f"height_lod(q * {max(tile):.9g})"
    return f"height_lod(vector(UV[0]*{tile[0]:.9g}, UV[1]*{tile[1]:.9g}, 0.0))"


_REST_INPUTS = """    point RestPosition = point(0.0),
    vector RestNormal = vector(0.0),
    vector GameTangent = vector(0.0),
    float FlipBitangent = 0.0,
    vector WarpOffset = vector(0.0),
"""


def _osl_projection_basis(position):
    # VS 0299 exports decoded, unskinned position and normal as signatures
    # 11 and 10. PS 0300 uses these for both swatch coordinates and weights.
    return f'''
    int bound = dot(RestNormal, RestNormal) > 1.0e-10;
    point object_p = bound ? RestPosition : transform("common", "object", {position});
    vector blender_q = vector(object_p) - vector(ModelCenter);
    normal blender_n = bound ? normalize(normal(RestNormal)) : normalize(transform("common", "object", N));
    // PS 0300 %456-468 and %726-734 use the interpolated rest basis before normalization.
    vector raw_n = vector(-RestNormal[0], RestNormal[2], -RestNormal[1]);
    vector warp3 = GameTangent*WarpOffset[0] + cross(raw_n, GameTangent) *
                   (FlipBitangent > 0.5 ? -WarpOffset[1] : WarpOffset[1]);
'''


def captured_projection_options(obj):
    """Carry forward a capture already bound to this object's active OSL material."""
    mat = obj.active_material
    if obj.type != "MESH" or not mat or mat.get("jwe3_layer_backend") != "OSL" or not mat.node_tree:
        return {}
    stack = mat.node_tree.nodes.get("JWE3 OSL Layer Stack")
    if not stack or not stack.inputs.get("UV") or not stack.inputs["UV"].is_linked:
        return {}
    uv = stack.inputs["UV"].links[0].from_node
    if getattr(uv, "uv_map", "") != "JWE3_CapturedUV":
        return {}
    for socket, name, domain, kind in (
        ("RestPosition", "JWE3_CapturedPosition", "POINT", "FLOAT_VECTOR"),
        ("RestNormal", "ct_normals", "CORNER", "FLOAT_VECTOR"),
        ("GameTangent", "JWE3_GameTangent", "CORNER", "FLOAT_VECTOR"),
        ("FlipBitangent", "JWE3_FlipBitangent", "CORNER", "FLOAT"),
    ):
        attr = obj.data.attributes.get(name)
        link = stack.inputs[socket].links
        if (not attr or attr.domain != domain or attr.data_type != kind or not link
                or getattr(link[0].from_node, "attribute_name", "") != name):
            raise ValueError(f"Missing or invalid capture binding for {name}")
    if not obj.data.uv_layers.get(uv.uv_map) or stack.inputs["WarpOffset"].is_linked:
        raise ValueError("Expected captured UVs and a constant warp offset")
    return dict(layer_backend="OSL", projection_object=obj,
                projection_position_scale=stack.inputs["PositionScale"].default_value,
                projection_position_center=tuple(stack.inputs["ModelCenter"].default_value),
                captured_warp=tuple(stack.inputs["WarpOffset"].default_value))


def _bind_projection(obj, stack, height_group, captured_warp=None):
    """Supply object-space rest data to both OSL stages before deformation."""
    from array import array

    mesh = obj.data
    if obj.type != "MESH" or obj.mode != "OBJECT" or obj.is_evaluated:
        raise ValueError("Projection needs the original mesh object in Object Mode")

    def capture(name, domain, source, field):
        attr = mesh.attributes.get(name)
        if attr is not None and (attr.domain != domain or attr.data_type != "FLOAT_VECTOR"
                                 or not mesh.get("jwe3_projection_" + name)):
            raise ValueError(f"Cannot replace existing attribute {name}")
        values = array("f", [0.0]) * (3 * len(source))
        source.foreach_get(field, values)
        if attr is None:
            attr = mesh.attributes.new(name, "FLOAT_VECTOR", domain)
            mesh["jwe3_projection_" + name] = True
        attr.data.foreach_set("vector", values)
        return attr.name

    position = ("JWE3_CapturedPosition" if captured_warp is not None else
                capture("JWE3_RestPosition", "POINT", mesh.vertices, "co"))
    normals = mesh.attributes.get("ct_normals")
    if normals and normals.domain == "CORNER" and normals.data_type == "FLOAT_VECTOR":
        normal = normals.name
    else:
        normal = capture("JWE3_RestNormal", "CORNER", mesh.corner_normals, "vector")
    mesh.update()
    height = height_group.nodes["JWE3 OSL Height Normal"]
    bindings = [("RestPosition", position), ("RestNormal", normal)]
    if captured_warp is not None:
        bindings.extend([("GameTangent", "JWE3_GameTangent"), ("FlipBitangent", "JWE3_FlipBitangent")])
    for script in (stack, height):
        tree = script.id_data
        if captured_warp is not None:
            script.inputs["WarpOffset"].default_value = captured_warp
        for index, (socket, name) in enumerate(bindings):
            attr = tree.nodes.new("ShaderNodeAttribute")
            attr.attribute_name = name
            attr.label = name
            attr.location = (script.location.x - 280, script.location.y - 520 - 220 * index)
            output = "Fac" if socket == "FlipBitangent" else "Vector"
            tree.links.new(attr.outputs[output], script.inputs[socket])


def _osl_layer_stack_source(layer_entries, shader_name):
    """Generate one compact OSL shader for the complete ordered layer stack.

    Cycles' ordinary node backend overflows when several independently transformed projected
    texture branches remain live inside the full dinosaur graph.  Keeping the entire loop in one
    OSL Script node avoids that SVM pressure and, unlike Blender BOX sampling, preserves shader
    0300's sharpened three-plane weights. Texture names are literals because Blender deliberately
    omits OSL string parameters from Script-node sockets.
    """
    out = [_osl_coordinates(), r'''

color projected_sample(string filename, vector q, vector weights,
                       float offset_u, float offset_v, float tile_u, float tile_v,
                       float pivot_u, float pivot_v, float angle,
                       int height_only, float amp, float bias, float lod)
{
    float uy, vy, ux, vx, uz, vz;
    // Shader 0300: (-X,-Z)*|Ny|, (-Z,-Y)*|Nx|, (-X,-Y)*|Nz|.
    projected_uv(-q[0], -q[2], offset_u, offset_v, tile_u, tile_v,
             pivot_u, pivot_v, angle, uy, vy);
    projected_uv(-q[2], -q[1], offset_u, offset_v, tile_u, tile_v,
             pivot_u, pivot_v, angle, ux, vx);
    projected_uv(-q[0], -q[1], offset_u, offset_v, tile_u, tile_v,
             pivot_u, pivot_v, angle, uz, vz);
    // Packed red is BC4_UNORM. Each plane uses its own footprint with -0.5 bias.
    if (height_only == 0 && lod >= 0.0)
        return color(atlas_rough(filename, uy, vy)*weights[1] +
                     atlas_rough(filename, ux, vx)*weights[0] +
                     atlas_rough(filename, uz, vz)*weights[2]);
    if (height_only != 0 && lod >= 0.0)
        return color(plane_height(atlas_height(filename, uy, vy, lod),
                                  atlas_height(filename, ux, vx, lod),
                                  atlas_height(filename, uz, vz, lod), weights, amp, bias));
    color plane_y = repeat_sample(filename, uy, vy);
    color plane_x = repeat_sample(filename, ux, vx);
    color plane_z = repeat_sample(filename, uz, vz);
    if (height_only != 0)
        return color(plane_height(signed_height(plane_y[0]), signed_height(plane_x[0]),
                                  signed_height(plane_z[0]), weights, amp, bias));
    return plane_y*weights[1] + plane_x*weights[0] + plane_z*weights[2];
}

// Swatch diffuse and remap textures hold sRGB. OSL's texture() returns the raw bytes.
float srgb_channel(float v)
{
    return v <= 0.04045 ? v/12.92 : pow((v+0.055)/1.055, 2.4);
}

color srgb_to_linear(color c)
{
    return color(srgb_channel(c[0]), srgb_channel(c[1]), srgb_channel(c[2]));
}

color sat_contrast(color value, float saturation, float contrast)
{
    float lum = sqrt(value[0]*value[0]*0.2126
                   + value[1]*value[1]*0.7152
                   + value[2]*value[2]*0.0722);
    return color(
        sat(((value[0]-lum)*saturation + lum-0.5)*contrast + 0.5),
        sat(((value[1]-lum)*saturation + lum-0.5)*contrast + 0.5),
        sat(((value[2]-lum)*saturation + lum-0.5)*contrast + 0.5));
}
''']
    out.append("shader %s(\n" % shader_name)
    out.append("    point UV = point(0.0),\n")
    out.append("    point ModelCenter = point(0.0),\n")
    out.append("    float PositionScale = 1.0,\n")
    out.append("    float ReliefScale = 1.0,\n")
    out.append(_REST_INPUTS)
    out.append("    int RoughLayerLimit = 16,\n")
    out.append("    output color Albedo = color(0.5),\n")
    out.append("    output float Height = 0.0,\n")
    out.append("    output float Bump = 0.0,\n")
    out.append("    output float Rough = 0.3,\n")
    out.append("    output float Weight = 0.0,\n")
    out.append("    output normal DetailNormal = normal(0.0, 0.0, 1.0))\n{\n")
    out.append(_osl_projection_basis("P"))
    out.append(r'''
    // Cobra import: B(X,Y,Z)=G(-X,-Z,Y); invert it before game-space projection.
    vector q = vector(-blender_q[0], blender_q[2], -blender_q[1])*PositionScale;
    normal game_n = normalize(normal(-blender_n[0], blender_n[2], -blender_n[1]));
    vector raw_w = vector(
        sat((abs(game_n[0])-0.5735764503)*4.0720658302),
        sat((abs(game_n[1])-0.5735764503)*4.0720658302),
        sat((abs(game_n[2])-0.5735764503)*4.0720658302));
    vector weights = raw_w / max(raw_w[0]+raw_w[1]+raw_w[2], 1.0e-8);

    float accum_height = 0.0;
    float accum_bump = 0.0;
    color accum_albedo = color(0.5);
    float accum_rough = 0.3;
    float accum_weight = 0.0;
''')

    for ordinal, (layer, mask_path) in enumerate(layer_entries):
        p = layer.get("params", {})
        off = p.get("pUVOffset", [0.0, 0.0])
        tile = p.get("pUVTile", [1.0, 1.0])
        pivot = p.get("pUVRotationPosition", [0.0, 0.0])
        angle = p.get("pUVRotationAngle", [0.0])[0] * math.pi
        projected = bool(p.get("pUVEnableProjection", [0])[0])
        args = (f"q + warp3/{max(*tile, 1e-6):.9g}, weights, {off[0]:.9g}, {off[1]:.9g}, {tile[0]:.9g}, "
                f"{tile[1]:.9g}, {pivot[0]:.9g}, {pivot[1]:.9g}, {angle:.9g}")
        uv_setup = (f"float su_{ordinal}, tv_{ordinal};\n"
                    f"    layer_uv(WarpOffset, UV[0], 1.0-UV[1], {off[0]:.9g}, {off[1]:.9g}, "
                    f"{tile[0]:.9g}, {tile[1]:.9g}, {pivot[0]:.9g}, "
                    f"{pivot[1]:.9g}, {angle:.9g}, su_{ordinal}, tv_{ordinal});\n")
        out.append(f"\n    // Layer {layer.get('layer_no', ordinal + 1):02d}: {layer.get('swatch', '')}\n")
        # Mirrored shells may be shifted into U=1..2. OSL's texture() does not reliably inherit
        # the source texture's repeat mode, so sample the blend masks with the same explicit
        # periodic wrapping used by the layer swatches. Without this, the shifted half receives
        # a black mask and remains at the initial (wet-looking) roughness of 0.3.
        out.append(f"    color mask_color_{ordinal} = texture({_osl_quote(mask_path)}, "
                   f"wrap01(UV[0]), png_v(wrap01(1.0-UV[1])), \"missingcolor\", color(0.0));\n")
        # Cobra has already split the source RGBA array into one grayscale PNG per channel.
        # Read the grayscale value for every `_R/_G/_B/_A` file; `_A.png`'s PNG alpha is merely
        # opaque storage metadata and reading it would make that layer cover the whole animal.
        out.append(f"    float mask_{ordinal} = mask_unorm8(mask_color_{ordinal}[0]);\n")
        if not projected:
            out.append("    " + uv_setup)

        hscale, hoff = _osl_height_params(p, tile, layer.get("material_height_scale", 1.0))
        samples = {}
        for slot, suffix, fallback in (("pHeightTexture", "", "color(0.0)"),
                                       ("pDiffuseTexture", "", "color(0.5)"),
                                       ("pPackedTexture", "_RGB", f"color({ROUGHNESS_DEFAULT})")):
            path = _slice_path(layer, slot, suffix)
            var = {"pHeightTexture": "height_tex", "pDiffuseTexture": "diffuse_tex",
                   "pPackedTexture": "packed_tex"}[slot] + f"_{ordinal}"
            if path:
                is_height = int(slot == "pHeightTexture")
                atlas = layer.get("height_mip_atlas") if is_height else None
                if slot == "pPackedTexture":
                    atlas = layer.get("rough_mip_atlas")
                lod = _height_lod_expr(projected, tile) if atlas else "-1.0"
                if atlas:
                    path = atlas
                expr = (f"projected_sample({_osl_quote(path)}, {args}, {is_height}, "
                        f"{hscale:.9g}, {hoff:.9g}, {lod})" if projected else
                        f"repeat_sample({_osl_quote(path)}, su_{ordinal}, tv_{ordinal})")
                if atlas and not projected and not is_height:
                    expr = f"color(atlas_rough({_osl_quote(path)}, su_{ordinal}, tv_{ordinal}))"
                elif atlas and not projected:
                    expr = f"color(atlas_height({_osl_quote(path)}, su_{ordinal}, tv_{ordinal}, {lod}))"
                elif is_height and not projected:
                    expr = f"height_colour({expr})"
                if slot == "pDiffuseTexture":
                    expr = f"srgb_to_linear({expr})"
            else:
                expr = fallback
            out.append(f"    color {var} = {expr};\n")
            samples[slot] = var

        if projected:
            out.append(f"    float layer_height_{ordinal} = {samples['pHeightTexture']}[0];\n")
            out.append(f"    float layer_bump_{ordinal} = layer_height_{ordinal}-({hoff:.9g});\n")
        else:
            out.append(f"    float layer_bump_{ordinal} = {samples['pHeightTexture']}[0]*{hscale:.9g};\n")
            out.append(f"    float layer_height_{ordinal} = layer_bump_{ordinal}+{hoff:.9g};\n")
        scale_a = p.get("pHeightBlendScaleA", [0.0])[0]
        scale_b = p.get("pHeightBlendScaleB", [0.0])[0]
        out.append(f"    float mt_{ordinal} = 2.0*smooth01(mask_{ordinal})-1.0;\n")
        out.append(f"    float delta_{ordinal} = (layer_height_{ordinal}*{scale_b:.9g} "
                   f"- accum_height*{scale_a:.9g})*{SHARPNESS:.9g};\n")
        out.append(f"    float soft_{ordinal} = 1.0-sat(abs(mt_{ordinal}));\n")
        out.append(f"    float blend_{ordinal} = sat(((delta_{ordinal}-mt_{ordinal})*soft_{ordinal} "
                   f"+ mt_{ordinal})*0.5+0.5);\n")

        diffuse = samples["pDiffuseTexture"]
        remap_idx = int(p.get("pRemapLutIndex", [-1])[0])
        remap_path = _slice_path(layer, "pRemapTexture")
        colour_var = diffuse
        if remap_idx >= 0 and remap_path:
            out.append(f"    float remap_u_{ordinal} = ({diffuse}[0]*0.2126 + {diffuse}[1]*0.7152 "
                       f"+ {diffuse}[2]*0.0722)*0.96875+0.015625;\n")
            # Blender 4.5 OSL presented the extracted PNG's DirectX row order directly, unlike an
            # Image Texture node. Blender 5.x changed OptiX OSL texture orientation to match the
            # node path: retaining the 4.5 coordinate selects the LUT's red filler rows. Keep the
            # version split until the upstream change can be narrowed to an exact release.
            remap_v = remap_idx * 0.0625 + 0.03125
            if bpy.app.version >= (5, 0, 0):
                remap_v = 1.0 - remap_v
            out.append(f"    color remap_{ordinal} = srgb_to_linear(texture({_osl_quote(remap_path)}, "
                       f"remap_u_{ordinal}, {remap_v:.9g}, \"missingcolor\", color(1.0,0.0,1.0)));\n")
            colour_var = f"remap_{ordinal}"
        satv = p.get("pDiffuseSaturation", [1.0])[0]
        contrast = p.get("pDiffuseContrast", [1.0])[0]
        out.append(f"    color layer_albedo_{ordinal} = sat_contrast({colour_var}, "
                   f"{satv:.9g}, {contrast:.9g});\n")
        out.append(f"    float albedo_blend_{ordinal} = smooth01(blend_{ordinal});\n")
        weight = abs(layer.get("swatch_colour_weight", 1.0)) * p.get(
            "pGlobalColouringWeight", [1.0])[0]
        out.append(f"    accum_height = mix(accum_height, layer_height_{ordinal}, blend_{ordinal});\n")
        out.append(f"    accum_bump = mix(accum_bump, layer_bump_{ordinal}, blend_{ordinal});\n")
        out.append(f"    accum_albedo = mix(accum_albedo, layer_albedo_{ordinal}, albedo_blend_{ordinal});\n")
        out.append(f"    if (RoughLayerLimit >= {ordinal + 1})\n")
        out.append(f"        accum_rough = mix(accum_rough, {samples['pPackedTexture']}[0], "
                   f"blend_{ordinal});\n")
        out.append(f"    accum_weight = mix(accum_weight, {weight:.9g}, albedo_blend_{ordinal});\n")

    out.append(r'''
    Albedo = accum_albedo;
    Height = accum_height;
    Bump = accum_bump;
    Rough = accum_rough;
    Weight = accum_weight;
    // The colour/height stack is intentionally derivative-free. Asking OptiX to differentiate
    // this complete texture program fails compilation; relief is supplied by a separate compact
    // normal stage so the stable OSL albedo backend remains usable.
    DetailNormal = normalize(N);
}
''')
    return "".join(out)


def _osl_layer_stack_node(nt, layer_entries, mat_name, position_scale, position_center):
    """Create the single generated OSL node used by the accurate backend."""
    safe = "".join(ch if ch.isalnum() else "_" for ch in mat_name)
    shader_name = f"JWE3_LayerStack_{safe}"
    text_name = f"{shader_name}.osl"
    source = _osl_layer_stack_source(layer_entries, shader_name)
    script_text = bpy.data.texts.get(text_name) or bpy.data.texts.new(text_name)
    script_text.clear()
    script_text.write(source)
    node = nt.nodes.new("ShaderNodeScript")
    node.mode = "INTERNAL"
    node.script = script_text
    node.name = "JWE3 OSL Layer Stack"
    node.label = "Accurate OSL: complete layer stack"
    node.width = 300
    node.update()
    if "ModelCenter" in node.inputs:
        node.inputs["ModelCenter"].default_value = tuple(position_center)
    if "PositionScale" in node.inputs:
        node.inputs["PositionScale"].default_value = position_scale
    if "ReliefScale" in node.inputs:
        node.inputs["ReliefScale"].default_value = 1.0
    return node


def _osl_height_normal_source(layer_entries, shader_name, screen_slopes=False):
    """Compact height-only OSL stage.

    OptiX cannot differentiate the complete colour/remap/roughness program, but the layer normal
    only needs blend masks and height slices. Keeping those lookups in a second script makes the
    derivative program small enough while preserving the exact layer height/blend order.
    """
    out = [_osl_coordinates(), r'''

void height_sample(string filename, float su, float tv, float lod,
                   output float h, output float du, output float dv)
{
    // Extracted swatch-array slices are 512x512. Return derivatives per normalised texture
    // coordinate, using the same four-neighbour central difference as shader 0300.
    float e = 0.001953125;
    if (lod >= 0.0) {
        float step_uv = e*exp2(lod);
        h = atlas_height(filename, su, tv, lod);
        du = (atlas_height(filename, su+step_uv, tv, lod)
            - atlas_height(filename, su-step_uv, tv, lod))/(2.0*step_uv);
        dv = (atlas_height(filename, su, tv+step_uv, lod)
            - atlas_height(filename, su, tv-step_uv, lod))/(2.0*step_uv);
        return;
    }
    color hc = repeat_sample(filename, su, tv);
    color hr = repeat_sample(filename, su+e, tv);
    color hl = repeat_sample(filename, su-e, tv);
    color hu = repeat_sample(filename, su, tv+e);
    color hd = repeat_sample(filename, su, tv-e);
    h = signed_height(hc[0]);
    du = (signed_height(hr[0]) - signed_height(hl[0])) * 256.0;
    dv = (signed_height(hu[0]) - signed_height(hd[0])) * 256.0;
}

color projected_sample(string filename, vector q, vector weights,
                       float offset_u, float offset_v, float tile_u, float tile_v,
                       float pivot_u, float pivot_v, float angle)
{
    float uy, vy, ux, vx, uz, vz;
    projected_uv(-q[0], -q[2], offset_u, offset_v, tile_u, tile_v,
             pivot_u, pivot_v, angle, uy, vy);
    projected_uv(-q[2], -q[1], offset_u, offset_v, tile_u, tile_v,
             pivot_u, pivot_v, angle, ux, vx);
    projected_uv(-q[0], -q[1], offset_u, offset_v, tile_u, tile_v,
             pivot_u, pivot_v, angle, uz, vz);
    color plane_y = repeat_sample(filename, uy, vy);
    color plane_x = repeat_sample(filename, ux, vx);
    color plane_z = repeat_sample(filename, uz, vz);
    return plane_y*weights[1] + plane_x*weights[0] + plane_z*weights[2];
}
''']
    out.append("shader %s(\n" % shader_name)
    out.append("    point UV = point(0.0),\n")
    out.append("    point ModelCenter = point(0.0),\n")
    out.append("    float PositionScale = 1.0,\n")
    out.append(_REST_INPUTS)
    native_relief = bpy.app.version >= (5, 0, 0) and not screen_slopes
    if screen_slopes:
        out.append("    vector BaseNormal = vector(0.0), float Strength = 1.0,\n")
        out.append("    output vector SurfaceNormal = vector(0.0),\n")
    if native_relief:
        # Cycles offsets linked position inputs when evaluating Bump. An
        # implicit P inside the Script stays fixed and loses projected relief.
        out.append("    point WorldPosition = point(0.0),\n")
        for ordinal in range(len(layer_entries)):
            out.append(f"    output float LayerHeight{ordinal:02d} = 0.0,\n")
            out.append(f"    output float LayerBlend{ordinal:02d} = 0.0,\n")
    out.append("    output vector UVGradient = vector(0.0),\n")
    out.append("    output vector ProjectedDelta = vector(0.0))\n{\n")
    position = "WorldPosition" if native_relief else "P"
    out.append(_osl_projection_basis(position))
    if screen_slopes:
        # Cycles leaves the derivative of a linked warp texture unset, so Dx(warp3) is sometimes
        # garbage. Treat the offset as constant across the footprint and differentiate its basis.
        out.append('''
    float warp_v = FlipBitangent > 0.5 ? -WarpOffset[1] : WarpOffset[1];
    vector warp_dx = WarpOffset[0]*Dx(GameTangent) + warp_v*Dx(cross(raw_n, GameTangent));
    vector warp_dy = WarpOffset[0]*Dy(GameTangent) + warp_v*Dy(cross(raw_n, GameTangent));
''')
    out.append(r'''
    vector q = vector(-blender_q[0], blender_q[2], -blender_q[1])*PositionScale;
    normal game_n = normalize(normal(-blender_n[0], blender_n[2], -blender_n[1]));
    vector raw_w = vector(
        sat((abs(game_n[0])-0.5735764503)*4.0720658302),
        sat((abs(game_n[1])-0.5735764503)*4.0720658302),
        sat((abs(game_n[2])-0.5735764503)*4.0720658302));
    vector weights = raw_w / max(raw_w[0]+raw_w[1]+raw_w[2], 1.0e-8);
    float accum_height = 0.0;
    float accum_bump = 0.0;
    vector accum_uv_gradient = vector(0.0);
    vector accum_projected_gradient = vector(0.0);
''')
    for ordinal, (layer, mask_path) in enumerate(layer_entries):
        p = layer.get("params", {})
        off = p.get("pUVOffset", [0.0, 0.0])
        tile = p.get("pUVTile", [1.0, 1.0])
        pivot = p.get("pUVRotationPosition", [0.0, 0.0])
        angle = p.get("pUVRotationAngle", [0.0])[0] * math.pi
        projected = bool(p.get("pUVEnableProjection", [0])[0])
        out.append(f"\n    color hm_{ordinal} = texture({_osl_quote(mask_path)}, "
                   f"wrap01(UV[0]), png_v(wrap01(1.0-UV[1])), \"missingcolor\", color(0.0));\n")
        out.append(f"    float mask_{ordinal} = mask_unorm8(hm_{ordinal}[0]);\n")
        hp = _slice_path(layer, "pHeightTexture")
        atlas = layer.get("height_mip_atlas") if hp else None
        lod = _height_lod_expr(projected, tile) if atlas else "-1.0"
        if atlas:
            hp = atlas
        hscale, hoff = _osl_height_params(p, tile, layer.get("material_height_scale", 1.0))
        scale_a = p.get("pHeightBlendScaleA", [0.0])[0]
        scale_b = p.get("pHeightBlendScaleB", [0.0])[0]
        if hp and projected:
            # Three projected planes. Convert each texture-space central difference back through
            # layer rotation/tile, then into game-space q derivatives before screen projection.
            args = (f"{off[0]:.9g}, {off[1]:.9g}, {tile[0]:.9g}, {tile[1]:.9g}, "
                    f"{pivot[0]:.9g}, {pivot[1]:.9g}, {angle:.9g}")
            out.append(f"    float uy_{ordinal}, vy_{ordinal}, ux_{ordinal}, vx_{ordinal}, "
                       f"uz_{ordinal}, vz_{ordinal};\n")
            out.append(f"    vector shifted_{ordinal} = q + warp3/{max(*tile, 1e-6):.9g};\n")
            for plane, i, j in (("y", 0, 2), ("x", 2, 1), ("z", 0, 1)):
                out.append(f"    projected_uv(-shifted_{ordinal}[{i}], -shifted_{ordinal}[{j}], "
                           f"{args}, u{plane}_{ordinal}, v{plane}_{ordinal});\n")
            for plane, uvar, vvar in (("y", "uy", "vy"), ("x", "ux", "vx"),
                                      ("z", "uz", "vz")):
                out.append(f"    float hh{plane}_{ordinal}, du{plane}_{ordinal}, dv{plane}_{ordinal};\n")
                out.append(f"    height_sample({_osl_quote(hp)}, {uvar}_{ordinal}, {vvar}_{ordinal}, {lod}, "
                           f"hh{plane}_{ordinal}, du{plane}_{ordinal}, dv{plane}_{ordinal});\n")
                out.append(f"    float gr1{plane}_{ordinal} = "
                           f"(du{plane}_{ordinal}*cos({angle:.9g})+dv{plane}_{ordinal}*sin({angle:.9g}))"
                           f"*{tile[0]:.9g};\n")
                out.append(f"    float gr2{plane}_{ordinal} = "
                           f"(-du{plane}_{ordinal}*sin({angle:.9g})+dv{plane}_{ordinal}*cos({angle:.9g}))"
                           f"*{tile[1]:.9g};\n")
            out.append(f"    float hs_{ordinal} = hhy_{ordinal}*weights[1] + "
                       f"hhx_{ordinal}*weights[0] + hhz_{ordinal}*weights[2];\n")
            out.append(f"    vector gq_{ordinal} = vector("
                       f"-gr1y_{ordinal}*weights[1]-gr1z_{ordinal}*weights[2], "
                       f"-gr2x_{ordinal}*weights[0]-gr2z_{ordinal}*weights[2], "
                       f"-gr2y_{ordinal}*weights[1]-gr1x_{ordinal}*weights[0])*{hscale:.9g};\n")
            if screen_slopes:
                # Differentiate the warped rest coordinates, never the plane weights.
                warp_tile = f"{max(*tile, 1e-6):.9g}"
                out.append(f"    vector lgp_{ordinal} = vector(dot(gq_{ordinal}, Dx(q) + warp_dx/{warp_tile}), "
                           f"dot(gq_{ordinal}, Dy(q) + warp_dy/{warp_tile}), 0.0);\n")
            else:
                out.append(f"    vector lgp_{ordinal} = transform(\"object\", \"common\", "
                           f"vector(-gq_{ordinal}[0], -gq_{ordinal}[2], gq_{ordinal}[1])"
                           f"*PositionScale);\n")
            out.append(f"    vector lgu_{ordinal} = vector(0.0);\n")
        elif hp:
            out.append(f"    float hu_{ordinal}, hv_{ordinal};\n")
            out.append(f"    layer_uv(WarpOffset, UV[0], 1.0-UV[1], {off[0]:.9g}, {off[1]:.9g}, "
                       f"{tile[0]:.9g}, {tile[1]:.9g}, {pivot[0]:.9g}, "
                       f"{pivot[1]:.9g}, {angle:.9g}, hu_{ordinal}, hv_{ordinal});\n")
            out.append(f"    float hs_{ordinal}, hdu_{ordinal}, hdv_{ordinal};\n")
            out.append(f"    height_sample({_osl_quote(hp)}, hu_{ordinal}, hv_{ordinal}, {lod}, "
                       f"hs_{ordinal}, hdu_{ordinal}, hdv_{ordinal});\n")
            out.append(f"    float hgu_{ordinal} = (hdu_{ordinal}*cos({angle:.9g})+"
                       f"hdv_{ordinal}*sin({angle:.9g}))*{tile[0]:.9g}*{hscale:.9g};\n")
            out.append(f"    float hgv_{ordinal} = (-hdu_{ordinal}*sin({angle:.9g})+"
                       f"hdv_{ordinal}*cos({angle:.9g}))*{tile[1]:.9g}*{hscale:.9g};\n")
            out.append(f"    vector lgu_{ordinal} = vector(hgu_{ordinal}, -hgv_{ordinal}, 0.0);\n")
            out.append(f"    vector lgp_{ordinal} = vector(0.0);\n")
        else:
            out.append(f"    float hs_{ordinal} = 0.0;\n")
            out.append(f"    vector lgu_{ordinal} = vector(0.0);\n")
            out.append(f"    vector lgp_{ordinal} = vector(0.0);\n")
        out.append(f"    float bump_{ordinal} = hs_{ordinal}*{hscale:.9g};\n")
        if hp and projected:
            out.append(f"    float height_{ordinal} = plane_height(hhy_{ordinal}, hhx_{ordinal}, "
                       f"hhz_{ordinal}, weights, {hscale:.9g}, {hoff:.9g});\n")
        else:
            out.append(f"    float height_{ordinal} = bump_{ordinal}+{hoff:.9g};\n")
        out.append(f"    float mt_{ordinal} = 2.0*smooth01(mask_{ordinal})-1.0;\n")
        out.append(f"    float delta_{ordinal} = (height_{ordinal}*{scale_b:.9g} "
                   f"- accum_height*{scale_a:.9g})*{SHARPNESS:.9g};\n")
        out.append(f"    float soft_{ordinal} = 1.0-sat(abs(mt_{ordinal}));\n")
        out.append(f"    float blend_{ordinal} = sat(((delta_{ordinal}-mt_{ordinal})*soft_{ordinal} "
                   f"+ mt_{ordinal})*0.5+0.5);\n")
        out.append(f"    accum_height = mix(accum_height, height_{ordinal}, blend_{ordinal});\n")
        out.append(f"    accum_bump = mix(accum_bump, bump_{ordinal}, blend_{ordinal});\n")
        out.append(f"    accum_uv_gradient = mix(accum_uv_gradient, lgu_{ordinal}, blend_{ordinal});\n")
        out.append(f"    accum_projected_gradient = mix(accum_projected_gradient, "
                   f"lgp_{ordinal}, blend_{ordinal});\n")
    if native_relief:
        for ordinal in range(len(layer_entries)):
            out.append(f"    LayerHeight{ordinal:02d} = bump_{ordinal};\n")
            out.append(f"    LayerBlend{ordinal:02d} = blend_{ordinal};\n")
    if screen_slopes:
        out.append(r'''
    // PS 0300 %2193-2207, %2606-2660. Reconstruct the surface gradient
    // after blending slopes. No derivative of the mask or blend factors.
    float hx = (accum_projected_gradient[0] + dot(accum_uv_gradient, Dx(UV))) * Strength;
    float hy = (accum_projected_gradient[1] + dot(accum_uv_gradient, Dy(UV))) * Strength;
    vector base_n = normalize(BaseNormal);
    vector rx = cross(Dy(P), base_n);
    vector ry = cross(base_n, Dx(P));
    float det = dot(Dx(P), rx);
    SurfaceNormal = normalize(base_n - (rx*hx + ry*hy)*sign(det)/max(abs(det), 1.0e-9));
}
''')
        return "".join(out)
    out.append(r'''
    // OptiX returns zero for Dx(P), Dx(UV), dPdu and dPdv in this Script-node path. Keep UV-space
    // slopes separate for Blender's Tangent Normal Map node; projected gradients already have a
    // known game/object-space basis and are returned in common space.
    UVGradient = -accum_uv_gradient;
    ProjectedDelta = -accum_projected_gradient;
}
''')
    return "".join(out)


def _osl_height_normal_node(nt, layer_entries, mat_name, position_scale, position_center, screen_slopes=False):
    safe = "".join(ch if ch.isalnum() else "_" for ch in mat_name)
    shader_name = f"JWE3_HeightNormal_{safe}"
    if screen_slopes:
        shader_name = f"JWE3_Slopes_{safe}"
    script_text = bpy.data.texts.get(f"{shader_name}.osl") or bpy.data.texts.new(
        f"{shader_name}.osl")
    script_text.clear()
    script_text.write(_osl_height_normal_source(layer_entries, shader_name, screen_slopes))
    node = nt.nodes.new("ShaderNodeScript")
    node.mode = "INTERNAL"
    node.script = script_text
    node.name = "JWE3 OSL Height Normal"
    node.label = "Accurate OSL: compact height normal"
    node.width = 300
    node.update()
    if "ModelCenter" in node.inputs:
        node.inputs["ModelCenter"].default_value = tuple(position_center)
    if "PositionScale" in node.inputs:
        node.inputs["PositionScale"].default_value = position_scale
    return node


def _recover_slope_group(name):
    """Recover N minus the tangent slope before mixing (0300 %2641-%2657).

    Blender Bump gives B = normalize(N - slope). For a unit base N and
    tangent slope, B / dot(B,N) restores the vector before normalization.
    Mixing those vectors preserves N and blends only slopes. Cycles still
    estimates derivatives differently from Frontier's texture taps.
    """
    g, src, dst = _new_group(name, [("Base", "NodeSocketVector"),
                                   ("Bumped", "NodeSocketVector")],
                            [("Unnormalized", "NodeSocketVector")])
    dot = g.nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    g.links.new(src.outputs["Bumped"], dot.inputs[0])
    g.links.new(src.outputs["Base"], dot.inputs[1])
    guard = g.nodes.new("ShaderNodeMath")
    guard.operation = "MAXIMUM"
    guard.inputs[1].default_value = 1e-5
    g.links.new(dot.outputs["Value"], guard.inputs[0])
    inverse = g.nodes.new("ShaderNodeMath")
    inverse.operation = "DIVIDE"
    inverse.inputs[0].default_value = 1.0
    g.links.new(guard.outputs[0], inverse.inputs[1])
    out = g.nodes.new("ShaderNodeVectorMath")
    out.operation = "SCALE"
    g.links.new(src.outputs["Bumped"], out.inputs[0])
    g.links.new(inverse.outputs[0], out.inputs[3])
    g.links.new(out.outputs[0], dst.inputs[0])
    layout(g)
    return g


def _osl_height_normal_group(layer_entries, mat_name, position_scale, position_center, screen_slopes=False):
    """One organised node group containing the compact OSL stage and normal composition."""
    safe = "".join(ch if ch.isalnum() else "_" for ch in mat_name)
    g, gin, gout = _new_group(
        f"JWE3_{safe}_LayerHeightNormal",
        [("UV", "NodeSocketVector"), ("BaseNormal", "NodeSocketVector"),
         ("Strength", "NodeSocketFloat")],
        [("Normal", "NodeSocketVector")])
    gin.location = (-900, 0)
    gout.location = (700, 0)
    osl = _osl_height_normal_node(g, layer_entries, mat_name, position_scale, position_center, screen_slopes)
    osl.location = (-650, 180)
    g.links.new(gin.outputs["UV"], osl.inputs["UV"])
    if screen_slopes:
        for key in ("BaseNormal", "Strength"):
            g.links.new(gin.outputs[key], osl.inputs[key])
        g.links.new(osl.outputs["SurfaceNormal"], gout.inputs["Normal"])
        return g

    # Blender 5.2 OptiX can differentiate scalar outputs from this compact OSL program in both
    # the viewport and F12. Differentiate each layer independently, then apply Cobra's already
    # computed blend factors to recovered slopes. Differentiating the final blended height instead
    # turns every blend-mask edge into a false cliff. Keeping these nodes inside one group gives
    # the user a compact top-level material without returning to the old expanded layer forest.
    if bpy.app.version >= (5, 0, 0):
        geometry = g.nodes.new("ShaderNodeNewGeometry")
        geometry.label = "Position for projected bump samples"
        geometry.location = (-910, -120)
        g.links.new(geometry.outputs["Position"], osl.inputs["WorldPosition"])
        native_frame = g.nodes.new("NodeFrame")
        native_frame.name = "JWE3 Native Per-Layer Relief"
        native_frame.label = "Blender 5.x native per-layer relief"
        native_frame.label_size = 24
        blend_frame = g.nodes.new("NodeFrame")
        blend_frame.name = "JWE3 Cobra Normal Blend Chain"
        blend_frame.label = "Cobra layer blend chain"
        blend_frame.label_size = 24

        recover = _recover_slope_group(f"JWE3_{safe}_RecoverSlope")
        normal = gin.outputs["BaseNormal"]
        for ordinal, (layer, _mask_path) in enumerate(layer_entries):
            layer_no = layer.get("layer_no", ordinal + 1)
            bump = g.nodes.new("ShaderNodeBump")
            bump.name = f"JWE3 Native Layer {layer_no:02d} Bump"
            bump.label = f"Layer {layer_no:02d}: native height derivative"
            bump.parent = native_frame
            bump.location = (0, -ordinal * 260)
            g.links.new(osl.outputs[f"LayerHeight{ordinal:02d}"], bump.inputs["Height"])
            g.links.new(gin.outputs["Strength"], bump.inputs["Distance"])
            g.links.new(gin.outputs["BaseNormal"], bump.inputs["Normal"])

            slope = g.nodes.new("ShaderNodeGroup")
            slope.node_tree = recover
            slope.label = f"Layer {layer_no:02d}: recover slope"
            slope.parent = native_frame
            slope.location = (200, -ordinal * 260)
            g.links.new(gin.outputs["BaseNormal"], slope.inputs["Base"])
            g.links.new(bump.outputs["Normal"], slope.inputs["Bumped"])

            mix = g.nodes.new("ShaderNodeMixRGB")
            mix.name = f"JWE3 Native Layer {layer_no:02d} Mix"
            mix.label = f"Layer {layer_no:02d}: Cobra blend"
            mix.blend_type = "MIX"
            mix.use_clamp = False
            mix.parent = blend_frame
            mix.location = (0, -ordinal * 260)
            g.links.new(osl.outputs[f"LayerBlend{ordinal:02d}"], mix.inputs[0])
            g.links.new(normal, mix.inputs[1])
            g.links.new(slope.outputs[0], mix.inputs[2])
            normal = mix.outputs[0]

        normalise = g.nodes.new("ShaderNodeVectorMath")
        normalise.operation = "NORMALIZE"
        normalise.name = "JWE3 Native Layer Normalise"
        normalise.label = "Normalise final layer normal"
        normalise.location = (450, -900)
        g.links.new(normal, normalise.inputs[0])
        g.links.new(normalise.outputs["Vector"], gout.inputs["Normal"])
        native_frame.location = (-420, 550)
        blend_frame.location = (40, 550)
        gout.location = (750, -900)
        return g

    uv_relief = g.nodes.new("ShaderNodeVectorMath")
    uv_relief.operation = "SCALE"
    uv_relief.label = "UV relief strength"
    g.links.new(osl.outputs["UVGradient"], uv_relief.inputs[0])
    g.links.new(gin.outputs["Strength"], uv_relief.inputs[3])
    uv_z = g.nodes.new("ShaderNodeVectorMath")
    uv_z.operation = "ADD"
    uv_z.inputs[1].default_value = (0.0, 0.0, 1.0)
    uv_tangent_normal = g.nodes.new("ShaderNodeVectorMath")
    uv_tangent_normal.operation = "NORMALIZE"
    uv_half = g.nodes.new("ShaderNodeVectorMath")
    uv_half.operation = "SCALE"
    uv_half.inputs[3].default_value = 0.5
    uv_bias = g.nodes.new("ShaderNodeVectorMath")
    uv_bias.operation = "ADD"
    uv_bias.inputs[1].default_value = (0.5, 0.5, 0.5)
    normal_map = g.nodes.new("ShaderNodeNormalMap")
    normal_map.space = "TANGENT"
    normal_map.uv_map = "UV0"
    normal_map.label = "UV0 tangent conversion"
    g.links.new(uv_relief.outputs["Vector"], uv_z.inputs[0])
    g.links.new(uv_z.outputs["Vector"], uv_tangent_normal.inputs[0])
    g.links.new(uv_tangent_normal.outputs["Vector"], uv_half.inputs[0])
    g.links.new(uv_half.outputs["Vector"], uv_bias.inputs[0])
    g.links.new(uv_bias.outputs["Vector"], normal_map.inputs["Color"])

    projected_relief = g.nodes.new("ShaderNodeVectorMath")
    projected_relief.operation = "SCALE"
    projected_relief.label = "Projected relief strength"
    g.links.new(osl.outputs["ProjectedDelta"], projected_relief.inputs[0])
    g.links.new(gin.outputs["Strength"], projected_relief.inputs[3])
    geom = g.nodes.new("ShaderNodeNewGeometry")
    detail_add = g.nodes.new("ShaderNodeVectorMath")
    detail_add.operation = "ADD"
    detail_normal = g.nodes.new("ShaderNodeVectorMath")
    detail_normal.operation = "NORMALIZE"
    delta = g.nodes.new("ShaderNodeVectorMath")
    delta.operation = "SUBTRACT"
    combined = g.nodes.new("ShaderNodeVectorMath")
    combined.operation = "ADD"
    normalise = g.nodes.new("ShaderNodeVectorMath")
    normalise.operation = "NORMALIZE"
    g.links.new(normal_map.outputs["Normal"], detail_add.inputs[0])
    g.links.new(projected_relief.outputs["Vector"], detail_add.inputs[1])
    g.links.new(detail_add.outputs["Vector"], detail_normal.inputs[0])
    g.links.new(detail_normal.outputs["Vector"], delta.inputs[0])
    g.links.new(geom.outputs["Normal"], delta.inputs[1])
    g.links.new(gin.outputs["BaseNormal"], combined.inputs[0])
    g.links.new(delta.outputs["Vector"], combined.inputs[1])
    g.links.new(combined.outputs["Vector"], normalise.inputs[0])
    g.links.new(normalise.outputs["Vector"], gout.inputs["Normal"])
    layout(g, dx=240, dy=190)
    return g


def layer_group(L, mask_path, name, projection_position_scale=DEFAULT_PROJECTION_POSITION_SCALE,
                projection_position_center=(0.0, 0.0, 0.0)):
    """One whole layer as a self-contained node group, so the material is a readable chain of 16.

    A group cannot take an image as an input socket -- images are node properties -- so each layer
    gets its OWN node tree rather than sharing one. That is the price of a tidy top level, and it
    is worth paying: the flat version was 293 nodes in one strip and unreadable.

        in:   UV, PrevHeight, PrevBump, PrevAlbedo, PrevRough, PrevWeight
        out:  Height, Bump, Albedo, Rough, Weight, Blend
    """
    p = L["params"]
    tile = p.get("pUVTile", [1.0, 1.0])
    # Block +0 w1 (`%896`). Read straight out of eleven Lokiceratops layer blocks in RenderDoc
    # captures -- worst relative error 5e-8 against the plain reciprocal, over tiles from 7 to
    # 22.9. It is not capped: an earlier `min(0.4, ...)` was fitted to Spinosaurus layer 7, whose
    # pUVTile is exactly 2.5, so 1/2.5 = 0.4 was the reciprocal all along, not a ceiling.
    # The shader itself computes max(tile) at %922 for the LOD, so this is the CPU uploading the
    # reciprocal of the same quantity: displacement stays proportional to feature size.
    # `_osl_height_params` divides by it.
    g, gin, gout = _new_group(
        name,
        [("UV", "NodeSocketVector"),
         *[("Projection" + name, "NodeSocketVector") for name in PLANES + ("Weights",)],
         ("PrevHeight", "NodeSocketFloat"),
         ("PrevBump", "NodeSocketFloat"), ("PrevAlbedo", "NodeSocketColor"),
         ("PrevRough", "NodeSocketFloat"), ("PrevWeight", "NodeSocketFloat")],
        [("Height", "NodeSocketFloat"), ("Bump", "NodeSocketFloat"),
         ("Albedo", "NodeSocketColor"), ("Rough", "NodeSocketFloat"),
         ("Weight", "NodeSocketFloat"), ("Blend", "NodeSocketFloat")])
    gin.location, gout.location = (-1200, 0), (900, 0)
    m = _mk(g)
    projected = bool(p.get("pUVEnableProjection", [0])[0])
    sources = [gin.outputs["Projection" + name] for name in PLANES] if projected else [gin.outputs["UV"]]
    # Make this layer wait for the one before it. Cycles 4.5 runs every node that is ready, so without
    # this the samples of all 16 layers sit in its 255-slot stack at once. A material that does not fit
    # renders BLACK, with only a console line to say so. `wait` is always 0, and Cycles cannot tell.
    wait = m("MINIMUM", m("ABSOLUTE", gin.outputs["PrevHeight"]), 0.0)
    after = lambda socket: m("ADD", socket, wait, kind="ShaderNodeVectorMath")
    sources = [after(source) for source in sources]
    uvs = [_swatch_uv(g, source, p, not projected, -1000, 500 - 60 * i) for i, source in enumerate(sources)]
    weights = gin.outputs["ProjectionWeights"]

    mtex = g.nodes.new("ShaderNodeTexImage")
    mtex.image = _img(mask_path)
    mtex.location = (-1000, 900)
    g.links.new(after(gin.outputs["UV"]), mtex.inputs["Vector"])
    mask = mtex.outputs["Color"]

    # ---- height, two accumulators through one blend factor
    hp = _slice_path(L, "pHeightTexture")
    if hp:
        hcolour = _swatch_sample(g, _mip_img(hp, HEIGHT_MIP), uvs, weights, -450, 500)
        # %977-%978: sample * (%896 * %97) * pHeightScale
        #
        # `norm`, 1 / max(tile) in h_scale, FEEDS BOTH ACCUMULATORS, AND THAT IS CORRECT. Do not "fix" it.
        #
        # 2026-08-07 I split them -- bump keeping norm, LayerHeight taking the raw pHeightScale --
        # on the theory that feature-size normalisation is a displacement concern with no meaning
        # for the palette. A region fit against the game's albedo seemed to support it (saturation
        # 0.047 -> 0.138 against the game's 0.143).
        #
        # IT WAS WRONG, and the fit was measuring its own artefact. Removing norm multiplies the
        # palette parameter by the UV tile (7..30x), taking the gradient to ~1700 cycles across the
        # body. Adjacent texels then land on unrelated palette colours and the mesh renders as
        # dense purple/blue SPECKLE -- which also inflates any per-region saturation statistic, so
        # the number improved while the render got obviously worse. Caught by eye in Blender, not
        # by the measurement. See [[verify-measurement-apparatus]].
        #
        # The reciprocal keeps the palette parameter in a sane range; that is what it is for.
        # The PNG holds a signed byte biased by 128, so 0..1 stands for -1..1 (`signed_height`).
        h_scale, h_offset = _osl_height_params(p, tile, L.get("material_height_scale", 1.0))
        h_bump = m("MULTIPLY_ADD", hcolour, h_scale * 255.0 / 127.0, -h_scale * 128.0 / 127.0)
        # %979-%980: %97 * 0.01 * blockHeightOffset, and the block stores pHeightOffset RAW,
        # so this term really is a hundredth of the FGM value.
        #
        # SETTLED 2026-07-25 by `hunt_height_offset.py` on Spinosaurus, which has eleven layers
        # with a nonzero offset against Lokiceratops' one. Five were found and all five read the
        # raw value to within 2.4e-4 relative (0.14001 vs 0.14, 0.23999 vs 0.24, ...). Zero votes
        # for x100. Do not "fix" the 0.01 away: an earlier attempt, based on a vacuous check that
        # had only ever run on layers whose offset is 0, turned the whole animal brown.
        h_full = m("ADD", h_bump, h_offset)
    else:
        h_bump = h_full = 0.0

    bn = g.nodes.new("ShaderNodeGroup")
    bn.node_tree = _shared(blend_group)
    bn.location = (200, 500)
    for key, val in (("LayerHeight", h_full), ("LayerBump", h_bump),
                     ("PrevHeight", gin.outputs["PrevHeight"]),
                     ("PrevBump", gin.outputs["PrevBump"]), ("Mask", mask)):
        if hasattr(val, "is_output"):
            g.links.new(val, bn.inputs[key])
        else:
            bn.inputs[key].default_value = val
    bn.inputs["ScaleA"].default_value = p.get("pHeightBlendScaleA", [0.0])[0]
    bn.inputs["ScaleB"].default_value = p.get("pHeightBlendScaleB", [0.0])[0]
    blend = bn.outputs["Blend"]
    g.links.new(bn.outputs["Height"], gout.inputs["Height"])
    g.links.new(bn.outputs["Bump"], gout.inputs["Bump"])
    g.links.new(blend, gout.inputs["Blend"])

    # ---- albedo: diffuse -> remap LUT -> saturation/contrast, weighted by smoothstep(blend)
    dp = _slice_path(L, "pDiffuseTexture")
    sn = g.nodes.new("ShaderNodeGroup")
    sn.node_tree = _shared(satcon_group)
    sn.name = "JWE3 Layer Colour"
    sn.location = (200, 150)
    if dp:
        _swatch_sample(g, _img(dp, noncolor=False), uvs, weights, -450, 150, "JWE3 Layer Diffuse")
    else:
        sn.inputs["Color"].default_value = (0.5, 0.5, 0.5, 1.0)   # %2102-%2104 fallback
    amix = g.nodes.new("ShaderNodeMix")
    amix.data_type = "RGBA"
    amix.location = (550, 150)
    g.links.new(_smoothstep(m, blend), amix.inputs["Factor"])
    g.links.new(gin.outputs["PrevAlbedo"], amix.inputs[6])
    g.links.new(sn.outputs["Color"], amix.inputs[7])
    g.links.new(amix.outputs[2], gout.inputs["Albedo"])

    # ---- roughness from pPackedTexture.r, weighted by the raw blend (%1903, %2155)
    pp = _slice_path(L, "pPackedTexture", "_RGB")
    rmix = g.nodes.new("ShaderNodeMix")
    rmix.data_type = "FLOAT"
    rmix.location = (550, -200)
    g.links.new(blend, rmix.inputs["Factor"])
    g.links.new(gin.outputs["PrevRough"], rmix.inputs[2])
    if pp:
        pcolour = _swatch_sample(g, _img(pp), uvs, weights, -450, -200)
        sep = g.nodes.new("ShaderNodeSeparateColor")
        sep.location = (200, -200)
        g.links.new(pcolour, sep.inputs["Color"])
        g.links.new(sep.outputs[0], rmix.inputs[3])
    else:
        rmix.inputs[3].default_value = ROUGHNESS_DEFAULT
    g.links.new(rmix.outputs[0], gout.inputs["Rough"])

    # ---- colour weight, accumulator %832, on the smoothstep(blend) curve like albedo.
    # This is what section 6 lerps with: out = lerp(albedo, gradedColour, colourWeight).
    #
    # It is a PRODUCT OF TWO VALUES, both packed into layer-block word 18 (`%2120 * %2148`, the
    # abs of the low f16 times the high one):
    #
    #   * the SWATCH's own pGlobalColouringWeight, from the shared SwatchLibrary. A hard veto --
    #     `Swatch_Bone`, `Swatch_Nail` and `Swatch_Mouth_Flesh` are 0, so beaks, horns, claws and
    #     tongues are NEVER repainted by the palette, on any dinosaur.
    #   * the TRANSFORM FGM's pGlobalColouringWeight, which the variant sets per layer.
    #
    # Using only the second one repaints every beak and tongue in the game. Verified against nine
    # layer blocks pulled from RenderDoc captures across two species -- see
    # `hunt_colour_weight.py` and `layer_chain.swatch_colour_weights`.
    wmix = g.nodes.new("ShaderNodeMix")
    wmix.name = "JWE3 Layer Weight"
    wmix.data_type = "FLOAT"
    g.links.new(_smoothstep(m, blend), wmix.inputs["Factor"])
    g.links.new(gin.outputs["PrevWeight"], wmix.inputs[2])
    g.links.new(wmix.outputs[0], gout.inputs["Weight"])
    _set_layer_colours(g, L)
    g["jwe3_layer"] = json.dumps(L)          # its own settings, for `use_skin_layers`
    return layout(g)


def _set_layer_colours(g, L):
    """Set a layer's remap row, saturation, contrast and palette weight, with any skin applied."""
    p = L["params"]
    satcon, weight = g.nodes["JWE3 Layer Colour"], g.nodes["JWE3 Layer Weight"]
    diffuse = g.nodes.get("JWE3 Layer Diffuse")
    if diffuse:
        g.links.new(_remap(g, diffuse.outputs["Color"], L), satcon.inputs["Color"])
    satcon.inputs["Saturation"].default_value = p.get("pDiffuseSaturation", [1.0])[0]
    satcon.inputs["Contrast"].default_value = p.get("pDiffuseContrast", [1.0])[0]
    weight.inputs[3].default_value = (abs(L.get("swatch_colour_weight", 1.0))
                                      * p.get("pGlobalColouringWeight", [1.0])[0])


def live_layers(mat):
    """[(node group, layer)] for each live BOX layer, with the layer FGM's own settings."""
    trees = [n.node_tree for n in mat.node_tree.nodes if n.type == "GROUP" and n.node_tree]
    return [(tree, json.loads(tree["jwe3_layer"])) for tree in trees if "jwe3_layer" in tree]


def use_skin_layers(mat, skin):
    """Give the live layers a skin's colour settings, and their own where the skin has none.

    `skin` is `skin_layers.read_skin`'s dict. The groups change in place, and fur and fins share
    them, so those follow. An OSL stack has its settings compiled in and stays as it was built.
    """
    for tree, layer in live_layers(mat):
        _set_layer_colours(tree, skin_layers.apply_skin([layer], skin)[0])


def _remap(g, colour, L):
    """The per-layer remap LUT -- where nearly all of a dinosaur's colour actually comes from.

    The swatch diffuse slices are almost greyscale. %2003-%2017 turn one into colour by using its
    luminance as a lookup into `pRemapTexture`, a 32x16 array slice:

        u = dot(rgb, (0.2126,0.7152,0.0722)) * 0.96875 + 0.015625     # (luma*31 + 0.5)/32
        v = pRemapLutIndex * 0.0625 + 0.03125                         # (row + 0.5)/16

    so the LUT is 32 luminance steps across and 16 selectable rows down. This luma is the plain
    linear dot, NOT the sqrt-of-squares one used for saturation a few instructions later.

    `pRemapLutIndex == -1` means "this layer takes no remap" and the diffuse passes through
    unchanged -- it is data, not a missing value (Lokiceratops variant 5 uses -1 on eight layers).

    **V IS FLIPPED.** The extracted PNG keeps DirectX row order (row 0 at the top) but Blender's
    image V runs from the bottom, so the row must be `1 - (idx + 0.5)/16`. Getting this wrong is
    not subtle once you know what to look for and invisible until then: rows 6-15 of most LUTs are
    pure red filler, so every layer came out scarlet in blotches shaped like its mask. The red
    filler is a useful canary -- if a remap render goes red, the V flip is wrong.
    """
    idx = int(L["params"].get("pRemapLutIndex", [-1])[0])
    rp = _slice_path(L, "pRemapTexture")
    if idx < 0 or rp is None:
        return colour
    row = 1.0 - (idx * 0.0625 + 0.03125)      # V flip, see above
    if "JWE3 Remap" in g.nodes:               # an earlier skin already used the LUT
        g.nodes["JWE3 Remap Row"].inputs["Y"].default_value = row
        return g.nodes["JWE3 Remap"].outputs["Color"]
    m = _mk(g)
    lum = m("DOT_PRODUCT", colour, LUMA, kind="ShaderNodeVectorMath").node.outputs["Value"]
    u = m("MULTIPLY_ADD", lum, 0.96875, 0.015625)
    uvn = g.nodes.new("ShaderNodeCombineXYZ")
    uvn.name = "JWE3 Remap Row"
    uvn.location = (-150, 150)
    g.links.new(u, uvn.inputs["X"])
    uvn.inputs["Y"].default_value = row
    rtex = g.nodes.new("ShaderNodeTexImage")
    rtex.name = "JWE3 Remap"
    rtex.image = _img(rp, noncolor=False)
    rtex.extension = "EXTEND"       # a 32x16 LUT must clamp, never wrap
    rtex.location = (0, 150)
    g.links.new(uvn.outputs[0], rtex.inputs["Vector"])
    return rtex.outputs["Color"]


def _base_texture(tex_dir, prefix, slot, channel, fgm_path=None):
    """The PNG for one base-material slot: the .fgm's own dependency name first, prefix second.

    The FGM is the authority and cobra-tools reads it the same way -- `<textureinfo>` gives the slot
    and `<dependency_name>` the file, so nothing has to be reconstructed from the species name.
    `pyroraptor.fgm` really does name `pyroraptor.pbasediffusetexture.tex` and
    `pyroraptor.playered_blendweights.tex`; this used to ignore all of it and build
    `f"{prefix}.pbasediffusetexture.png"` from a prefix sniffed off whichever blend-weights file
    happened to be in the folder.

    That assumption -- one prefix per folder -- is not guaranteed. Pyroraptor's FEATHERS material
    already breaks it, naming `pyroraptor_feathers.*` and shared-library `feathers.*` side by side.
    It happens to hold for the body on all six extracted species, so this is a latent trap rather
    than a live bug, and the prefix path stays as a fallback for folders with no base .fgm.

    Returns None when the slot is absent, is an inline RGBA placeholder, or has no file on disk.
    """
    if fgm_path and os.path.isfile(fgm_path):
        try:
            dep = part_manifest.fgm_slots(fgm_path).get(slot)
        except Exception:
            dep = None
        if dep:
            hit = part_manifest.texture_files(dep, tex_dir).get(channel)
            if hit:
                return hit
    p = os.path.join(tex_dir, "%s.%s%s.png"
                     % (prefix, slot.lower(), "_" + channel if channel else ""))
    return p if os.path.isfile(p) else None


def _layered_float(path, name):
    """Read a scalar from the verified DinosaurLayered material family."""
    if not path:
        return None
    try:
        root = ET.parse(path).getroot()
        if root.get("shader_name") != "DinosaurLayered_Layered_Opaque":
            return None
        value = float(root.findtext(f".//attribinfo[@name='{name}']/value"))
        return value if math.isfinite(value) else None
    except (OSError, ET.ParseError, TypeError, ValueError):
        return None


def base_group(tex_dir, prefix, levels=(0.0, 0.5, 1.0), name="JWE3_Base", fgm_path=None,
               diffuse_override=None):
    """The species' own base maps -- the part the 16 layers sit ON TOP OF.

    Leaving these out was the single biggest error in the first node build: the layer stack alone is
    near-greyscale detail, so a material without the base diffuse has no species colouring at all
    and the palette grade then blows out to white. Baryonyx is the clearest case -- most of its
    visible scale detail is in `pBaseNormalTexture`, not in any layer.

        %2522-%2549  base diffuse through a Photoshop-style Levels (in-black, mid, in-white from
                     `pBaseDiffuseLevelsInput`), then saturate(x - 1/255)
        %2549-%2588  overlay(that, layerAlbedo)   <- base is the BASE DIFFUSE, blend is the layers

    The exponent is `1 / max(mid < 0.5 ? 2*mid : 0.5/(1 - mid), 1/511)` (%2516-%2521), a constant, so
    it collapses to one Power node.

    `pBaseNormalTexture` extracts as three files: `_RG` holds x and y, and z has to be rebuilt as
    `sqrt(1 - x^2 - y^2)`. Feeding the two-channel image straight into a Normal Map node treats the
    blue channel as z and flattens everything.
    """
    g, gin, gout = _new_group(
        name,
        [("UV", "NodeSocketVector")],
        [("Diffuse", "NodeSocketColor"), ("RawDiffuse", "NodeSocketColor"),
         ("Normal", "NodeSocketVector"), ("BaseRoughness", "NodeSocketFloat"),
         ("AO", "NodeSocketFloat")])
    m = _mk(g)
    uv = gin.outputs["UV"]

    lo, mid, hi = levels
    gamma = max(2.0 * mid if mid < 0.5 else 0.5 / max(1.0 - mid, 1e-6), 1.0 / 511.0)
    inv_span = 1.0 / max(hi - lo, 1e-6)

    # A VARIANTSET overrides the species base diffuse and nothing else. `DinosaurLayered_VariantSet`
    # FGMs carry exactly two textures (pBaseDiffuseTexture, pFeathersBaseDiffuseTexture) and four
    # flags -- they are the COSMETIC SKIN, not a colour grade. The layer stack, masks, height and
    # roughness are all unchanged, so swapping this one path is the whole feature.
    dp = diffuse_override or _base_texture(tex_dir, prefix, "pBaseDiffuseTexture", "", fgm_path)
    if dp:
        dtex = g.nodes.new("ShaderNodeTexImage")
        dtex.image = _img(dp, noncolor=False)
        g.links.new(uv, dtex.inputs["Vector"])
        sep = g.nodes.new("ShaderNodeSeparateColor")
        g.links.new(dtex.outputs["Color"], sep.inputs["Color"])
        comb = g.nodes.new("ShaderNodeCombineColor")
        for i in range(3):
            n = m("MULTIPLY", m("SUBTRACT", sep.outputs[i], lo), inv_span, clamp=True)
            v = m("POWER", n, 1.0 / gamma)
            g.links.new(m("SUBTRACT", v, 1.0 / 255.0, clamp=True), comb.inputs[i])
        g.links.new(comb.outputs["Color"], gout.inputs["Diffuse"])
        # RAW, pre-levels: the palette's key-colour mask is measured against this (%2705-%2707),
        # NOT against the composited albedo. Using the composite inverts the warm/cool split.
        g.links.new(dtex.outputs["Color"], gout.inputs["RawDiffuse"])
    else:
        gout.inputs["Diffuse"].default_value = (0.5, 0.5, 0.5, 1.0)
        gout.inputs["RawDiffuse"].default_value = (0.5, 0.5, 0.5, 1.0)
        print(f"  no base diffuse for {prefix} (pBaseDiffuseTexture)")

    np_ = _base_texture(tex_dir, prefix, "pBaseNormalTexture", "RG", fgm_path)
    if np_:
        ntex = g.nodes.new("ShaderNodeTexImage")
        ntex.image = _img(np_)
        g.links.new(uv, ntex.inputs["Vector"])
        nsep = g.nodes.new("ShaderNodeSeparateColor")
        g.links.new(ntex.outputs["Color"], nsep.inputs["Color"])
        contrast = _layered_float(fgm_path or find_base_fgm(tex_dir, prefix), "pNormalContrast")
        # PS 0300 %2385-2403. Cobra's PNG already stores 1-G, so negate
        # the decoded DirectX Y after accounting for the asymmetric bias.
        scale, bias = (2.007874011993408, -0.9999846816062927) if contrast is not None else (2.0, -1.0)
        x = m("MULTIPLY_ADD", nsep.outputs[0], scale, bias)
        y = m("MULTIPLY_ADD", nsep.outputs[1], scale, -scale - bias)
        zsq = m("SUBTRACT", m("SUBTRACT", 1.0, m("MULTIPLY", x, x)), m("MULTIPLY", y, y),
                clamp=True)
        z = m("SQRT", zsq)
        if contrast is not None:
            # Frame 13174 has zero instance modifier at dinosaur record +8.
            g["jwe3_normal_contrast"] = contrast
            xyz = g.nodes.new("ShaderNodeCombineXYZ")
            for socket, component in zip(xyz.inputs, (x, y, m("MULTIPLY", z, 1.0 - contrast))):
                g.links.new(component, socket)
            unit = m("NORMALIZE", xyz.outputs[0], kind="ShaderNodeVectorMath")
            encoded = m("MULTIPLY_ADD", unit, (0.5,) * 3, (0.5,) * 3, kind="ShaderNodeVectorMath")
        else:
            ncomb = g.nodes.new("ShaderNodeCombineColor")
            g.links.new(nsep.outputs[0], ncomb.inputs[0])
            g.links.new(nsep.outputs[1], ncomb.inputs[1])
            g.links.new(m("MULTIPLY_ADD", z, 0.5, 0.5), ncomb.inputs[2])
            encoded = ncomb.outputs["Color"]
        nm = g.nodes.new("ShaderNodeNormalMap")
        nm.uv_map = "UV0"
        g.links.new(encoded, nm.inputs["Color"])
        g.links.new(nm.outputs["Normal"], gout.inputs["Normal"])
        g["jwe3_has_normal"] = True
    else:
        # Leave the group output UNCONNECTED and say so. An unlinked NodeSocketVector reads as
        # (0,0,0) -- a zero-length normal -- and feeding that to Bump/Principled renders the
        # whole animal a flat purple. The caller must skip the link, not paper over it here.
        g["jwe3_has_normal"] = False
        print(f"  no base normal for {prefix} (pBaseNormalTexture)")

    # %2380-%2384 samples pBaseNormalTexture.a as base roughness. The extractor writes that
    # channel to `_A.png`; %2591 subtracts 1/255 and saturates it before the roughness overlay.
    nrp = _base_texture(tex_dir, prefix, "pBaseNormalTexture", "A", fgm_path)
    if nrp:
        nrtex = g.nodes.new("ShaderNodeTexImage")
        nrtex.image = _img(nrp)
        g.links.new(uv, nrtex.inputs["Vector"])
        g.links.new(m("SUBTRACT", nrtex.outputs["Color"], 1.0 / 255.0, clamp=True),
                    gout.inputs["BaseRoughness"])
        g["jwe3_has_base_roughness"] = True
    else:
        gout.inputs["BaseRoughness"].default_value = 0.5
        g["jwe3_has_base_roughness"] = False

    ap = _base_texture(tex_dir, prefix, "pBaseAOTexture", "R", fgm_path)
    if ap:
        atex = g.nodes.new("ShaderNodeTexImage")
        atex.image = _img(ap)
        g.links.new(uv, atex.inputs["Vector"])
        g.links.new(atex.outputs["Color"], gout.inputs["AO"])
    else:
        gout.inputs["AO"].default_value = 1.0
    return layout(g)


# The tail's layout, as three rules rather than fixed coordinates. Taken from an arrangement the
# user made by hand, which reads far better than the depth-sort `layout()` produces:
#
#   * the ALBEDO flow runs left to right on one raised line;
#   * the base-diffuse group sits beside its CONSUMERS at the end of the layer chain, not back at
#     the start with the UV node -- depth-sorting put it at x=340 while the Mix that reads it was at
#     x=3060, so the one link that matters crossed the whole graph;
#   * auxiliary inputs (fur mask, pattern index map) and the normal path (Bump) sit BELOW the line,
#     so the colour chain reads uninterrupted.
#
# `blender_parts.layout_chain` continues the same line for the spliced grade/pattern groups.
TAIL_LINE_Y = 120.0          # the albedo flow
TAIL_BASE_DY = 178.0         # base diffuse, above the line
TAIL_LOW_Y = -203.0          # Bump and the aux textures
TAIL_DX = 300.0


def _layout_tail(nt, prev, base):
    """Place the base group, the albedo mixes and the Bump on the tail rules above."""
    if prev is None:
        return
    x = prev.location.x
    base.location = (x - 38.0, TAIL_BASE_DY)
    # The albedo mixes are NOT placed here: `blender_parts.layout_chain` walks the actual links and
    # lays the whole tail out in link order, which is the only way to get the AO multiply on the
    # correct side of the grade. This function owns the base group and the normal path only.
    x += TAIL_DX + 208.0
    bump = next((n for n in nt.nodes if n.type == "BUMP"), None)
    if bump is not None:
        bump.location = (x, TAIL_LOW_Y)
    # bsdf/out are placed by layout_chain, at the end of the link-ordered row.


def build(layers, mask_dir, mask_prefix, mat_name="JWE3_Layered", bump_distance=1.0,
          levels=(0.0, 0.5, 1.0), use_ao=True, fgm_path=None, base_diffuse_override=None,
          projection_position_scale=DEFAULT_PROJECTION_POSITION_SCALE,
          projection_position_center=(0.0, 0.0, 0.0), layer_backend="BOX",
          gradient_scale=None, projection_object=None, captured_warp=None, screen_slopes=False):
    """Build the material as a left-to-right chain of per-layer groups.

    Every layer that has a mask channel is included, even if it has no texture in a given slot --
    the shader still blends those, and dropping one silently changes the stack order.
    Pass the original projection_object for rigged OSL meshes to anchor swatches in rest space.
    Set screen_slopes only with Cycles CPU OSL, where Dx and Dy are available.
    """
    _SHARED.clear()
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    backend = str(layer_backend or "BOX").upper()
    if backend not in {"BOX", "OSL"}:
        raise ValueError(f"unknown layer backend {layer_backend!r}; expected BOX or OSL")

    uv = nt.nodes.new("ShaderNodeUVMap")
    uv.uv_map = "JWE3_CapturedUV" if captured_warp is not None else "UV0"
    uv.location = (-400, 0)
    # The OSL stack computes projected coordinates internally. Building the Blender Object-space
    # projection chain as well leaves three dead nodes in the top-level material.
    has_projection = backend == "BOX" and any(
        bool(L.get("params", {}).get("pUVEnableProjection", [0])[0])
        for L in layers if L.get("used") and L.get("blend_texture") is not None)
    projection = None
    if has_projection:
        texcoord = nt.nodes.new("ShaderNodeTexCoord")
        texcoord.location = (-400, -180)
        projection = nt.nodes.new("ShaderNodeGroup")
        projection.node_tree = _shared(projection_group)
        projection.location = (-20, -360)
        nt.links.new(_projection_position(
            nt, texcoord.outputs["Object"], projection_position_scale,
            projection_position_center, -380, -360), projection.inputs["Position"])
        nt.links.new(texcoord.outputs["Normal"], projection.inputs["Normal"])

    # The blend-weight masks: stem from the .fgm's own `pLayered_BlendWeights` dependency when it
    # names one, else the sniffed folder prefix. The `_[NN]_C` tail is an ARRAY INDEX plus a channel
    # split, added by cobra-tools' extraction -- it is not part of the name the .fgm carries, so
    # this is the one place the suffix still has to be constructed.
    mask_stem = f"{mask_prefix}.playered_blendweights"
    if fgm_path and os.path.isfile(fgm_path):
        try:
            dep = part_manifest.fgm_slots(fgm_path).get("pLayered_BlendWeights")
        except Exception:
            dep = None
        if dep:
            mask_stem = os.path.splitext(os.path.basename(dep))[0]

    material_scale = _layered_float(fgm_path or find_base_fgm(mask_dir, mask_prefix), "pLayered_HeightScale")
    layer_entries = []
    for L in layers:
        if not L["used"] or L["blend_texture"] is None:
            continue
        mp = os.path.join(mask_dir, f"{mask_stem}_"
                                    f"[{L['blend_texture']:02d}]_{L['blend_channel']}.png")
        if not os.path.isfile(mp):
            print(f"  L{L['layer_no']:02d} skipped: no mask {os.path.basename(mp)}")
            continue
        if material_scale is not None:
            L = dict(L, material_height_scale=material_scale)
        layer_entries.append((L, mp))

    prev = None
    x = 0
    if backend == "OSL" and layer_entries:
        prev = _osl_layer_stack_node(nt, layer_entries, mat_name,
                                     projection_position_scale, projection_position_center)
        prev.location = (0, 0)
        nt.links.new(uv.outputs["UV"], prev.inputs["UV"])
        x = 360
    else:
        for L, mp in layer_entries:
            gn = nt.nodes.new("ShaderNodeGroup")
            gn.node_tree = layer_group(L, mp, f"{mat_name}_L{L['layer_no']:02d}",
                                       projection_position_scale, projection_position_center)
            gn.location = (x, 0)
            gn.width = 220
            gn.label = f"L{L['layer_no']:02d} {L['swatch']}"
            nt.links.new(uv.outputs["UV"], gn.inputs["UV"])
            projected = bool(L.get("params", {}).get("pUVEnableProjection", [0])[0])
            if projected:
                for output in projection.outputs:
                    nt.links.new(output, gn.inputs["Projection" + output.name])
            if prev is None:
                # the shader's initial accumulator values, %2192-%2199
                gn.inputs["PrevAlbedo"].default_value = (0.5, 0.5, 0.5, 1.0)
                gn.inputs["PrevRough"].default_value = ROUGHNESS_DEFAULT
                gn.inputs["PrevWeight"].default_value = 0.0      # %2192 starts at zero
            else:
                for key in ("Height", "Bump", "Albedo", "Rough", "Weight"):
                    nt.links.new(prev.outputs[key], gn.inputs["Prev" + key])
            prev = gn
            x += 300
    used = len(layer_entries)

    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(bsdf.outputs[0], out.inputs["Surface"])

    base = nt.nodes.new("ShaderNodeGroup")
    base.node_tree = base_group(mask_dir, mask_prefix, levels, f"{mat_name}_Base", fgm_path,
                                diffuse_override=base_diffuse_override)
    base.width = 220
    base.label = "base diffuse / normal / AO"
    nt.links.new(uv.outputs["UV"], base.inputs["UV"])

    if prev is not None:
        # albedo: the layers OVERLAY the base diffuse (%2549-%2588), base first, layers second
        ov = nt.nodes.new("ShaderNodeMix")
        ov.data_type = "RGBA"
        ov.blend_type = "OVERLAY"
        ov.label = "JWE3 Base + Layer Albedo"
        ov.inputs["Factor"].default_value = 1.0
        nt.links.new(base.outputs["Diffuse"], ov.inputs[6])
        nt.links.new(prev.outputs["Albedo"], ov.inputs[7])
        albedo = ov.outputs[2]

        if use_ao:
            # Principled has no AO input, so it multiplies the albedo. Not what the deferred
            # renderer does (AO goes to the GBuffer) but it is the closest single-BSDF equivalent.
            ao = nt.nodes.new("ShaderNodeMix")
            ao.data_type = "RGBA"
            ao.blend_type = "MULTIPLY"
            ao.label = "JWE3 AO"
            ao.inputs["Factor"].default_value = 1.0
            nt.links.new(albedo, ao.inputs[6])
            nt.links.new(base.outputs["AO"], ao.inputs[7])
            albedo = ao.outputs[2]

        nt.links.new(albedo, bsdf.inputs["Base Color"])
        # %2591-%2605: Overlay(base-normal alpha, accumulated packed red roughness).
        # base < .5 -> 2*layer*base; otherwise -> 1-2*(1-layer)*(1-base).
        roughness = nt.nodes.new("ShaderNodeGroup")
        roughness.node_tree = _shared(roughness_overlay_group)
        roughness.name = "JWE3 Roughness Overlay"
        roughness.label = "JWE3 Roughness Overlay"
        roughness.width = 220
        nt.links.new(base.outputs["BaseRoughness"], roughness.inputs["BaseRoughness"])
        nt.links.new(prev.outputs["Rough"], roughness.inputs["LayerRoughness"])
        rough_value = roughness.outputs["Roughness"]
        if screen_slopes and backend == "OSL":
            # PS 0300 %4404-4407 truncates the dry material roughness to seven bits.
            math_node = _mk(nt)
            rough_value = math_node("DIVIDE", math_node("FLOOR", math_node("MULTIPLY", rough_value, 127.0)), 127.0)
        nt.links.new(rough_value, bsdf.inputs["Roughness"])
        if backend == "OSL" and "DetailNormal" in prev.outputs:
            # Keep the second, compact OSL height program and all normal-composition plumbing in
            # one labelled group. The top-level material stays readable: one colour-stack node,
            # one height-normal node, base material, roughness overlay, and Principled.
            height_normal = nt.nodes.new("ShaderNodeGroup")
            height_normal.node_tree = _osl_height_normal_group(
                layer_entries, mat_name, projection_position_scale, projection_position_center, screen_slopes)
            if projection_object is not None:
                _bind_projection(projection_object, prev, height_normal.node_tree, captured_warp)
            height_normal.name = "JWE3 Layer Height Normal"
            height_normal.label = "JWE3 Layer Height Normal"
            height_normal.width = 260
            height_normal.location = (prev.location.x, prev.location.y - 360)
            nt.links.new(uv.outputs["UV"], height_normal.inputs["UV"])
            # 0300 %2200-%2202 scales slopes by half the instance diameter.
            # Frame 13174 has diameter 10.231293 and position scale 0.19547872.
            # Use the reciprocal as an estimate unless a measured value is supplied.
            relief = 1.0
            if bpy.app.version >= (5, 0, 0):
                relief = gradient_scale
                if relief is None:
                    relief = 1.0 / projection_position_scale if projection_position_scale > 0 else 1.0
            height_normal.inputs["Strength"].default_value = bump_distance * relief
            if base.node_tree.get("jwe3_has_normal"):
                nt.links.new(base.outputs["Normal"], height_normal.inputs["BaseNormal"])
            else:
                geom = nt.nodes.new("ShaderNodeNewGeometry")
                nt.links.new(geom.outputs["Normal"], height_normal.inputs["BaseNormal"])
            nt.links.new(height_normal.outputs["Normal"], bsdf.inputs["Normal"])
        else:
            # the layer bump PERTURBS the base normal -- it does not replace it. Baryonyx carries
            # most of its scale detail in pBaseNormalTexture, so dropping this loses the animal.
            bn = nt.nodes.new("ShaderNodeBump")
            # %2200-%2202 again: slopes are scaled by half the model's longest side.
            bn.inputs["Distance"].default_value = bump_distance / (projection_position_scale or 1.0)
            nt.links.new(prev.outputs["Bump"], bn.inputs["Height"])
            # ONLY if the base group actually produced a normal. Its "Normal" output is left
            # unconnected when pBaseNormalTexture is missing, and an unlinked vector socket reads
            # as (0,0,0): a zero-length normal, which renders as flat purple over the entire mesh.
            if base.node_tree.get("jwe3_has_normal"):
                nt.links.new(base.outputs["Normal"], bn.inputs["Normal"])
            nt.links.new(bn.outputs["Normal"], bsdf.inputs["Normal"])
        mat["jwe3_albedo_node"] = ov.name          # the palette replaces what feeds Base Color
    mat["jwe3_last_layer"] = prev.name if prev else ""    # the palette hooks onto its Height
    mat["jwe3_base_node"] = base.name
    mat["jwe3_projection_position_scale"] = projection_position_scale
    mat["jwe3_projection_position_center"] = tuple(projection_position_center)
    mat["jwe3_layer_backend"] = backend
    mat["jwe3_mask_prefix"] = mask_prefix
    # Materials are reused by name. A new stack has no baked maps and no earlier base diffuse.
    for key in ("jwe3_live_normal", "jwe3_live_layer", "jwe3_light", "jwe3_base_diffuse"):
        if key in mat:
            del mat[key]
    if base_diffuse_override:
        mat["jwe3_base_diffuse"] = str(base_diffuse_override)
    layout(nt, dx=320, dy=260)
    _layout_tail(nt, prev, base)
    print(f"{mat.name}: {used} layers wired")
    return mat


BAKED_NORMAL = "JWE3 Baked Normal"


def use_baked_normal(mat, path):
    """Take the material's normals from a baked OpenGL UV0 map instead of the live layer relief.

    The live relief follows the shader but is sampled per screen pixel without the game's mips, so
    the map is closer: on juvenile Spinosaurus frame 16351 its median error was 1.9 degrees at 4K
    and the live relief's 3.3. The layer nodes stay in place for colour and for going back.
    """
    clear_baked_normal(mat)
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    live = bsdf.inputs["Normal"].links
    if live:
        mat["jwe3_live_normal"] = live[0].from_node.name + "|" + live[0].from_socket.identifier
    x, y = bsdf.location.x - 900, bsdf.location.y - 700
    uv, tex, normal = [nt.nodes.new("ShaderNode" + kind) for kind in ("UVMap", "TexImage", "NormalMap")]
    for i, (node, part) in enumerate(((uv, "UV"), (tex, "Image"), (normal, "Map"))):
        node.name = node.label = f"{BAKED_NORMAL} {part}"
        node.location = (x + 260 * i, y)
    uv.uv_map = normal.uv_map = "UV0"
    normal.space = "TANGENT"
    tex.image = _img(path)
    tex.extension = "REPEAT"
    nt.links.new(uv.outputs["UV"], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Color"], normal.inputs["Color"])
    nt.links.new(normal.outputs["Normal"], bsdf.inputs["Normal"])


def use_base_normal(mat):
    """Leave out the layer relief and keep only the body's own normal map, as light mode does."""
    clear_baked_normal(mat)
    nt = mat.node_tree
    normal = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED").inputs["Normal"]
    if not normal.links:
        return
    live = normal.links[0]
    mat["jwe3_live_normal"] = live.from_node.name + "|" + live.from_socket.identifier
    base = nt.nodes[mat["jwe3_base_node"]]
    if base.node_tree.get("jwe3_has_normal"):
        nt.links.new(base.outputs["Normal"], normal)
    else:
        nt.links.remove(live)


def clear_baked_normal(mat):
    """Go back to the live layer relief."""
    nt = mat.node_tree
    for node in [n for n in nt.nodes if n.name.startswith(BAKED_NORMAL)]:
        nt.nodes.remove(node)
    if "jwe3_live_normal" in mat:
        name, socket = mat["jwe3_live_normal"].rsplit("|", 1)
        bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        nt.links.new(next(s for s in nt.nodes[name].outputs if s.identifier == socket), bsdf.inputs["Normal"])
        del mat["jwe3_live_normal"]


def textures_used(mat):
    """How many textures the material samples, counting only nodes that reach its output."""
    used, seen = set(), set()

    def visit(tree, node):
        if (tree.name, node.name) in seen:
            return
        seen.add((tree.name, node.name))
        if node.type == "TEX_IMAGE" and node.image:
            used.add((node.image.name, node.interpolation, node.extension))
        if node.type == "GROUP" and node.node_tree:
            for inner in node.node_tree.nodes:
                if inner.type == "GROUP_OUTPUT":
                    visit(node.node_tree, inner)
        for link in [link for socket in node.inputs for link in socket.links]:
            visit(tree, link.from_node)
    for node in mat.node_tree.nodes:
        if node.type == "OUTPUT_MATERIAL":
            visit(mat.node_tree, node)
    return len(used)


BAKED_LAYERS = "JWE3 Baked Layers"
LAYER_OUTPUTS = ("Albedo", "Height", "Weight", "Rough")


def use_baked_layers(mat, colour_path, data_path):
    """Take the layer stack's colour, height, colour weight and roughness from baked UV0 maps.

    One node stands in for the live stack, ahead of the base overlay and the palette, so skins and
    palette edits still work. It becomes `jwe3_last_layer`, where the palette looks for its height.
    """
    nt = mat.node_tree
    images = _img(colour_path, noncolor=False), _img(data_path)
    node = nt.nodes.get(BAKED_LAYERS)
    if "jwe3_live_layer" in mat and node and node.node_tree and "Layer data" in node.node_tree.nodes:
        # Keep the group: fur and fins hold copies of this node that share it.
        for name, image in zip(("Layer colour", "Layer data"), images):
            node.node_tree.nodes[name].image = image
        mat.pop("jwe3_light", None)
        return
    clear_baked_layers(mat)
    live = nt.nodes[mat["jwe3_last_layer"]]
    g, _, gout = _new_group(f"{BAKED_LAYERS} {mat.name}", [], [
        (name, "NodeSocketColor" if name == "Albedo" else "NodeSocketFloat") for name in LAYER_OUTPUTS])
    uv = g.nodes.new("ShaderNodeUVMap")
    uv.uv_map = "UV0"
    colour, data = [g.nodes.new("ShaderNodeTexImage") for _ in range(2)]
    colour.image, data.image = images
    colour.name, data.name = "Layer colour", "Layer data"
    for tex in (colour, data):
        tex.extension = "REPEAT"
        g.links.new(uv.outputs["UV"], tex.inputs["Vector"])
    split = g.nodes.new("ShaderNodeSeparateColor")
    g.links.new(data.outputs["Color"], split.inputs["Color"])
    for name, socket in zip(LAYER_OUTPUTS, (colour.outputs["Color"], *split.outputs)):
        g.links.new(socket, gout.inputs[name])
    node = nt.nodes.new("ShaderNodeGroup")
    node.node_tree = layout(g)
    node.name = node.label = BAKED_LAYERS
    node.width = 220
    node.location = (live.location.x, live.location.y + 320)
    _move_layer_links(nt, live, node)
    mat["jwe3_live_layer"], mat["jwe3_last_layer"] = live.name, node.name


def clear_baked_layers(mat):
    """Go back to the live layer colours."""
    mat.pop("jwe3_light", None)
    if "jwe3_live_layer" not in mat:
        return
    nt = mat.node_tree
    node = nt.nodes[mat["jwe3_last_layer"]]
    _move_layer_links(nt, node, nt.nodes[mat["jwe3_live_layer"]])
    nt.nodes.remove(node)
    mat["jwe3_last_layer"] = mat["jwe3_live_layer"]
    del mat["jwe3_live_layer"]


def _move_layer_links(nt, old, new):
    for name in LAYER_OUTPUTS:
        for socket in [link.to_socket for link in old.outputs[name].links]:
            nt.links.new(new.outputs[name], socket)


def preview_albedo(mat, on=True):
    """Route the final albedo straight to the surface as pure emission, or restore the BSDF.

    For CHECKING COLOUR against a screenshot this is the only honest comparison: it removes the
    lighting rig, the AO term and the view transform, so what you see is the albedo the shader
    computed. Judging a colour model through a Cycles sun and Filmic is how you end up chasing a
    palette bug that is really an exposure difference.

    Turn it off again before judging relief -- an emissive surface has no shading, so the bump and
    normal do nothing at all.
    """
    nt = mat.node_tree
    out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    em = nt.nodes.get("JWE3_AlbedoPreview")
    if not on:
        if em:
            nt.nodes.remove(em)
        bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
        nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
        return None
    if em is None:
        em = nt.nodes.new("ShaderNodeEmission")
        em.name = "JWE3_AlbedoPreview"
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    src = bsdf.inputs["Base Color"].links
    if not src:
        raise ValueError("nothing feeding Base Color -- build the material first")
    nt.links.new(src[0].from_socket, em.inputs["Color"])
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    layout(nt, dx=340, dy=280)
    return em


def build_from_json(json_path, mask_dir, mask_prefix, **kw):
    d = json.load(open(json_path))
    kw.setdefault("fgm_path", find_base_fgm(mask_dir, mask_prefix))
    kw.setdefault("mat_name", f"JWE3_{d['species']}_{d['sex']}")
    return build(d["layers"], mask_dir, mask_prefix, **kw)


def selftest():
    """Build both groups and a two-layer stack from synthetic data, and check the maths."""
    # Go through `_shared`, NOT the builders directly. Calling blend_group() here removes the live
    # JWE3_LayerBlend datablock, which is precisely how running this selftest used to break every
    # material already in the scene.
    g = _shared(blend_group)
    assert {s.name for s in g.interface.items_tree if s.item_type == "SOCKET"} >= \
        {"PrevHeight", "LayerHeight", "Mask", "ScaleA", "ScaleB", "Blend", "Height", "Bump"}
    _shared(satcon_group)

    # the A == B == 0 collapse, computed the way the group does
    def blend_of(mask, delta=0.0):
        sm = mask * mask * (3 - 2 * mask)
        t = 2 * sm - 1
        soft = max(0.0, 1.0 - abs(t))
        return min(1.0, max(0.0, ((delta - t) * soft + t) * 0.5 + 0.5))
    assert blend_of(0.0) == 0.0 and blend_of(1.0) == 1.0
    assert abs(blend_of(0.5) - 0.5) < 1e-12
    assert 0.94 < blend_of(0.9) < 0.95, blend_of(0.9)      # a high mask does replace, by design

    layers = [{"used": True, "layer_no": 1, "swatch": "T", "blend_texture": 0,
               "blend_channel": "R", "slices": {}, "params": {"pUVTile": [8.0, 8.0]}},
              {"used": False, "layer_no": 2, "swatch": "None", "blend_texture": 0,
               "blend_channel": "G", "slices": {}, "params": {}}]
    # --- texture resolution is NAME-DRIVEN, with the prefix only as a fallback.
    #     cobra-tools reads `<textureinfo>` + `<dependency_name>` and matches
    #     `<stem>.` / `<stem>_` on disk; we now do the same, because a prefix built from the species
    #     name cannot resolve a material that mixes prefixes -- and Pyroraptor's feathers do.
    # --- a missing base normal must leave the group's Normal output UNCONNECTED and flag it.
    #     An unlinked NodeSocketVector reads as (0,0,0); feeding that zero-length normal to
    #     Bump/Principled renders the whole animal flat purple. `build` checks the flag.
    ng = base_group("Z:/nonexistent", "none", name="JWE3_selftest_nonormal")
    assert ng.get("jwe3_has_normal") is False, ng.get("jwe3_has_normal")
    gout_ = next(n for n in ng.nodes if n.type == "GROUP_OUTPUT")
    assert not gout_.inputs["Normal"].links, "Normal was wired despite having no texture"
    bpy.data.node_groups.remove(ng)

    assert find_base_fgm("Z:/nonexistent", "anything") is None
    assert find_base_fgm(None, None) is None
    assert _base_texture("Z:/nonexistent", "none", "pBaseDiffuseTexture", "", None) is None
    # a bogus fgm_path must fall through to the prefix path, never raise
    assert _base_texture("Z:/nonexistent", "none", "pBaseDiffuseTexture", "",
                         "Z:/nonexistent/none.fgm") is None

    # --- REGRESSION: building one material must not destroy another's shared groups.
    #
    # `build()` clears the in-process cache, and `_new_group` removes any datablock of the same
    # name. So a second build used to delete JWE3_LayerBlend / JWE3_SatContrast out from under the
    # first material, leaving socketless GROUP nodes inside every one of its layer groups. Nothing
    # errored: the masks simply stopped reaching the blend, `smoothstep` ran on its 0.5 default,
    # and all the layers composited at a flat 50% over the whole animal.
    #
    # Stand in for an already-built material with a bare node group that points at the shared one.
    canary = bpy.data.node_groups.new("JWE3_selftest_canary", "ShaderNodeTree")
    ref = canary.nodes.new("ShaderNodeGroup")
    ref.node_tree = _shared(blend_group)
    shared_name = ref.node_tree.name

    mat = build(layers, mask_dir="Z:/nonexistent", mask_prefix="none",
                mat_name="JWE3_selftest")
    # no masks on disk, so nothing wires up, but the material and output must still exist
    assert any(n.type == "OUTPUT_MATERIAL" for n in mat.node_tree.nodes)

    assert ref.node_tree is not None, (
        "build() destroyed the shared group a previously-built material was using -- every layer "
        "mask in it is now disconnected. See _shared.")
    assert ref.node_tree.name == shared_name, ref.node_tree.name
    bpy.data.node_groups.remove(canary)

    bpy.data.materials.remove(mat)
    print("selftest ok")


if __name__ == "__main__":
    selftest()
