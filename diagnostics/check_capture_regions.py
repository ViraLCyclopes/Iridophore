"""Run with -b 'Deinosuchus Capture Coordinates.blend' -P this_file in Blender 5.2."""
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector


# CPU reference from frame 13174 packed records. Each row holds the triangle,
# projection plane, vertex IDs, and the wrapped UV pairs for layers 5, 6, 7, 1, 8.
REGIONS = [
    ('plates', 9484, 'x', (5387, 5385, 5384),
     (0.37548011, 0.14929269, 0.75108425, 0.03578549, 0.72994669, 0.88986462, 0.39954747, 0.85884057, 0.29265469, 0.60962015)),
    ('edge56', 23680, 'x', (5269, 5249, 5255),
     (0.26503614, 0.18299627, 0.31091525, 0.80288005, 0.16336729, 0.24253798, 0.25107573, 0.57371901, 0.73813135, 0.56323195)),
    ('edge67', 20160, 'x', (11679, 5214, 5262),
     (0.28802749, 0.56938164, 0.07433627, 0.18824895, 0.95668196, 0.98960282, 0.83211897, 0.06101261, 0.75497352, 0.28142769)),
    ('rounded', 14712, 'x', (5262, 5217, 5249),
     (0.01253395, 0.00134324, 0.3687209, 0.10124375, 0.97547107, 0.24542843, 0.870205, 0.57957803, 0.61973727, 0.46866742)),
    ('mirror', 9193, 'y', (8504, 8505, 8500),
     (0.19850899, 0.74769887, 0.66643341, 0.09469329, 0.56811319, 0.15581923, 0.28772281, 0.39793776, 0.00954384, 0.82273016)),
    ('back', 8761, 'y', (6203, 6200, 6192),
     (0.67431805, 0.65776826, 0.1327701, 0.50608986, 0.53524631, 0.07758241, 0.27515481, 0.21232258, 0.8508478, 0.08529123)),
    ('head', 17379, 'y', (1947, 1961, 1952),
     (0.63625318, 0.69404978, 0.66115492, 0.04808105, 0.10536467, 0.31493496, 0.10647582, 0.53128046, 0.05904295, 0.21062429)),
    ('tail', 19222, 'x', (9978, 9934, 9955),
     (0.95068895, 0.88368508, 0.70501767, 0.05139253, 0.39229157, 0.62970837, 0.79619251, 0.33149682, 0.09608508, 0.79736715)),
    ('leg', 21883, 'z', (8594, 8584, 8586),
     (0.33510209, 0.78689578, 0.49828678, 0.35739584, 0.93924829, 0.0780939, 0.20218585, 0.07822426, 0.45790617, 0.87834225)),
    ('belly', 18944, 'y', (5208, 5214, 5205),
     (0.75238358, 0.11451673, 0.10804479, 0.62891992, 0.68784259, 0.15581923, 0.2871743, 0.39793776, 0.49250103, 0.25863541)),
]


def check(folder):
    scene = bpy.context.scene
    obj = bpy.data.objects["deinosuchus_female_L0: "]
    tree = obj.active_material.node_tree
    stack = tree.nodes["JWE3 OSL Layer Stack"]
    height = tree.nodes["JWE3 Layer Height Normal"].node_tree.nodes["JWE3 OSL Height Normal"]
    code = stack.script.as_string()
    body = code[code.index("    int bound ="):code.index("    vector raw_w")]
    lines = height.script.as_string().splitlines()
    calls = [line for line in lines if (line.strip().startswith(("vector shifted_", "projected_uv("))
                                       and ("shifted_4" in line or "shifted_5" in line))
             or ("layer_uv(" in line and any(f"hu_{j}," in line for j in (0, 6, 7)))]
    masks = [line for line in code.splitlines()
             if any(f"color mask_color_{j} =" in line for j in (0, 1, 2, 4, 5, 6, 7))]
    text = bpy.data.texts.new("ProjectionProbe.osl")
    text.write(code[:code.index("shader JWE3_")] + """
shader Probe(point UV=point(0), float Axis=0, float PassIndex=0, point RestPosition=point(0), vector RestNormal=vector(0),
    vector GameTangent=vector(0), float FlipBitangent=0, vector WarpOffset=vector(0),
    point ModelCenter=point(0), float PositionScale=1, output color Sample=color(0)){
    float ux_4,vx_4,uy_4,vy_4,uz_4,vz_4,ux_5,vx_5,uy_5,vy_5,uz_5,vz_5,hu_6,hv_6,hu_0,hv_0,hu_7,hv_7;
""" + body + "\n".join(calls + masks) + """
    color a = Axis < 0.5 ? color(ux_4,vx_4,ux_5) :
              Axis < 1.5 ? color(uy_4,vy_4,uy_5) : color(uz_4,vz_4,uz_5);
    float b = Axis < 0.5 ? vx_5 : Axis < 1.5 ? vy_5 : vz_5;
    Sample = PassIndex < 0.5 ? a : PassIndex < 1.5 ? color(b,hu_6,hv_6) :
             PassIndex < 2.5 ? color(hu_0,hv_0,hu_7) :
             PassIndex < 3.5 ? color(hv_7,mask_color_0[0],mask_color_7[0]) :
             PassIndex < 4.5 ? color(mask_color_4[0],mask_color_5[0],mask_color_6[0]) :
             color(mask_color_1[0],mask_color_2[0],1.0);
}""")
    probe = tree.nodes.new("ShaderNodeScript")
    probe.mode = "INTERNAL"
    probe.script = text
    probe.update()
    tree.links.new(stack.inputs["UV"].links[0].from_socket, probe.inputs["UV"])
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

    def read(index):
        probe.inputs["PassIndex"].default_value = index
        scene.render.filepath = str(Path(folder) / f"probe{index}.exr")
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(scene.render.filepath, check_existing=False)
        values = np.array(img.pixels[:]).reshape(-1, 4).mean(axis=0)[:3]
        bpy.data.images.remove(img)
        return values

    errors = []
    rest = {}
    for frame in (1, 3):
        scene.frame_set(frame)
        for name, tri, plane, indices, expected in REGIONS:
            mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
            assert tuple(mesh.loop_triangles[tri].vertices) == indices
            a, b, c = (mesh.vertices[i].co.copy() for i in indices)
            normal = (b - a).cross(c - a).normalized()
            cam = scene.camera
            cam.data.clip_start = .0001
            cam.data.type = "ORTHO"
            cam.data.ortho_scale = .00004
            cam.location = (a + b + c) / 3 + normal * .005
            cam.rotation_euler = normal.to_track_quat("Z", "Y").to_euler()
            probe.inputs["Axis"].default_value = "xyz".index(plane)
            values = np.concatenate([read(i) for i in range(6)])
            uv = values[:10]
            masks = values[10:17]  # 1, 8, 5, 6, 7, 2, 3
            assert values[17] > .99
            if name == "plates":
                assert masks[0] > .99 and masks[1] > .1 and max(masks[2:]) < .01
            if name == "edge56":
                assert min(masks[2:4]) > .1
            if name == "edge67":
                assert min(masks[3:5]) > .1
            delta = (uv - expected + .5) % 1 - .5
            error = np.linalg.norm(delta.reshape(5, 2), axis=1) * 512
            errors.extend(error)
            print(frame, name, "texels", error.round(5), "masks", (255*masks).round(1))
            if frame == 1:
                rest[name] = (uv, masks)
            else:
                errors.extend(512 * np.linalg.norm((uv-rest[name][0]).reshape(5, 2), axis=1))
                assert np.max(abs(masks-rest[name][1])) < .01
    print("Max error or drift", max(errors))
    assert max(errors) < .01


if __name__ == "__main__":
    assert bpy.app.background
    with tempfile.TemporaryDirectory() as folder:
        check(folder)
