import sys

import bpy


scene = bpy.context.scene
material = bpy.data.materials["JWE3_Deino_OSL_MaskWrapFixed"]
nodes = material.node_tree.nodes
links = material.node_tree.links
base = nodes.get(material.get("jwe3_base_node", "Group"))
height = nodes["JWE3 Layer Height Normal"]
output = next(node for node in nodes if node.type == "OUTPUT_MATERIAL" and node.is_active_output)

arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
projection_divisor = float(arguments[0]) if arguments else 1.0
if projection_divisor != 1.0:
    color_stack = nodes["JWE3 OSL Layer Stack"]
    height_stack = next(node for node in height.node_tree.nodes if node.type == "SCRIPT")
    color_stack.inputs["PositionScale"].default_value /= projection_divisor
    height_stack.inputs["PositionScale"].default_value /= projection_divisor

# Internal OSL Text edits are saved independently of the compiled shader cache. Detach and
# reattach the script before the first render so this disposable process compiles the saved test.
height_script = next(node for node in height.node_tree.nodes if node.type == "SCRIPT")
height_text = height_script.script
height_script.script = None
height_script.update()
height_script.script = height_text
height_script.update()
height.node_tree.update_tag()

dot = nodes.new("ShaderNodeVectorMath")
dot.operation = "DOT_PRODUCT"
links.new(base.outputs["Normal"], dot.inputs[0])
links.new(height.outputs["Normal"], dot.inputs[1])

invert = nodes.new("ShaderNodeMath")
invert.operation = "SUBTRACT"
invert.inputs[0].default_value = 1.0
links.new(dot.outputs["Value"], invert.inputs[1])

amplify = nodes.new("ShaderNodeMath")
amplify.operation = "MULTIPLY"
amplify.inputs[1].default_value = 100.0
links.new(invert.outputs[0], amplify.inputs[0])

emission = nodes.new("ShaderNodeEmission")
links.new(amplify.outputs[0], emission.inputs["Color"])
links.new(emission.outputs[0], output.inputs["Surface"])

scene.render.image_settings.file_format = "PNG"
test_name = bpy.path.basename(bpy.data.filepath).removesuffix(".blend")
scene.render.filepath = (
    r"D:\JWE2 Stuff\Cobra Tool Versions\Main Mod Kit\JWE 3 Luas\Base Game"
    r"\Dinosaur Files\Variant Research\VariantEditor\diagnostics\renders"
    rf"\{test_name}_delta_div{projection_divisor:g}.png"
)
scene.cycles.samples = 4
scene.cycles.use_denoising = False
bpy.ops.render.render(write_still=True)
