import re

import bpy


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
ordinals = sorted({int(value) for value in re.findall(r"float bump_(\d+) =", source)})
projected = {int(value) for value in re.findall(r"float hhy_(\d+),", source)}
per_plane = projected & {4, 5, 6, 10}  # FlatLong layers 05/06/07/11.
if not ordinals:
    raise RuntimeError("No per-layer height variables found in compact OSL source")

output_lines = ["    output vector ProjectionWeights = vector(0.0),"]
for ordinal in ordinals:
    output_lines.append(f"    output float LayerBlend{ordinal:02d} = 0.0,")
    if ordinal in per_plane:
        for plane in "XYZ":
            output_lines.append(f"    output float LayerHeight{ordinal:02d}{plane} = 0.0,")
    else:
        output_lines.append(f"    output float LayerHeight{ordinal:02d} = 0.0,")
source = source.replace(
    "    output vector UVGradient = vector(0.0),",
    "\n".join(output_lines) + "\n    output vector UVGradient = vector(0.0),",
)

assignments = ["    ProjectionWeights = weights;"]
for ordinal in ordinals:
    assignments.append(f"    LayerBlend{ordinal:02d} = blend_{ordinal};")
    if ordinal in per_plane:
        hscale_match = re.search(
            rf"float bump_{ordinal} = hs_{ordinal}\*([^;]+);", source
        )
        if not hscale_match:
            raise RuntimeError(f"Could not recover height scale for projected layer {ordinal}")
        hscale = hscale_match.group(1)
        assignments.extend(
            (
                f"    LayerHeight{ordinal:02d}X = hhx_{ordinal}*{hscale};",
                f"    LayerHeight{ordinal:02d}Y = hhy_{ordinal}*{hscale};",
                f"    LayerHeight{ordinal:02d}Z = hhz_{ordinal}*{hscale};",
            )
        )
    else:
        assignments.append(f"    LayerHeight{ordinal:02d} = bump_{ordinal};")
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

separate = group.nodes.new("ShaderNodeSeparateXYZ")
group.links.new(script.outputs["ProjectionWeights"], separate.inputs[0])
xy_sum = group.nodes.new("ShaderNodeMath")
xy_sum.operation = "ADD"
group.links.new(separate.outputs["X"], xy_sum.inputs[0])
group.links.new(separate.outputs["Y"], xy_sum.inputs[1])
xy_safe = group.nodes.new("ShaderNodeMath")
xy_safe.operation = "MAXIMUM"
xy_safe.inputs[1].default_value = 1.0e-8
group.links.new(xy_sum.outputs[0], xy_safe.inputs[0])
xy_ratio = group.nodes.new("ShaderNodeMath")
xy_ratio.operation = "DIVIDE"
group.links.new(separate.outputs["Y"], xy_ratio.inputs[0])
group.links.new(xy_safe.outputs[0], xy_ratio.inputs[1])

normal = group_input.outputs["BaseNormal"]
for ordinal in ordinals:
    if ordinal in per_plane:
        plane_normals = []
        for plane in "XYZ":
            bump = group.nodes.new("ShaderNodeBump")
            bump.name = f"JWE3 Native Layer {ordinal + 1:02d} {plane} Bump"
            bump.label = f"Layer {ordinal + 1:02d} {plane}: native derivative"
            group.links.new(
                script.outputs[f"LayerHeight{ordinal:02d}{plane}"], bump.inputs["Height"]
            )
            group.links.new(group_input.outputs["Strength"], bump.inputs["Distance"])
            group.links.new(group_input.outputs["BaseNormal"], bump.inputs["Normal"])
            plane_normals.append(bump.outputs["Normal"])
        mix_xy = group.nodes.new("ShaderNodeMixRGB")
        mix_xy.blend_type = "MIX"
        mix_xy.use_clamp = False
        group.links.new(xy_ratio.outputs[0], mix_xy.inputs[0])
        group.links.new(plane_normals[0], mix_xy.inputs[1])
        group.links.new(plane_normals[1], mix_xy.inputs[2])
        mix_xyz = group.nodes.new("ShaderNodeMixRGB")
        mix_xyz.blend_type = "MIX"
        mix_xyz.use_clamp = False
        group.links.new(separate.outputs["Z"], mix_xyz.inputs[0])
        group.links.new(mix_xy.outputs[0], mix_xyz.inputs[1])
        group.links.new(plane_normals[2], mix_xyz.inputs[2])
        layer_normal = mix_xyz.outputs[0]
    else:
        bump = group.nodes.new("ShaderNodeBump")
        bump.name = f"JWE3 Native Layer {ordinal + 1:02d} Bump"
        bump.label = f"Layer {ordinal + 1:02d}: native derivative"
        group.links.new(script.outputs[f"LayerHeight{ordinal:02d}"], bump.inputs["Height"])
        group.links.new(group_input.outputs["Strength"], bump.inputs["Distance"])
        group.links.new(group_input.outputs["BaseNormal"], bump.inputs["Normal"])
        layer_normal = bump.outputs["Normal"]

    mix = group.nodes.new("ShaderNodeMixRGB")
    mix.name = f"JWE3 Native Layer {ordinal + 1:02d} Mix"
    mix.label = f"Layer {ordinal + 1:02d}: Cobra blend"
    mix.blend_type = "MIX"
    mix.use_clamp = False
    group.links.new(script.outputs[f"LayerBlend{ordinal:02d}"], mix.inputs[0])
    group.links.new(normal, mix.inputs[1])
    group.links.new(layer_normal, mix.inputs[2])
    normal = mix.outputs[0]

normalise = group.nodes.new("ShaderNodeVectorMath")
normalise.operation = "NORMALIZE"
group.links.new(normal, normalise.inputs[0])
for link in list(group_output.inputs["Normal"].links):
    group.links.remove(link)
group.links.new(normalise.outputs["Vector"], group_output.inputs["Normal"])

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
scene.render.filepath = (
    r"D:\JWE2 Stuff\Cobra Tool Versions\Main Mod Kit\JWE 3 Luas\Base Game"
    r"\Dinosaur Files\Variant Research\VariantEditor\diagnostics\renders"
    r"\deinosuchus_52_per_plane_native_bump_delta.png"
)
scene.cycles.samples = 4
scene.cycles.use_denoising = False
bpy.ops.render.render(write_still=True)
