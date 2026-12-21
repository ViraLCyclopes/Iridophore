from pathlib import Path
import tempfile
import unittest

import numpy as np

from bake_layers import publish, square_paths, uv_squares, validate_uv0

TRI = np.array([[0., 0.], [1., 0.], [0., 1.]])


class SharedUVTests(unittest.TestCase):
    def test_offset_mirror_keeps_original_uvs(self):
        uv = np.vstack([TRI, TRI[::-1] + [1., 0.]])
        copy = uv.copy()
        validate_uv0(uv)
        np.testing.assert_array_equal(uv, copy)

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
