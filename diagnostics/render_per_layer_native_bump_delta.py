import re
import sys

import bpy


args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
beauty = "--beauty" in args
swap_height_scales = "--swap" in args
reverse_layers = "--reverse" in args
flatlong_mask = "--flatlong-mask" in args
flatlong_only = "--flatlong-only" in args
numeric_args = [
    value for value in args
    if value not in {
        "--beauty", "--swap", "--reverse", "--flatlong-mask", "--flatlong-only"
    }
]
position_divisor = float(numeric_args[0]) if numeric_args else 1.0


def reverse_layer_blocks(source, marker, footer):
    matches = list(re.finditer(marker, source))
    if not matches:
        raise RuntimeError(f"No OSL layer blocks matched {marker!r}")
    footer_at = source.find(footer, matches[-1].start())
    if footer_at < 0:
        raise RuntimeError(f"No OSL layer footer matched {footer!r}")
    starts = [match.start() for match in matches] + [footer_at]
    blocks = [source[starts[i]:starts[i + 1]] for i in range(len(matches))]
    return source[:starts[0]] + "".join(reversed(blocks)) + source[footer_at:]

scene = bpy.context.scene
material = bpy.data.materials["JWE3_Deino_OSL_MaskWrapFixed"]
material_nodes = material.node_tree.nodes
material_links = material.node_tree.links
base = material_nodes.get(material.get("jwe3_base_node", "Group"))
height = material_nodes["JWE3 Layer Height Normal"]

group = height.node_tree
group_input = next(node for node in group.nodes if node.type == "GROUP_INPUT")
group_output = next(node for node in group.nodes if node.type == "GROUP_OUTPUT")
script = next(node for node in group.nodes if node.type == "SCRIPT")
text = script.script
source = text.as_string()
if reverse_layers:
    source = reverse_layer_blocks(
        source, r"\n    color hm_\d+ =", "\n    // OptiX returns zero"
    )
if swap_height_scales:
    source = re.sub(
        r"(float delta_(\d+) = \(height_\2\*)([-+0-9.eE]+)( - accum_height\*)([-+0-9.eE]+)(\)\*20000;)",
        lambda match: (
            match.group(1) + match.group(5) + match.group(4) + match.group(3) + match.group(6)
        ),
        source,
    )
if flatlong_mask or flatlong_only:
    for ordinal in range(16):
        replacement = (
            f"mask_{ordinal}" if ordinal in (4, 5, 6, 10) else
            ("0.0" if flatlong_only else None)
        )
        if replacement is None:
            continue
        source = re.sub(
            rf"float blend_{ordinal} = [^;]+;",
            f"float blend_{ordinal} = {replacement};",
            source,
        )
ordinals = sorted({int(value) for value in re.findall(r"float bump_(\d+) =", source)})
if reverse_layers:
    ordinals.reverse()
if not ordinals:
    raise RuntimeError("No per-layer height variables found in compact OSL source")

output_lines = []
for ordinal in ordinals:
    output_lines.append(f"    output float LayerHeight{ordinal:02d} = 0.0,")
    output_lines.append(f"    output float LayerBlend{ordinal:02d} = 0.0,")
source = source.replace(
    "    output vector UVGradient = vector(0.0),",
    "\n".join(output_lines) + "\n    output vector UVGradient = vector(0.0),",
)
assignments = []
for ordinal in ordinals:
    assignments.append(f"    LayerHeight{ordinal:02d} = bump_{ordinal};")
    assignments.append(f"    LayerBlend{ordinal:02d} = blend_{ordinal};")
source = source.replace(
    "    UVGradient = -accum_uv_gradient;",
    "\n".join(assignments) + "\n    UVGradient = vector(0.0);",
)
source = source.replace(
    "    ProjectedDelta = -accum_projected_gradient;",
    "    ProjectedDelta = vector(0.0);",
)
text.clear()
text.write(source)
script.script = None
script.update()
script.script = text
script.update()
group.update_tag()
if "PositionScale" in script.inputs:
    script.inputs["PositionScale"].default_value /= position_divisor
colour_script = material_nodes.get("JWE3 OSL Layer Stack")
if colour_script:
    if swap_height_scales or reverse_layers or flatlong_mask or flatlong_only:
        colour_text = colour_script.script
        colour_source = colour_text.as_string()
        if reverse_layers:
            colour_source = reverse_layer_blocks(
                colour_source, r"\n    // Layer \d+:", "\n    Albedo ="
            )
        if swap_height_scales:
            colour_source = re.sub(
                r"(float delta_(\d+) = \(layer_height_\2\*)([-+0-9.eE]+)"
                r"( - accum_height\*)([-+0-9.eE]+)(\)\*20000;)",
                lambda match: (
                    match.group(1) + match.group(5) + match.group(4)
                    + match.group(3) + match.group(6)
                ),
                colour_source,
            )
        if flatlong_mask or flatlong_only:
            for ordinal in range(16):
                replacement = (
                    f"mask_{ordinal}" if ordinal in (4, 5, 6, 10) else
                    ("0.0" if flatlong_only else None)
                )
                if replacement is None:
                    continue
                colour_source = re.sub(
                    rf"float blend_{ordinal} = [^;]+;",
                    f"float blend_{ordinal} = {replacement};",
                    colour_source,
                )
        colour_text.clear()
        colour_text.write(colour_source)
        colour_script.script = None
        colour_script.update()
        colour_script.script = colour_text
        colour_script.update()
    if "PositionScale" in colour_script.inputs:
        colour_script.inputs["PositionScale"].default_value /= position_divisor

# Differentiate each layer height independently, then apply the already-computed Cobra blend
# factors to the normals. This deliberately avoids differentiating the blend masks themselves,
# which made native Bump turn every region boundary into a false cliff.
normal = group_input.outputs["BaseNormal"]
for ordinal in ordinals:
    bump = group.nodes.new("ShaderNodeBump")
    bump.name = f"JWE3 Native Layer {ordinal + 1:02d} Bump"
    bump.label = f"Layer {ordinal + 1:02d}: native height derivative"
    group.links.new(script.outputs[f"LayerHeight{ordinal:02d}"], bump.inputs["Height"])
    group.links.new(group_input.outputs["Strength"], bump.inputs["Distance"])
    group.links.new(group_input.outputs["BaseNormal"], bump.inputs["Normal"])

    mix = group.nodes.new("ShaderNodeMixRGB")
    mix.name = f"JWE3 Native Layer {ordinal + 1:02d} Mix"
    mix.label = f"Layer {ordinal + 1:02d}: Cobra blend"
    mix.blend_type = "MIX"
    mix.use_clamp = False
    group.links.new(script.outputs[f"LayerBlend{ordinal:02d}"], mix.inputs[0])
    group.links.new(normal, mix.inputs[1])
    group.links.new(bump.outputs["Normal"], mix.inputs[2])
    normal = mix.outputs[0]

normalise = group.nodes.new("ShaderNodeVectorMath")
normalise.operation = "NORMALIZE"
normalise.name = "JWE3 Native Layer Normalise"
group.links.new(normal, normalise.inputs[0])
for link in list(group_output.inputs["Normal"].links):
    group.links.remove(link)
group.links.new(normalise.outputs["Vector"], group_output.inputs["Normal"])

if not beauty:
    output = next(
        node for node in material_nodes if node.type == "OUTPUT_MATERIAL" and node.is_active_output
    )
    dot = material_nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    material_links.new(base.outputs["Normal"], dot.inputs[0])
    material_links.new(height.outputs["Normal"], dot.inputs[1])
    invert = material_nodes.new("ShaderNodeMath")
    invert.operation = "SUBTRACT"
    invert.inputs[0].default_value = 1.0
    material_links.new(dot.outputs["Value"], invert.inputs[1])
    amplify = material_nodes.new("ShaderNodeMath")
    amplify.operation = "MULTIPLY"
    amplify.inputs[1].default_value = 100.0
    material_links.new(invert.outputs[0], amplify.inputs[0])
    emission = material_nodes.new("ShaderNodeEmission")
    material_links.new(amplify.outputs[0], emission.inputs["Color"])
    material_links.new(emission.outputs[0], output.inputs["Surface"])

scene.render.image_settings.file_format = "PNG"
kind = "beauty" if beauty else "delta"
swap_suffix = "_swapAB" if swap_height_scales else ""
reverse_suffix = "_reverse" if reverse_layers else ""
mask_suffix = "_flatlongMask" if flatlong_mask else ""
only_suffix = "_flatlongOnly" if flatlong_only else ""
scene.render.filepath = (
    r"D:\JWE2 Stuff\Cobra Tool Versions\Main Mod Kit\JWE 3 Luas\Base Game"
    r"\Dinosaur Files\Variant Research\VariantEditor\diagnostics\renders"
    f"\\deinosuchus_52_per_layer_native_bump_{kind}_div{position_divisor:g}"
    f"{swap_suffix}{reverse_suffix}{mask_suffix}{only_suffix}.png"
)
scene.cycles.samples = 4
scene.cycles.use_denoising = False
bpy.ops.render.render(write_still=True)
