from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

from bake_layers import colour_samples, linear_to_srgb, map_paths, publish, square_paths, uv_squares, validate_uv0

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
from skin_layers import apply_skin, changed_layers

TRI = np.array([[0., 0.], [1., 0.], [0., 1.]])


class SharedUVTests(unittest.TestCase):
    def test_offset_mirror_keeps_original_uvs(self):
        uv = np.vstack([TRI, TRI[::-1] + [1., 0.]])
        copy = uv.copy()
        validate_uv0(uv)
        np.testing.assert_array_equal(uv, copy)

    def test_second_side_one_square_to_the_left(self):
        """Indoraptor's second side sits at U -1..0, and repeats the same texture."""
        validate_uv0(np.vstack([TRI, TRI - [1., 0.]]))

    def test_face_across_the_left_edge_is_refused(self):
        with self.assertRaisesRegex(ValueError, "cross"):
            validate_uv0(np.vstack([TRI, [[-.1, 0.], [.1, 0.], [.1, 1.]]]))

    def test_missing_or_clipped_primary_square(self):
        for u in (0.9, 1.2):
            with self.assertRaises(ValueError):
                validate_uv0(np.array([[u, 0.], [1.5, 0.], [1.5, 1.]]))


class UVSquareTests(unittest.TestCase):
    def test_single_square_species(self):
        self.assertEqual(uv_squares(TRI), [0])

    def test_every_occupied_square_is_listed_once(self):
        # Indominus rex uses three.
        uv = np.vstack([TRI + [2., 0.], TRI, TRI + [1., 0.], TRI + [1., 0.]])
        self.assertEqual(uv_squares(uv), [0, 1, 2])

    def test_empty_square_between_two_is_skipped(self):
        self.assertEqual(uv_squares(np.vstack([TRI, TRI + [2., 0.]])), [0, 2])

    def test_face_across_a_later_boundary_is_refused(self):
        across = np.array([[1.9, 0.], [2.1, 0.], [2.1, 1.]])
        with self.assertRaisesRegex(ValueError, "cross"):
            uv_squares(np.vstack([TRI, across]))

    def test_square_left_of_the_first_has_no_udim_number(self):
        with self.assertRaisesRegex(ValueError, "Separate map per UV square"):
            uv_squares(np.vstack([TRI, TRI - [1., 0.]]))

    def test_square_above_the_first_row_is_refused(self):
        with self.assertRaisesRegex(ValueError, "row"):
            uv_squares(np.vstack([TRI, TRI + [0., 1.]]))


class SquarePathTests(unittest.TestCase):
    def test_one_square_keeps_the_chosen_name(self):
        self.assertEqual(square_paths(Path("a/Acro.png"), [0]), {0: Path("a/Acro.png")})

    def test_several_squares_use_blender_udim_numbers(self):
        self.assertEqual(square_paths(Path("a/Rex 1.3.3.png"), [0, 1, 2]),
                         {0: Path("a/Rex 1.3.3.1001.png"), 1: Path("a/Rex 1.3.3.1002.png"),
                          2: Path("a/Rex 1.3.3.1003.png")})

    def test_picking_an_earlier_square_does_not_stack_numbers(self):
        self.assertEqual(square_paths(Path("a/Rex.1002.png"), [0, 1]),
                         {0: Path("a/Rex.1001.png"), 1: Path("a/Rex.1002.png")})


class MapPathTests(unittest.TestCase):
    def names(self, name):
        return [path.name for path in map_paths(Path("a") / name).values()]

    def test_colour_maps_sit_beside_the_normal(self):
        self.assertEqual(map_paths(Path("a/Rex 1.3.3.png")),
                         {"base": Path("a/Rex 1.3.3_BaseColor.png"),
                          "rough": Path("a/Rex 1.3.3_Roughness.png"),
                          "layer": Path("a/Rex 1.3.3_LayerColor.png"),
                          "data": Path("a/Rex 1.3.3_LayerData.exr")})

    def test_the_word_normal_is_not_repeated_in_colour_names(self):
        self.assertEqual(self.names("Rex_layer_normal.png")[0], "Rex_layer_BaseColor.png")
        self.assertEqual(self.names("Abnormal.png")[0], "Abnormal_BaseColor.png")

    def test_square_number_stays_last(self):
        # Blender and Painter both need name.1002.png.
        self.assertEqual(self.names("Rex.1002.png")[0], "Rex_BaseColor.1002.png")


class ColourEncodingTests(unittest.TestCase):
    def test_srgb_curve(self):
        got = linear_to_srgb(np.array([-1., 0., .002, .2140411, 1., 2.]))
        np.testing.assert_allclose(got, [0., 0., .02584, .5, 1., 1.], atol=1e-5)


def layer(number, **params):
    defaults = {"pRemapLutIndex": [3.], "pDiffuseSaturation": [1.], "pDiffuseContrast": [.5],
                "pGlobalColouringWeight": [1.], "pUVTile": [9., 4.]}
    return {"layer_no": number, "params": {**defaults, **params}}


class ColourSampleTests(unittest.TestCase):
    def test_small_maps_take_more_samples_per_pixel(self):
        """Swatches repeat up to 20 times, about 10000 texels across a map. One sample skips most."""
        self.assertEqual([colour_samples(size) for size in (256, 2048, 4096, 8192)], [16, 16, 4, 1])


class SkinLayerTests(unittest.TestCase):
    """A skin can replace two colour settings of each layer. The game ignores the other two it holds."""

    def test_enabled_settings_replace_the_layer_values(self):
        layers = [layer(1), layer(13)]
        skin = {"u_enableRemapIndex13": [1.], "u_remapIndex13": [-1.],
                "u_enableBaseColourSaturation13": [1.], "u_baseColourSaturation13": [.25],
                "u_enableBaseColourContrast13": [1.], "u_baseColourContrast13": [.75],
                "u_enableGlobalColourWeight13": [1.], "u_globalColourWeight13": [0.]}
        first, last = apply_skin(layers, skin)
        self.assertEqual(first["params"], layers[0]["params"])
        self.assertEqual(last["params"], {**layers[1]["params"], "pRemapLutIndex": [-1.],
                                          "pGlobalColouringWeight": [0.]})

    def test_saturation_and_contrast_never_reach_the_layers(self):
        """The game uploads 0xff, "use the layer's own", for both in all 48 captured skins."""
        skin = {"u_enableBaseColourSaturation1": [1.], "u_baseColourSaturation1": [.25],
                "u_enableBaseColourContrast1": [1.], "u_baseColourContrast1": [.75]}
        self.assertEqual(apply_skin([layer(1)], skin), [layer(1)])
        self.assertEqual(changed_layers([layer(1)], {}, skin), [])

    def test_disabled_settings_are_ignored(self):
        skin = {"u_enableRemapIndex1": [0.], "u_remapIndex1": [7.], "u_baseColourContrast1": [0.]}
        self.assertEqual(apply_skin([layer(1)], skin), [layer(1)])

    def test_the_original_layers_are_left_alone(self):
        layers = [layer(1)]
        apply_skin(layers, {"u_enableRemapIndex1": [1.], "u_remapIndex1": [7.]})
        self.assertEqual(layers, [layer(1)])

    def test_a_layer_without_settings_stays_empty(self):
        empty = {"layer_no": 1, "params": {}}
        self.assertEqual(apply_skin([empty], {"u_enableRemapIndex1": [1.], "u_remapIndex1": [7.]}),
                         [empty])

    def test_changed_layers_compares_two_skins(self):
        layers = [layer(1), layer(2)]
        plain = {}
        other = {"u_enableGlobalColourWeight2": [1.], "u_globalColourWeight2": [.9]}
        same = {"u_enableGlobalColourWeight2": [1.], "u_globalColourWeight2": [1.]}
        self.assertEqual(changed_layers(layers, plain, other), [2])
        self.assertEqual(changed_layers(layers, plain, same), [])


class PublishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def files(self):
        pairs = []
        for name in ("one", "two"):
            source = self.root / (name + ".tmp")
            source.write_text(name)
            pairs.append((source, self.root / (name + ".png")))
        return pairs

    def test_all_maps_are_published(self):
        pairs = self.files()
        publish(pairs)
        self.assertEqual([target.read_text() for _, target in pairs], ["one", "two"])

    def test_an_existing_map_is_kept_and_nothing_else_appears(self):
        pairs = self.files()
        pairs[1][1].write_text("mine")
        with self.assertRaises(FileExistsError):
            publish(pairs)
        self.assertEqual(pairs[1][1].read_text(), "mine")
        self.assertFalse(pairs[0][1].exists())


if __name__ == "__main__":
    unittest.main()
