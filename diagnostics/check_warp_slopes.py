"""A species whose layers use a warp texture must bake.

Run: blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P diagnostics/check_warp_slopes.py -- <species folder>

Cycles does not reliably set the derivative of a texture that reaches OSL through a node link.
Dx() of the warped position then returned zero in one session and garbage in the next, with the
same files, and Deinosuchus and T. rex failed with "Invalid tangent normals". The bake only
fails while the garbage is there, so the generated shader is checked too.
"""
import os
import re
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(root), str(root / 'vendor')]
import jwe3_config
tools = str(jwe3_config.get('cobra_tools', required=True))
os.environ['JWE3_COBRA_TOOLS'] = tools
sys.path.insert(0, tools)
import bake_layers
import blender_layer_nodes as nodes

sources = []
real = nodes._osl_height_normal_source


def record(*args, **kwargs):
    sources.append(real(*args, **kwargs))
    return sources[-1]


nodes._osl_height_normal_source = record
failure = None
with tempfile.TemporaryDirectory() as temp:
    try:
        bake_layers.run(Path(sys.argv[-1]), Path(temp) / 'warp.png', 256, False, False)
    except ValueError as exc:
        failure = exc

source, = sources
tainted = {'WarpOffset'}
for name, value in re.findall(r"\b(?:vector|float) (\w+) = ([^;{]+);", source):
    if name not in ('warp_dx', 'warp_dy') and any(re.search(rf"\b{t}\b", value) for t in tainted):
        tainted.add(name)
assert 'warp3' in tainted, "the shader no longer has a warp to check"
bad = [call for call in re.findall(r"D[xy]\(((?:[^()]|\([^()]*\))*)\)", source)
       if any(re.search(rf"\b{t}\b", call) for t in tainted)]
print("tainted derivatives:", len(bad), "| bake:", failure or "ok")
assert not bad, "differentiates the warp texture: " + ", ".join(sorted(set(bad))[:4])
assert failure is None, failure
print("check_warp_slopes ok")
