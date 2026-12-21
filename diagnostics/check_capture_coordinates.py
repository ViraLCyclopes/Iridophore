"""Run with -b 'Deinosuchus Capture Coordinates.blend' -P this_file in Blender 5.2."""
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector


def check(folder):
    scene = bpy.context.scene
    obj = bpy.data.objects["deinosuchus_female_L0: "]
    tree = obj.active_material.node_tree
    stack = tree.nodes["JWE3 OSL Layer Stack"]
    height = tree.nodes["JWE3 Layer Height Normal"].node_tree.nodes["JWE3 OSL Height Normal"]
    code = stack.script.as_string()
    body = code[code.index("    int bound ="):code.index("    vector raw_w")]
    lines = height.script.as_string().splitlines()
    shift = next(line for line in lines if "vector shifted_5 =" in line)
    plane = next(line for line in lines if "projected_uv(-shifted_5[2]" in line)
    text = bpy.data.texts.new("ProjectionProbe.osl")
    text.write(code[:code.index("shader JWE3_")] + """
shader Probe(point RestPosition=point(0), vector RestNormal=vector(0),
    vector GameTangent=vector(0), float FlipBitangent=0, vector WarpOffset=vector(0),
    point ModelCenter=point(0), float PositionScale=1, output color Sample=color(0)){
""" + body + shift + "\n    float ux_5, vx_5;\n" + plane + """
    Sample=color(ux_5, vx_5, abs(game_n[0]));
}""")
    probe = tree.nodes.new("ShaderNodeScript")
    probe.mode = "INTERNAL"
    probe.script = text
    probe.update()
    for key in ("RestPosition", "RestNormal", "GameTangent", "FlipBitangent"):
        link, = stack.inputs[key].links
        assert height.inputs[key].links[0].from_node.attribute_name == link.from_node.attribute_name
        tree.links.new(link.from_socket, probe.inputs[key])
    for key in ("PositionScale", "ModelCenter", "WarpOffset"):
        probe.inputs[key].default_value = stack.inputs[key].default_value
    emission = tree.nodes.new("ShaderNodeEmission")
    tree.links.new(probe.outputs["Sample"], emission.inputs[0])
    tree.links.new(emission.outputs[0], tree.nodes["Material Output"].inputs[0])
    scene.cycles.samples = 2
    scene.cycles.use_denoising = False
    scene.render.resolution_x = scene.render.resolution_y = 8
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "OPEN_EXR"
    scene.render.image_settings.color_depth = "32"
    # Independent CPU reconstruction from the packed records in frame 13174.
    expected = np.array([0.91176288, 0.91146410])
    samples = []
    for frame in (1, 3):
        scene.frame_set(frame)
        mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        center = sum((mesh.vertices[i].co for i in (5269, 5413, 11679)), Vector()) / 3
        cam = scene.camera
        cam.data.clip_start = .001
        cam.data.type = "ORTHO"
        cam.data.ortho_scale = .00015
        cam.location = center + Vector((.08, 0, 0))
        cam.rotation_euler = (1.57079633, 0, 1.57079633)
        scene.render.filepath = str(Path(folder) / f"probe{frame}.exr")
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(scene.render.filepath)
        uv = np.array(img.pixels[:]).reshape(-1, 4).mean(axis=0)[:2]
        bpy.data.images.remove(img)
        error = 512 * np.linalg.norm(uv - expected)
        print(frame, uv, "error in texels", error)
        assert error < .01
        samples.append(uv)
    assert 512 * np.linalg.norm(samples[1] - samples[0]) < .01


if __name__ == "__main__":
    assert bpy.app.background
    with tempfile.TemporaryDirectory() as folder:
        check(folder)
