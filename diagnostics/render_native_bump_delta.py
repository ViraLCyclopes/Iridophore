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
source = source.replace(
    "    output vector UVGradient = vector(0.0),",
    "    output float BumpHeight = 0.0,\n"
    "    output vector UVGradient = vector(0.0),",
)
source = source.replace(
    "    UVGradient = -accum_uv_gradient;",
    "    BumpHeight = accum_bump;\n"
    "    UVGradient = vector(0.0);",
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

bump = group.nodes.new("ShaderNodeBump")
bump.name = "JWE3 Native Final Bump"
bump.label = "Native derivative of blended OSL height"
group.links.new(script.outputs["BumpHeight"], bump.inputs["Height"])
group.links.new(group_input.outputs["Strength"], bump.inputs["Distance"])
group.links.new(group_input.outputs["BaseNormal"], bump.inputs["Normal"])
for link in list(group_output.inputs["Normal"].links):
    group.links.remove(link)
group.links.new(bump.outputs["Normal"], group_output.inputs["Normal"])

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
    r"\deinosuchus_52_native_bump_delta.png"
)
scene.cycles.samples = 4
scene.cycles.use_denoising = False
bpy.ops.render.render(write_still=True)
