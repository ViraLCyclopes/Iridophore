# LayerJSON

**You normally never need this page.** Since 1.9.0 the add-on and the editor read the 16 skin layers straight from the
dinosaur's own `.dinosaurmateriallayers` file, in the folder you extracted. A LayerJSON is the same list as a separate file.
It belongs to the skin that Blender builds, not to the link between Blender and the editor. It is only used for a dinosaur
whose folder has no `.dinosaurmateriallayers`, or when you pick one yourself under **LayerJSON (advanced)** in the editor.

The rest explains what goes wrong when neither is there.

## The symptom

In the editor's live diffuse preview, parts that should never be recoloured — **mouth flesh,
tongue, teeth, beak, claws, horns** — get graded along with everything else. In game they stay
their own colour no matter which variant you pick.

## Why it happens

The grade is gated per pixel by a value called **`colourWeight`**:

    out = lerp(albedo, gradedColour, colourWeight)

and that weight is a **product of two numbers**:

| term | comes from | what it does |
|---|---|---|
| swatch `pGlobalColouringWeight` | the shared SwatchLibrary | a **hard veto** — `Swatch_Bone`, `Swatch_Nail` and `Swatch_Mouth_Flesh` are **0** |
| variant `layerColourWeights[i]` | the variant FGM | the per-layer amount you actually author |

The editor builds that per-pixel map from a **LayerJSON** file for the species — one JSON per
species holding its 16 resolved layers, each carrying its `swatch_colour_weight`.

**If the LayerJSON is missing, the preview does not error.** It falls back to a flat
`colourWeight = 1.0`, which grades every texel — so the veto never applies and the mouth gets
painted. The preview still looks authoritative, which is what makes this worth knowing about.

Only a handful of LayerJSONs ship. A species without one, and without its `.dinosaurmateriallayers`, shows this.

## Fix: generate the file

Extract the dinosaur's whole `.ovl` into one folder and open the variant from there. Then there is nothing to generate.

To make one by hand, give the exporter the extracted folder. **LayerJSON (advanced) ▸ Generate LayerJSON from folder** in the editor does the same:

    cd "...\Variant Research\VariantEditor\vendor"
    python export_layers.py "D:\path\to\Spinosaurus_Juvenile"

The folder needs the `.dinosaurmateriallayers` file and the layer `.fgm` files. This also works for hybrids, mods,
males, juveniles and species without a sex.

**The species and sex come from the game's own file name**, not from what you called the folder.
`spinosaurus_juvenile_layers.dinosaurmateriallayers` gives Spinosaurus, Juvenile in any folder. If the file names no
sex, a folder called `Juvenile`, `Male`, `Spinosaurus_Male` and so on supplies it, and otherwise it is Female.

Before 1.8.1 only a folder called exactly `Juvenile` counted, so `Spinosaurus_Juvenile` made
`Spinosaurus_Juvenile_Female.json`. Those files do no harm. You can delete them.

The file goes in your LayerJSON folder. `python export_layers.py Herrerasaurus` still reads the Female from the
installed game, for species whose OVL holds its layers.

## Check it worked

1. Open the new `LayerJSON/<Species>_Female.json`. It should have **16 layers**, every one carrying
   `swatch_colour_weight`, and at least one entry at **0.0** (normally `Swatch_Mouth_Flesh`).
   If the field is absent the preview silently reverts to grading everything.
2. Restart the editor, reselect the species, and the mouth flesh should stop being painted.

## Two ways it still comes up empty — both silent

* **Species name mismatch.** The fallback matches on the name in the editor's species box,
  lowercased. `Deathclaw_Female.json` matches a box reading `Deathclaw`; it does **not** match
  `Deathclaw Hybrid`.
* **Missing blend-weight masks.** Even with the JSON present, the map is accumulated from the
  species' `..._[NN]_C.png` masks. If those cannot be resolved the map is `None` and you are back
  to a flat 1.0 — *same symptom, different cause*. So if the mouth is still painted after
  regenerating, look at the masks, not the JSON.

## Known caveat: the eyes

The veto set is Bone / Nail / Mouth_Flesh, and the shipped LayerJSONs carry exactly **one**
zero-weight swatch each. Mouth flesh, teeth and claws are fully explained by the above. **Eyes may
still be recoloured after regenerating**, because no eye swatch appears in that list — if so, that
is a separate issue, not a missing LayerJSON, and worth reporting as such.
