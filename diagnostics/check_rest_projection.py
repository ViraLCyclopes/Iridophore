"""Open Deinosuchus Rest Projection.blend in background Blender and run with -P."""
import bpy
import numpy as np


def vectors(items, field):
    out = np.empty(len(items) * 3, dtype=np.float32)
    items.foreach_get(field, out)
    return out.reshape(-1, 3)


def check():
    obj = bpy.data.objects["deinosuchus_female_L0: "]
    scene = bpy.context.scene
    tree = obj.active_material.node_tree
    height = tree.nodes["JWE3 Layer Height Normal"].node_tree
    scripts = [tree.nodes["JWE3 OSL Layer Stack"], height.nodes["JWE3 OSL Height Normal"]]
    for script in scripts:
        for socket, name in (("RestPosition", "JWE3_RestPosition"), ("RestNormal", "ct_normals")):
            link, = script.inputs[socket].links
            assert link.from_socket.name == "Vector" and link.from_node.attribute_name == name
        assert "bound ? RestPosition" in script.script.as_string()
    mesh = obj.data
    rest = vectors(mesh.vertices, "co")
    normals = vectors(mesh.attributes["ct_normals"].data, "vector")
    flank = (rest[:, 0] > .55) & (abs(rest[:, 1] - .2) < .45) & (rest[:, 2] > .2) & (rest[:, 2] < .78)
    assert flank.sum() > 50
    frame = scene.frame_current
    try:
        for index in (1, 3):
            scene.frame_set(index)
            evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
            positions = vectors(evaluated.attributes["JWE3_RestPosition"].data, "vector")
            np.testing.assert_array_equal(positions, rest)
            np.testing.assert_array_equal(vectors(evaluated.attributes["ct_normals"].data, "vector"), normals)
            # Dominant X plane uses (-game Z, -game Y), i.e. Blender Y and -Z.
            # Rotation preserves displacement length. Report before periodic wrapping.
            delta = (vectors(evaluated.vertices, "co") - rest)[flank, 1:]
            tile = np.array([8.96, 11.92])
            scale = scripts[0].inputs["PositionScale"].default_value
            live = np.linalg.norm(delta * tile * scale * 512, axis=1)
            print(f"Frame {index}, {flank.sum()} vertices, median live drift {np.median(live):.3f} texels, rest drift 0")
            assert (np.median(live) < .01 if index == 1 else np.median(live) > 100)
    finally:
        scene.frame_set(frame)


if __name__ == "__main__":
    check()
