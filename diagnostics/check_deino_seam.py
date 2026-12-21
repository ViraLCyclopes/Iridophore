"""Check the frame 13174 belly close-up rendered at 832 x 520, 6 samples, denoised.

Run with python diagnostics/check_deino_seam.py before.png after.png
Use the same camera, lighting and material settings for both images.
"""
import argparse

import numpy as np
from PIL import Image


def contrasts(path):
    with Image.open(path) as image:
        if image.size != (832, 520):
            raise ValueError(f"{path} has size {image.size}, expected 832 x 520")
        values = np.asarray(image.convert("RGB"), dtype=float)
    # Layer 7 V crosses -3 at x ~435.7 inside triangle 12024. Compare the
    # two edges of column 435 against nearby columns in the same strip.
    strip = values[310:346, 430:442].mean(axis=2)
    jumps = np.abs(np.diff(strip, axis=1)).mean(axis=0)
    return jumps[4:6].mean(), np.median(jumps[[0, 1, 2, 7, 8, 9, 10]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    before, baseline = contrasts(args.before)
    after, control = contrasts(args.after)
    print(f"Tile edge {before:.2f} -> {after:.2f}, neighbouring edges {baseline:.2f} -> {control:.2f}")
    if baseline <= 0 or before < 2 * baseline:
        raise SystemExit("The reference does not reproduce the expected seam")
    if not (0.75 * baseline <= control <= 1.25 * baseline and after <= 1.5 * control):
        raise SystemExit("Unexpected seam or change to surrounding detail")
