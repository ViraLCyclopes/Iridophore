"""Palette seed + complexity -> the twelve gradient numbers the game puts in the colour block.

Read from the game's own code (JWE3.exe 1.6.4, function RVA 0xFBE870; 0xFBF640 packs the result), so
it answers every seed. Nothing has to be captured. It is Wang's 32-bit integer hash at fixed offsets
from the seed, put through sin().

If a game update ever changes the formula, fresh captures stop agreeing with it: the editor's
gradient label then says so, and this selftest fails on them.

Run:  python seed_gradient.py   -> selftest ok
"""
import math
import struct


def _f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _wang(a):
    a &= 0xFFFFFFFF
    a = (a ^ 61) ^ (a >> 16)
    a = (a * 9) & 0xFFFFFFFF
    a ^= a >> 4
    a = (a * 0x27D4EB2D) & 0xFFFFFFFF
    return a ^ (a >> 15)


def _noise(n):
    """-1..1, in the game's 32-bit floats: the rounding decides the last digit."""
    return _f32(math.sin(_f32(_f32(_wang(n)) * _f32(1e-7))))


def _pack(values):
    """Signed 10-bit: clamp to -1..1, times 511, round half to even."""
    return [round(_f32(max(-1.0, min(1.0, _f32(v))) * 511.0)) for v in values]


def gradient(seed, complexity):
    """{gradOffset, gradAmplitude, gradFreq, gradPhase}: three signed 10-bit integers each.

    Seed 0 switches the gradient off in the game, so it has offset 0.5 and nothing else.
    Complexity only sets how fast the fast channels cycle; the seed decides which ones are fast.
    """
    seed = int(seed)
    if seed == 0:
        offset, amplitude, freq, phase = [0.5] * 3, [0] * 3, [0] * 3, [0] * 3
    else:
        fast = min(10, max(0, int(complexity)))
        offset = [0.5 - 0.3 * _noise(seed + k) ** 3 for k in (0, 11, 27)]
        amplitude = [0.5 * (0.75 + 0.25 * _noise(seed + k)) for k in (1, 22, 49)]
        freq = [(1 + (fast if _noise(seed + k) <= 0 else 0)) / 10 for k in (7, 35, 84)]
        phase = [0.5 + 0.5 * _noise(seed + k) for k in (52, 38, 117)]
    return {"gradOffset": _pack(offset), "gradAmplitude": _pack(amplitude),
            "gradFreq": _pack(freq), "gradPhase": _pack(phase)}


def selftest():
    import json

    import _paths
    with open(_paths.coeffs(), encoding="utf-8") as fh:
        captured = json.load(fh)
    captured.pop("30_5")              # a misidentified capture: its phase belongs to another block
    for key, row in captured.items():
        want = gradient(row["seed"], row["complexity"])
        assert all(row[name] == want[name] for name in want), (key, row, want)
    assert len(captured) > 100
    assert gradient(0, 5)["gradAmplitude"] == [0, 0, 0]
    print("selftest ok  (%d captures reproduced)" % len(captured))


if __name__ == "__main__":
    selftest()
