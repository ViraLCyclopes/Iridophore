import bpy


material = bpy.data.materials["JWE3_Deino_OSL_MaskWrapFixed"]
nodes = material.node_tree.nodes
links = material.node_tree.links
height = nodes["JWE3 Layer Height Normal"]
script = next(node for node in height.node_tree.nodes if node.type == "SCRIPT")
text = script.script
source = text.as_string()
source = source.replace(
    "    output vector UVGradient = vector(0.0),",
    "    output color FlatlongOwner = color(0.0),\n"
    "    output vector UVGradient = vector(0.0),",
)
source = source.replace(
    "    UVGradient = -accum_uv_gradient;",
    """    float owner_best = mask_4;
    color owner_colour = color(0.1, 0.0, 0.0);
    if (mask_5 > owner_best) { owner_best = mask_5; owner_colour = color(0.0, 0.1, 0.0); }
    if (mask_6 > owner_best) { owner_best = mask_6; owner_colour = color(0.0, 0.0, 0.1); }
    if (mask_10 > owner_best) { owner_best = mask_10; owner_colour = color(0.1, 0.1, 0.0); }
    FlatlongOwner = owner_colour*owner_best;
    UVGradient = -accum_uv_gradient;""",
)
text.clear()
text.write(source)
script.script = None
script.update()
script.script = text
script.update()
height.node_tree.update_tag()
height.node_tree.interface.new_socket(
    name="FlatlongOwner", in_out="OUTPUT", socket_type="NodeSocketColor"
)
group_output = next(node for node in height.node_tree.nodes if node.type == "GROUP_OUTPUT")
height.node_tree.links.new(script.outputs["FlatlongOwner"], group_output.inputs["FlatlongOwner"])

output = next(node for node in nodes if node.type == "OUTPUT_MATERIAL" and node.is_active_output)
emission = nodes.new("ShaderNodeEmission")
links.new(height.outputs["FlatlongOwner"], emission.inputs["Color"])
links.new(emission.outputs[0], output.inputs["Surface"])

scene = bpy.context.scene
scene.view_settings.view_transform = "Standard"
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = (
    r"D:\JWE2 Stuff\Cobra Tool Versions\Main Mod Kit\JWE 3 Luas\Base Game"
    r"\Dinosaur Files\Variant Research\VariantEditor\diagnostics\renders"
    r"\deinosuchus_52_flatlong_owner.png"
)
scene.cycles.samples = 1
scene.cycles.use_denoising = False
bpy.ops.render.render(write_still=True)
