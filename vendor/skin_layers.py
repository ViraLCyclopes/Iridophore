"""The layer settings a skin replaces.

A variant FGM carries four colour settings for each of the 16 layers, each with an enable flag.
The game uses only two of them: the remap row and the colour weight. It packs all four into one
word per skin and layer, where shader 0300 (%2004-%2151) reads 0xff as "use the layer's own value".
In RenderDoc captures of Herrerasaurus, Indoraptor and Spinosaurus (adult and juvenile), all 768
saturation bytes and all 768 contrast bytes were 0xff, although every FGM enables its own values.
Applying them anyway drew dark outlines around the scales. See docs/PALETTE.md, step 2.
"""
import xml.etree.ElementTree as ET

SETTINGS = (("u_remapIndex", "u_enableRemapIndex", "pRemapLutIndex"),
            ("u_globalColourWeight", "u_enableGlobalColourWeight", "pGlobalColouringWeight"))
# Read and saved with the skin, but never applied.
UNUSED = (("u_baseColourSaturation", "u_enableBaseColourSaturation"),
          ("u_baseColourContrast", "u_enableBaseColourContrast"))
WANTED = tuple(name for setting in SETTINGS + UNUSED for name in setting[:2])


def read_skin(path):
    """{setting name: [value]} for the per-layer settings of a variant FGM."""
    out = {}
    for info in ET.parse(path).getroot().iter("attribinfo"):
        name = info.get("name", "")
        if name.rstrip("0123456789") in WANTED:
            text = info.findtext("value").strip()
            out[name] = [float({"True": 1, "False": 0}.get(text, text))]
    return out


def apply_skin(layers, skin):
    """Copies of the layers with the skin's enabled settings in place of their own."""
    out = []
    for layer in layers:
        params = dict(layer["params"])
        for value, enable, name in SETTINGS:
            number = layer["layer_no"]
            if params and skin.get(f"{enable}{number}", [0])[0] and f"{value}{number}" in skin:
                params[name] = list(skin[f"{value}{number}"])
        out.append(dict(layer, params=params))
    return out


def changed_layers(layers, skin, other):
    """Numbers of the layers whose colours differ between two skins."""
    names = [name for _, _, name in SETTINGS]
    return [a["layer_no"] for a, b in zip(apply_skin(layers, skin), apply_skin(layers, other))
            if any(abs(a["params"][n][0] - b["params"][n][0]) > .005
                   for n in names if n in a["params"] and n in b["params"])]
