import unittest

import numpy as np

from bake_layers import validate_uv0


class SharedUVTests(unittest.TestCase):
    def test_offset_mirror_keeps_original_uvs(self):
        tri = np.array([[0., 0.], [1., 0.], [0., 1.]])
        uv = np.vstack([tri, tri[::-1] + [1., 0.]])
        copy = uv.copy()
        validate_uv0(uv)
        np.testing.assert_array_equal(uv, copy)

    def test_missing_or_clipped_primary_square(self):
        for u in (0.9, 1.2):
            with self.assertRaises(ValueError):
                validate_uv0(np.array([[u, 0.], [1.5, 0.], [1.5, 1.]]))
