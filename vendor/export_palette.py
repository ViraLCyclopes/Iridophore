"""Assemble a variant's full colour block and dump it to JSON for the Blender side.

  * the variant FGM (`variant_reader.py`) gives the key colour/tolerance/threshold/type, both
    rotations, both brightnesses and saturations, the palette height scale/offset/strength, and the
    seed and complexity;
  * `seed_gradient.py` turns the seed and complexity into the twelve gradient numbers, with the
    game's own formula.

`gradient_coefficients.json` holds gradients captured from the game. They only cross-check the
formula.

    python export_palette.py Baryonyx 0
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import material_block as mb  # noqa: E402
import seed_gradient  # noqa: E402
import variant_reader as vr  # noqa: E402

import _paths  # noqa: E402  (vendored: data lives inside the package, not beside this file)
COEFFS = _paths.coeffs()
OUT = _paths.palettejson_dir()


def _s(v):
    return float(v[0]) if isinstance(v, (list, tuple)) else float(v)


# One harvested row is a misidentified block: its phase disagrees with the seed's other captures and
# with the game's formula.
CORRUPT_ROWS = {(30, 5)}

def available():
    """{(seed, complexity): row} for every clean harvested coefficient set."""
    return {(int(r["seed"]), int(r["complexity"])): r
            for r in json.load(open(COEFFS)).values()
            if (int(r["seed"]), int(r["complexity"])) not in CORRUPT_ROWS}


def by_seed():
    """{seed: row}, one captured row per seed: the one at the highest complexity."""
    return {seed: row for (seed, _cx), row in sorted(available().items())}


def block(species, variant, sex="Female", coeffs=None):
    """The decoded colour block for one variant.

    `coeffs` forces other gradient numbers -- useful for previewing what a species would look like
    under another palette, which is NOT the same as rendering it accurately. Anything built that
    way must be labelled as a stand-in.
    """
    v = vr.read_all_variants(species, sex)[variant]
    seed = int(_s(v["u_globalPaletteSeed"]))
    cx = int(_s(v["u_globalPaletteMaximumComplexity"]))
    enabled = coeffs is not None or seed != 0          # seed 0: the game draws no gradient
    if coeffs is None:
        coeffs = seed_gradient.gradient(seed, cx)
    return {
        "species": species, "sex": sex, "variant": variant, "seed": seed, "complexity": cx,
        "keyColour": [float(x) for x in v["u_globalKeyColour"]],
        "keyTolerance": _s(v["u_globalKeyTolerance"]),
        "keyThreshold": _s(v["u_globalKeyThreshold"]),
        # The GPU bit is the COMPLEMENT of u_globalKeyType.
        #
        # This used to be hardcoded True, justified by "that field is 0.0 in every variant of every
        # species checked, so it carries no information". THAT PREMISE IS FALSE: Pyroraptor v00 and
        # v02 both carry 1.0, and v09 carries 0.0.
        #
        # Measured 2026-08-01 against the game's own GBuffer albedo, captured unlit via the ReShade
        # add-on and decoded from sRGB. v02 (FGM 1.0) and v09 (FGM 0.0) need OPPOSITE bits, which is
        # the case that discriminates -- no constant can satisfy both, and neither can a direct
        # mapping. v09's base-side prediction lands 0.301 against a measured 0.302.
        # See preview_bridge.model_to_block for the full table.
        "keyType": not bool(_s(v["u_globalKeyType"])),
        "brightnessBase": _s(v["u_globalColourBrightnessBase"]),
        "brightnessPalette": _s(v["u_globalColourBrightnessPalette"]),
        "saturationBase": _s(v["u_globalColourSaturationBase"]),
        "saturationPalette": _s(v["u_globalColourSaturationPalette"]),
        # the GPU gets a precomputed circulant matrix, not the rotation -- rebuild it the same way
        "hueMatrixBase": list(mb.hue_matrix_from_rotation(
            _s(v["u_globalColourRotationOffsetBase"]))),
        "hueMatrixPalette": list(mb.hue_matrix_from_rotation(
            _s(v["u_globalColourRotationOffsetPalette"]))),
        "instancePaletteScale": _s(v["u_instancePaletteScale"]),
        "instancePaletteOffset": _s(v["u_instancePaletteOffset"]),
        "paletteStrength": _s(v["u_instancePaletteStrength"]),
        "gradientEnabled": enabled,
        "gradOffset": coeffs["gradOffset"],
        "gradAmplitude": coeffs["gradAmplitude"],
        "gradFreq": coeffs["gradFreq"],
        "gradPhase": coeffs["gradPhase"],
    }


def export(species, variant, sex="Female", coeffs=None, out_dir=OUT):
    os.makedirs(out_dir, exist_ok=True)
    b = block(species, variant, sex, coeffs)
    path = os.path.join(out_dir, f"{species}_{sex}_v{variant:02d}.json")
    with open(path, "w") as fh:
        json.dump(b, fh, indent=1)
    return path, b


def report(species, sex="Female"):
    """The seed and complexity of each of a species' variants."""
    print(f"{species} {sex}\n")
    for i, v in enumerate(vr.read_all_variants(species, sex)):
        seed = int(_s(v["u_globalPaletteSeed"]))
        cx = int(_s(v["u_globalPaletteMaximumComplexity"]))
        print(f"  variant {i:>2}  seed {seed:>3} complexity {cx:>2}   {'' if seed else 'no gradient'}")


def selftest():
    have = available()
    assert have, "gradient_coefficients.json is empty"
    # Baryonyx variant 0 is seed 36 complexity 2, which a capture exists for -- the demo case
    b = block("Baryonyx", 0)
    assert b["gradientEnabled"], b
    assert (b["seed"], b["complexity"]) == (36, 2), (b["seed"], b["complexity"])
    assert have[(36, 2)]["from"][1] == "baryonyx_variant_01_00.fgm", have[(36, 2)]
    assert all(b[k] == have[(36, 2)][k] for k in seed_gradient.gradient(36, 2)), b

    # a hue matrix is circulant, so its packed triple sums to 511 for ANY rotation
    for key in ("hueMatrixBase", "hueMatrixPalette"):
        assert abs(sum(b[key]) - 511) <= 2, (key, b[key])

    # every value the shader reads must be present and finite
    for k in ("keyTolerance", "keyThreshold", "brightnessBase", "saturationPalette",
              "instancePaletteScale", "paletteStrength"):
        assert math.isfinite(b[k]), (k, b[k])

    un = block("Lokiceratops", 0)                       # seed 0: the game draws no gradient
    assert un["seed"] == 0 and not un["gradientEnabled"], un

    # ---- the corrupt row must be excluded from every lookup
    assert (30, 5) not in available(), "the shifted seed-30 cx-5 row must stay quarantined"
    # `by_seed` must hand back the highest complexity held for a seed
    _bs = by_seed()
    for _seed, _row in _bs.items():
        _held = [cx for (s, cx) in available() if s == _seed]
        assert _row["complexity"] == max(_held), (_seed, _row["complexity"], sorted(_held))

    p, _ = export("Baryonyx", 0)
    assert json.load(open(p))["seed"] == 36
    print(f"selftest ok - {p}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if "--selftest" in sys.argv or not args:
        selftest()
    elif len(args) == 1:
        report(args[0])
    else:
        p, b = export(args[0], int(args[1]))
        print(f"seed {b['seed']} complexity {b['complexity']} "
              f"gradient {'on' if b['gradientEnabled'] else 'off'} -> {p}")
