# JWE3 Variant Editor

**Get it:** green **Code ▸ Download ZIP** button, then install that zip in Blender like any add-on.
Extract it anywhere if you also want the harvesting tools.

DISCLAIMER: THIS PROJECT WAS MADE WITH THE HELP OF CLAUDE CODE. THIS IS TO GIVE EVERYONE WHO USES THIS A HEADS UP. 

## Start here

**Once:**

1. Install **[cobra-tools](https://github.com/OpenNaja/cobra-tools)** and then **this add-on** in Blender:
   *Edit ▸ Preferences ▸ Add-ons ▸ ⌄ ▸ Install from Disk…*, pick the zip, tick it. Blender 4.5 LTS and 5.2 are tested.
2. Extract the game's `SwatchLibrary.ovl` with cobra-tools. In Blender open the **JWE3 Variant Tools** add-on entry and
   choose that folder as **Swatch Library folder**. These are the scales every dinosaur shares.

**For each dinosaur:**

1. Extract its whole `.ovl` with cobra-tools into one folder.
2. *File ▸ Import* its `models.ms2` (cobra-tools).
3. *File ▸ Import ▸ **JWE3 Variant (.fgm)***, and pick a `..._variant_..fgm` from the same folder. Done.

You do not need to select a mesh, type a name or make a LayerJSON. The layers are read from the dinosaur's own folder.
Use **Rendered** view with **Cycles**. On a weaker PC, or if the model turns pink, tick **Light (colours only)** in the
import window.

| I want to… | Do this |
|---|---|
| See a variant on a model | *File ▸ Import ▸ JWE3 Variant (.fgm)* |
| See the bare skin layers, no variant | *File ▸ Import ▸ JWE3 Material Layers (.dinosaurmateriallayers)* |
| Change a variant with sliders | Press <kbd>N</kbd> in the 3D view ▸ **JWE3** ▸ **Edit with Sliders** |
| Get finished maps for Substance Painter | **Bake Layer Maps** in the same panel ([guide](docs/NORMAL_BAKING.md)). Blender's own Bake button gives wrong edges |
| Capture new palette seeds | `python Harvesting/harvest_gui.py`: guided, with backups and one-click restore |
| Understand the whole workflow | **[docs/GUIDE.md](docs/GUIDE.md)**: setup, Blender, judging colour, harvesting, troubleshooting |

### If something is wrong

| You see | Do this |
|---|---|
| Solid **black** dinosaur | Update the add-on. Versions 1.7.0 and 1.8.0 did this on Blender 4.5 |
| Solid **pink** dinosaur | Tick **Light (colours only)**, or switch the render engine to Cycles |
| "skin textures are missing" | Extract the whole `.ovl`. The female T. rex keeps them in a second one, `TyrannosaurusRexJWE.ovl`: extract both into one folder |
| Smooth skin without scales | The Swatch Library folder is not set, or is incomplete |

## The slider editor

A separate window for editing a variant `.fgm`: every colour setting on a slider, shown live on the dinosaur in Blender.
Blender on its own is enough to look at variants. You only need this window to change one.

**Edit with Sliders** in Blender opens it. It is a normal Python program, so it needs **Python 3.11** once:

```
py -3.11 -m pip install PyQt5 numpy pillow
```

The two connect by themselves, in any order. The window loads the variant that is on the model, follows the next one you
import, and its sliders change the model straight away. The label at the top right shows whether Blender is connected.
With several Blenders open, press **Edit with Sliders** in the one you want.

**The tool never opens an OVL.** It reads and writes *loose extracted* `.fgm` files only. Getting
the `.fgm` out of an OVL, and putting the edited one back in, stay your own cobra-tools steps.

```
  extract  ──►   EDIT HERE   ──►  inject
 (cobra-tools)  variant_editor  (cobra-tools)
```

You can also start it without Blender. Editing and saving work the same:

```
python variant_editor.py
python variant_editor.py "D:\Extracted\Baryonyx\Female\baryonyx_variant_01_00.fgm"
```

## Harvesting palette seeds

`python Harvesting/harvest_gui.py` walks a whole capture pass: prepare a sweep → spawn and capture
→ harvest → restore. It shows your seed coverage, and whenever your game files are modified it
shows a red banner with **Restore** one click away, in every state. Any step is reachable directly
from the action bar; disabled buttons say why in their tooltip.

**It modifies game OVL files** when you install a sweep. Every file of each target OVL family is
hashed and backed up, edits are verified on staged copies before anything is deployed, and the run is
journaled so restore puts back exactly what changed — leaving alone anything a game update changed
since. It refuses to install over an unrestored sweep or while the game is running. Steam ▸
Properties ▸ Installed Files ▸ Verify integrity is the fallback.

Harvests are shareable — export yours, merge someone else's. Pooling captures is much the fastest
way to finish the remaining seeds.

> **Why not cobra-tools' own FGM import?** It creates a **stub** material — `use_nodes = False`,
> flat 0.8 grey. It does not build the JWE3 layer stack or the palette grade, so it cannot show you
> a variant's colour. That is what this tool reproduces. Our importer is a separate menu entry; it
> does not patch or replace anything cobra-tools does.

> ⚠️ **Install the zip, not a single `.py` file.** The add-on is a folder and needs all of it.

## Editing a variant, start to finish

1. Follow [Start here](#start-here) until the variant is on your model.
2. Press **Edit with Sliders** and drag. The model follows within about a second.
3. **Save** (`Ctrl+S`) or **Save As** (`Ctrl+Shift+S`). This saves the tab you are looking at.
4. Put the `.fgm` back into the OVL with cobra-tools.

To put a variant that you opened in the window onto the model, press **Build on the model in Blender**.
Untick **Follow Blender imports** to keep the window on one file while you import others.

How saving behaves:

- **Save As always builds from the file you opened** (or the New template), even over an existing
  file: nothing from the file you overwrite leaks into the result.
- **A save never half-writes a file.** It writes a temporary copy beside the target, reloads it,
  checks that it holds your edits and that every attribute you did not edit is unchanged, and only
  then replaces the target. If anything fails, the old file is untouched and your edits stay open.
- **Unsaved work is protected.** Tabs with changes show `*`; Open, New, pattern Clear, following a
  Blender import and closing the window ask *Save / Discard / Cancel*. `Ctrl+Z` / `Ctrl+Y` undo per
  tab, and a slider drag is one undo step. Opening or viewing a file never marks it modified.

To start a variant from scratch, *File ▸ New from template* — pick any existing variant `.fgm` as
the template. **New resets every editor field to the defaults**; the template supplies only what the
editor does not expose (shader, texture references, the other ~110 attributes). Save As writes the
result. To start from an existing variant's colours, Open it instead.

## Mixing species: another dinosaur's variant on your model

Applying a **Spinosaurus** variant to a **Baryonyx** model works and is a supported use:

> **Textures follow the model. Colour follows the `.fgm`.**

Select (or name) the Baryonyx mesh and import a Spino variant: you get Baryonyx masks, textures and
UVs, graded with the Spinosaurus variant's colour block. The status message spells it out —
`[Spinosaurus colours on the Baryonyx model]`. Using the `.fgm`'s own species for the masks would
paint Spino blend-weights onto Baryonyx UVs and produce garbage.

## Which .fgm files work

Only **variant** FGMs — `<species>[_<sex>]_variant_<NN>_<NN>.fgm`, shader `DinosaurLayered_Variant`,
144 attributes. A species folder also holds files that look similar but carry **no palette
parameters at all**:

| file | shader | attrs | usable? |
|---|---|---|---|
| `..._variant_01_00.fgm` | `DinosaurLayered_Variant` | 144 | **yes** |
| `..._layer_01.fgm` | `DinosaurLayered_Layer` | 13 | no |
| `..._pattern_01_00.fgm` | — | — | no |
| `<species>.fgm` | `DinosaurLayered_Layered_Opaque` | 29 | no |

Opening one of the others raises a clear error naming the shader. (It used to load as seed-0
defaults, which looked like "the importer stopped updating".)

**A variant can also be genuinely neutral.** `spinosaurus_female_variant_01_01.fgm` really does
carry seed 0, all brightness/saturation 1.0 and paletteScale 0.0 — it is *meant* to look like the
plain base texture. That is data, not a failure.

## Palette seeds — shared, and growing

The measured-vs-missing split above is a **data** limit, not a code one, and it improves every time
anyone captures a seed. Check your coverage:

```
python coeff_store.py --status        ->  palette coverage: 48/256 seeds harvested
```

Someone sent you seeds? One command, and the open editor picks them up with no restart:

```
python coeff_store.py --merge their_seeds.json
```

Your seeds live in your own folder (`%LOCALAPPDATA%\JWE3VariantTools\`), so updating or reinstalling
the tool never loses them, and your rows override the bundled ones.

**→ [Harvesting/README.md](Harvesting/README.md)** — installing RenderDoc, how the coefficients are
recovered from a capture, a step-by-step harvest (including which dinosaurs to spawn), how to share
yours back, and how to test all of it yourself.

## Accuracy of the preview

| | preview |
|---|---|
| **Grade** (brightness, saturation, hue rotation, key colour, palette scale/offset/strength) | computed from the FGM |
| **Gradient** — the badge next to the Build button says which case you are in: | |
| `gradient: measured` (green) | coefficients captured at this exact seed **and** complexity |
| `gradient: reconstructed` (amber) | seed captured at another complexity; frequencies rebuilt. `(uncertain)` when only complexity 0 was captured, which cannot show which channels become fast |
| `gradient: missing` (amber) | seed never captured — flat gradient |
| `gradient: invalid data` (red) | rows exist but fail validation and are not used |
| `gradient: disputed` (red) | contradictory captures are quarantined — see `python coeff_review.py` |

"Measured" describes the **coefficients only**. Masks, lighting and shader terms that have not been
measured can still make the preview differ from the game, so compare equivalent albedo views before
calling a preview game-accurate.

The **Preview target** box shows what the next Build will use: the Blender object and the species
it resolved (and whether that came from the mesh name or the Species box), where the **masks** come
from, the **Skin layers**, and the cosmetic **Skin**. A texture folder is only used for the species
whose masks it holds, and a skin is never applied to a different species — it is cleared, with a
message, and **Clear skin** removes it by hand.

**In-game colour is always correct regardless of the badge** — the approximation is a limitation of
the *preview*, not of the file you save. The exact-seed set grows on its own as
`../gradient_coefficients.json` accumulates more harvested seeds; nothing here needs updating when
it does.

## What is editable

Seed, complexity, key colour (+ threshold, tolerance), brightness base/palette, saturation
base/palette, hue rotation base/palette, palette scale/offset/strength, and the 16 per-layer colour
weights (collapsible section at the bottom).

Per-layer **saturation** and **contrast** are *not* here: `pDiffuseSaturation`/`pDiffuseContrast`
live in the per-layer FGMs (`<species>_layer_NN.fgm`), a different file. The model carries the
fields for forward compatibility, but v1 does not read or write them.

Slider ranges are defaults taken from a survey of 40 shipped variant FGMs, not hard limits — a file
whose value sits outside a range widens that slider instead of being clamped, so opening and saving
a variant never alters a value you did not touch.

### Layer and swatch material FGMs

Scale libraries are configured as an ordered list in `setup_gui.py`. Add the extracted base-game
SwatchLibrary and each custom library folder containing its swatch `.fgm` files and array-slice
PNGs. The first matching FGM name wins. Exports retain the selected library folder and the exact
texture dependency names from that FGM, so a custom library can use its own array filenames.

The **Material FGMs** tab opens both `<species>_layer_NN.fgm`
(`DinosaurLayered_Layer`) and shared scale/swatch FGMs
(`DinosaurLayered_Swatch_Opaque`). It exposes every attribute and each texture
array index, including fields the preview does not yet render. Each row is marked
confirmed, inferred, or unresolved; unresolved values are preserved during save.

Height scale, height offset, height-blend A/B, UV tile/offset/rotation, remap row,
diffuse saturation/contrast, and global colouring weight are mapped. Shader IR confirms
that projection `0` uses mesh UVs while `1` enters a three-axis position/normal projection
path. The Blender preview follows both.

## What a dinosaur's folder needs

Extract the whole `.ovl` into **one folder** and all of this is there:

| file(s) | what it is |
|---|---|
| `models.ms2` | the mesh you import into Blender |
| `<species>[_<sex>]_variant_NN_NN.fgm` | the variants: the colours you edit |
| `*.dinosaurmateriallayers` | which scales and settings each of the 16 skin layers uses |
| `<species>[_<sex>]_layer_NN.fgm` | the settings of those layers |
| `*.playered_blendweights_[NN]_*.png` | where each layer goes on the body |
| `*.pbase*texture*.png` | base colour, normal and AO |

If something is missing, the import says which file and where to get it.

**Where things are looked for.** Textures come from the folder the model was imported from, then the `.fgm`'s folder, then
the Textures setting. The skin layers come from the dinosaur's own `.dinosaurmateriallayers`. Only without one is a
ready-made LayerJSON used, and after that the installed game. See [docs/LAYERJSON.md](docs/LAYERJSON.md).

Editing and saving work for **any** species — only the preview needs these.

## Keeping track in Blender

Each import stamps the material so you can tell what you're looking at:

- the grade node's label becomes `baryonyx_variant_01_05.fgm   seed 35/1`, plus
  `(NO COEFFS - base grade only)` when the seed isn't harvested;
- the material carries custom properties `jwe3_variant_fgm`, `jwe3_variant_path`, `jwe3_seed`,
  `jwe3_complexity`, `jwe3_gradient` — visible under Material Properties ▸ Custom Properties, and
  they survive saving the `.blend`.

## Files

| file | what it is |
|---|---|
| `variant_editor.py` | the app — run this |
| `editor_ui.py` | the PyQt5 window (sliders, colour picker, badges) |
| `variant_model.py` | the plain-data variant model |
| `fgm_io.py` | loose `.fgm` load/save via cobra-tools `FgmHeader` |
| `preview_bridge.py` | socket client + model → palette-block conversion |
| `blender_listener.py` | the Blender side: the import entries, the panel and the link to the slider editor |
| `light_maps.py` | light mode: bakes and reuses the small layer map that shows skins without the full layers |
| `preview_assets.py` | where a species' masks/LayerJSON live; shared by the app and the add-on (imports neither PyQt5 nor bpy) |
| `palette_preview.py` | predicts a variant's colours in pure Python — drives the live Palette strip, no Blender |
| `coeff_store.py` | the layered seed table (bundled + your own captures); `--status` / `--merge` / `--export` |
| `theme.py` | Qt theme ported from SpeciesGenerator's `app.css` |
| `Harvesting/` | the seed-harvesting toolchain and its guide — see [Harvesting/README.md](Harvesting/README.md) |
| `fgm_probe.py` | the reference probe proving the `.fgm` read/write calls |

## Tests

No pytest. Every module has a `selftest()`:

```
python variant_model.py
python fgm_io.py
python preview_bridge.py
python fgm_probe.py
set QT_QPA_PLATFORM=offscreen && python editor_ui.py
set QT_QPA_PLATFORM=offscreen && python variant_editor.py --selftest
```

Each prints `selftest ok` (`fgm_probe.py` prints `probe ok`). `blender_listener.py` has no
selftest — it needs a running Blender; `python blender_listener.py` only confirms it imports
cleanly outside Blender, and its docstring documents the manual test.

`python -m unittest test_preview` covers the import rules and the editor following Blender. The Blender side itself is
checked by the scripts in `diagnostics/`, which run inside Blender.
