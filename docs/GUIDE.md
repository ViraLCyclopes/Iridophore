# JWE3 Variant Tools — working guide

The README says what the tools *are*. This says how to actually run a job with them, and — more
usefully — how each one fails **silently**, because almost every mistake here renders something
plausible rather than throwing an error.

Companion docs: [`SLIDERS.md`](SLIDERS.md) for what each colour parameter does,
[`../Harvesting/README.md`](../Harvesting/README.md) for capture mechanics.

---

## 0. The one rule

> **Blender runs the INSTALLED add-on, not your source tree.**

Editing files under `VariantEditor/` changes nothing until you rebuild, reinstall and **restart**.
`importlib.reload` re-reads a module's *existing* path and ignores `sys.path`, so it will not save
you. If a fix "doesn't work", check this first:

```python
import blender_parts; print(blender_parts.__file__)
```

If that prints a path under `AppData\Roaming\Blender Foundation\...\addons\VariantEditor\`, you are
running the installed copy — which is correct, and means your edit is not in it yet.

---

## 1. One-time setup

```bat
python setup_gui.py
```

Writes `%LOCALAPPDATA%\JWE3VariantTools\jwe3_variant_tools.json`, which **every** tool reads
(add-on, desktop editor, harvesting scripts) so they always agree on which install is being modded.

| key | what it points at | notes |
|---|---|---|
| `game_dir` | `...\Jurassic World Evolution 3\Win64\ovldata` | auto-detected via Steam registry + `libraryfolders.vdf` |
| `cobra_tools` | your cobra-tools checkout | auto-detected from the installed Blender add-on |
| `swatch_dir` | `SwatchLibrary` folder | **multi**: several paths joined by `;` |
| `fur_library` | `DinosaurFur` folder | **multi**; also auto-found by walking up from the species folder |
| `textures_dir` | one extracted textures folder | set from the editor's Textures row |
| `captures_dir` | your RenderDoc capture folder | defaults to `%TEMP%\RenderDoc` |

Precedence is **env var → config file → auto-detect**, so you can override any key for one run
without editing the file.

> Run-time state (sweep manifests, OVL backups, your harvested coefficients) lives in that same
> config folder and **never inside the install** — an update to the install would otherwise delete
> the sweep manifest, which is the only record of which OVLs you modified and where the backups went.

---

## 2. Build and install the add-on

```bat
python build_addon.py --selftest     # validate first; refuses to package game assets
python build_addon.py                # -> VariantEditor.zip, beside the VariantEditor folder
```

Then in Blender: **Edit ▸ Preferences ▸ Add-ons ▸ ▾ ▸ Install from Disk…**, pick the zip, and
**restart Blender**.

Rebuild after *any* source change. The selftest is not optional cover — it is what stops game
assets (`SwatchLibrary/`, `Textures/`) being packaged or committed.

---

## 3. Putting a variant on a model in Blender

**Step 1 — import the model.** Use cobra-tools to import the species `.ms2`. This is not something
the Variant Tools do; they colour a model that is already in the scene.

**Step 2 — grade every part.** Sidebar (press <kbd>N</kbd>) ▸ **JWE3** tab ▸ **JWE3 Variants**:

| field | meaning |
|---|---|
| Species Dir | the extracted species folder, e.g. `…\Pyroraptor\Female` |
| Variant Index | cosmetic slot, `0` = variant 00 |
| Seed Override | optional; substitute a harvested seed (see below) |
| **Apply to All Parts** | runs `variant_parts.apply_variant_all` |

**Point Species Dir at the folder holding the `*_variantset_01.dinosaurmaterialvariants` manifest.**
A pristine extraction often does *not* have one, and without it parts cannot be discovered.

**Read the report.** Success looks like `4 graded, 0 skipped`. **A skipped part is never cosmetic** —
`fur_shell` and `fur_fin` sit over the body and occlude it almost completely, so one ungraded part
means you are looking at a raw base texture and every colour judgement you make is wrong. The
operator raises a WARNING rather than reporting success when anything is skipped; believe it.

### Light mode: just the colours

For looking at skins and swapping between them, tick **Light (colours only)**. It is on the right of the *File ▸ Import ▸
JWE3 Variant (.fgm)* window and in the **JWE3** panel, and it stays as you set it.

- It works in Material Preview with Blender's default OpenGL backend. You do not need Cycles, Vulkan or a strong GPU.
- The first skin of a body takes a few seconds, longer on a slow PC, while a small layer map is baked. Other skins reuse it.
  A skin that changes the layers gets its own map the first time.
- The palette, sliders and patterns stay live. Fur and fins follow the body. Feathers are imported on their own as before.
- The fine scale bumps are left out. Untick it, or use **Bake Layer Maps**, to see those.

The maps are kept in `%LOCALAPPDATA%\JWE3VariantTools\light_maps`. You can delete that folder at any time.

### The quick way: one import

**File ▸ Import ▸ JWE3 Variant (.fgm)** builds and grades in one step. It finds the body mesh itself. With several
dinosaurs in the scene, click the one you want first. The skin's fur, fins and shells follow
(the message ends `[re-mirrored fur_fin, fur_shell]`).

**File ▸ Import ▸ JWE3 Material Layers (.dinosaurmateriallayers)** does the same for the bare 16 layers, before any variant
colours them.

Both read the layers from the dinosaur's own folder, so there is no LayerJSON to make.

Up to 1.8.1 the skin of many dinosaurs landed on the hidden airlift straps after a plain `.ms2` import, and the body did not
change. 1.9.0 always picks the body.

> If you rebuild the body by another route, run **Apply to All Parts** afterwards. Fur shells and fins hold copies of the
> body's layers, and a severed copy shows the raw base texture.

### Patterns

* **File ▸ Import ▸ JWE3 Pattern (.fgm)** — applies a pattern; re-applying replaces rather than
  stacks. Watch for `NO INDEX MAP FOUND` in the message: without the species' index map the whole
  mesh reads one LUT entry, i.e. a flat tint.
* **File ▸ Import ▸ JWE3 Patterns — Reload from disk** — re-reads every recorded pattern after you
  edit an FGM in cobra-tools. The LUT is baked at import, so editing the file alone does not move
  the preview.
* **File ▸ Export ▸ JWE3 Pattern → .fgm** — writes edited ramp stops back. Verified bit-identical
  and idempotent on real patterns.

**Do not judge a pattern by eye.** Most of a species' body maps to zero pattern opacity by design,
so a *correct* pattern changes very little at a glance. Diff two renders instead.

### Seeds that have no coefficients

An unharvested seed has no measured gradient and grades **flat** — which looks exactly like a wiring
fault. Use **Seed Override** to substitute a harvested seed at the same complexity and confirm the
palette is alive.

A substituted material is **not** what the game renders. Both seeds are recorded (`jwe3_seed` = what
was drawn, `jwe3_fgm_seed` = what the file says) so a substituted preview can never be mistaken for
a faithful one. Undo it before comparing to the game.

---

## 4. Judging colour honestly

This is where most time gets lost. Four rules, each learned by getting it wrong:

1. **View transform must be `Standard`**, not AgX or Filmic.
2. **Compare flat albedo, not a beauty render.** `blender_layer_nodes.preview_albedo(mat)` routes the
   final albedo to the surface as pure emission — no lights, no AO, no tone map. It is the only
   honest comparison against a game capture.
3. **Render to OpenEXR, not PNG.** PNG is sRGB-encoded; reading those values as linear is the single
   most repeated mistake in this project's history. If you must use PNG, convert back to linear
   before quoting a number.
4. **Use the `JWE3_OrthoSide` camera** and hide non-LOD0 meshes. LODs are coincident geometry and
   will fight; the airlift straps occlude.

For `fur_shell`/`fur_fin` there is no top-level Principled — it lives inside cobra's `MainShader`
group. Tap `MainShader.Base Colour` for a flat-albedo bypass, which sits pre-AO and so matches where
the body and feathers are tapped.

> **A saved `.blend` keeps the OLD maths.** Materials are data: fixing the code does not change a
> material that was already built. `apply_variant_all` re-applies the *grade* but never rebuilds the
> feathers *albedo chain*, so an overlay-term fix cannot reach an existing scene. Rebuild first:
> ```python
> blender_feather_nodes.build_feathers(obj, "<species>_feathers.fgm",
>                                      part_manifest.fur_library_dirs(species_dir),
>                                      mat_name="JWE3_Feathers_<Sex>")   # returns (mat, report)
> ```
> then **Apply to All Parts**. This cost a full measurement cycle once; it will again.

---

## 5. The slider editor, and how it talks to Blender

Blender alone shows variants. The slider editor is a second window for **changing** one. Open it with
**Edit with Sliders** in Blender's JWE3 panel, or by itself:

```bat
python variant_editor.py
python variant_editor.py "…\pyroraptor_variant_01_00.fgm"
```

It needs Python 3.11 with `py -3.11 -m pip install PyQt5 numpy pillow`. It reads and writes **loose extracted `.fgm` files
only**, never an OVL. Parameter meanings are in [`SLIDERS.md`](SLIDERS.md).

**The link.** The add-on listens on this PC only, and the editor sends it your slider values. That is all that goes across:

| You do | What happens |
|---|---|
| Open either one first | They find each other within a few seconds. Closing or restarting Blender is fine too |
| Import a variant in Blender | The editor opens that file, and its sliders change that model |
| Open the editor after importing | It loads the variant that is already on the model |
| Open a file in the editor | Nothing changes in Blender until you press **Build on the model in Blender** |
| Drag a slider | Only that dinosaur changes, with its fur and fins |
| Have several Blenders open | Each has its own link. **Edit with Sliders** uses the Blender you pressed it in. An editor started by itself uses the first one opened |

**Saving.** `Ctrl+S` / `Ctrl+Shift+S` act on the active tab. Save As always builds from the file
you opened, never from the file you are overwriting. Every save goes to a temporary file first, is
reloaded and checked (your edits present, everything else unchanged), and only then replaces the
target — a failed save leaves the old file and your unsaved edits exactly as they were.

**Unsaved work.** A modified tab shows `*`. Open, New, pattern Clear, a followed Blender import and
closing the window ask *Save / Discard / Cancel* for each tab with changes; Cancel (or a save that
fails) stops the whole operation. Undo/redo is per tab; a slider drag is one step.

**Preview target.** The box above the sliders shows the mesh, its species, where the masks and
skin layers come from, and the skin. If the masks you point at belong to another species, Build
refuses and says so, instead of painting the wrong masks. Edits only re-grade the material while
the object named in the window is the one that has the skin; change the object and press Build.

---

## 6. Harvesting palette seeds

**Harvesting rewrites game OVLs.** A dinosaur OVL is a *family* — the `.ovl`, a hashed `.aux` and its
`.ovs.*` streams — and an install treats it as one: every file is hashed and backed up, the edits
are made on **staged copies** and re-read, and only verified families are deployed, with a journal
recording each step. Restore puts back exactly what the sweep changed and **leaves alone anything
changed since** (a game update, another mod), reporting it instead. If the game misbehaves, Steam ▸
Properties ▸ Installed Files ▸ Verify integrity restores it.

### The guided way

```bat
python Harvesting/harvest_gui.py
```

One window that walks the whole pass: prepare a sweep → spawn and capture → harvest → restore. It
shows your coverage, and whenever your game files are modified it shows a **red banner with Restore
one click away** — in every state, so you cannot lose track of it. It also warns if you try to close
with the game still modified.

Refusals are built in to the install itself, so the command line enforces them too:

* **it will not install while an earlier sweep is still installed** (or was interrupted) — doing so
  would back up *modified* files as if they were the originals and destroy the restore path;
* **it will not install or restore while the game is running**;
* **it will not deploy a file that changed after it was planned.**

Jobs run in the background: output streams into the log, only one runs at a time, and **Cancel**
stops a scan (nothing is committed, the captures stay pending) or an install (only *before* any game
file is replaced — once deployment starts it finishes). A restore is never cancelled halfway.

Any step is reachable directly from the **Go to** bar — the card only says what's recommended next.
A disabled button explains itself in its tooltip.

**Every capture has its own record.** Harvest scans the captures that are *pending* — never
scanned, changed since, or whose scan failed or was cancelled — and skips completed ones. A capture
you take while another scan runs stays pending. Captures scanned by an older scanner version,
fingerprint table or sweep association are listed as *outdated*; their results are kept, and
`python harvest_blocks.py --rescan` rescans them deliberately. Each capture's result is printed:
how many coefficients were new, already held, disputed or ambiguous — and a capture that recovered
nothing says so and why.

**Harvest one…** scans a single `.rdc` and records a result for that capture only.

**On first use, captures with no record are pending**, because nothing says they were scanned.
If you used an older version of the tool, captures older than its "last harvested" marker are shown
as outdated instead of being queued again.

**Review conflicts** lists quarantined seeds with the evidence for each and checks the tables for
contradictions nobody has flagged. Deciding a dispute is deliberate and needs a reason:
`python ..\coeff_review.py --show SEED`, then `--resolve SEED --accept N[,N] --reason "why"`.

Harvests are shareable: export yours and merge someone else's, which is much the fastest way to
finish the remaining seeds.

### Doing it by hand

The GUI runs these; they remain authoritative and work exactly as before.

```bat
python gen_seedsweep_v2.py --selftest        # validate the plan, touch no game file
python gen_seedsweep_v2.py --plan-only       # every target and every file it would touch
python gen_seedsweep_v2.py --seeds 0-255     # stage the next batch (as many as hosts allow)
python gen_seedsweep_v2.py --with-females    # ...also each Male host's Female OVL, same run
python spawn_list.py                         # what to spawn in-game
                                             # ... capture with RenderDoc ...
python harvest_blocks.py                     # scan pending captures -> your coefficient table
python audit_captures.py                     # what a capture actually contained
python restore_seedsweep_all.py --apply      # put the game back
```

The sweep journal (`sweep_journal.json` in your config folder's `harvesting\`) is the record of
which files an install replaced and what they held. Do not delete it before restoring.

`restore_seedsweep_all.py` restores the journaled run first, then any **legacy** backups made by
older versions, which saved only the `.ovl`. For those it states that the `.aux`/`.ovs` companions
cannot be restored, and it **skips** any file modified well after that sweep ran — that is a game
update, and copying the old backup over it would downgrade the file. Verify with Steam afterwards.

### You need seeds, not (seed, complexity) pairs

`gradFreq` is **solved analytically** and needs no harvesting:

```
gradFreq[ch] = 51                                         if mask[ch] == 0
             = min(511, round(511 * (complexity + 1)/10)) if mask[ch] == 1
```

`mask` is a 3-bit **seed-only** value, constant across complexity. Verified against every harvested
row: 0 of 438 values off-model, 0 mask conflicts across the 25 seeds held at multiple complexities.
(`511/10 = 51.1` is the same constant as the gradient's `T_DIVISOR`. Beware `51*(c+1)` — it agrees up
to complexity 3 then drifts one low: 255 vs **256**, 306 vs **307**, 459 vs **460**.)

`gradOffset` / `gradAmplitude` / `gradPhase` are seed-only too. So **one capture of a seed at any
complexity ≥ 1 gives you everything about that seed.** Sweep at complexity ≥ 1 — at complexity 0 both
branches equal 51 and the mask is unreadable.

Do **not** try to derive offset/amplitude/phase from the seed. ~10k hash/PRNG combinations were
tested; best result was 3/48, versus chance.

---

## 7. When something looks wrong

| Symptom | Almost always |
|---|---|
| Animal renders **red / raw texture** | `fur_shell`/`fur_fin` mirrors severed — run **Apply to All Parts** |
| Mesh renders **flat white** | two grade groups stacked; unsplice before re-applying |
| Mesh renders **flat 0.5 grey** | a grade node left unnamed, severing the albedo chain |
| Whole animal **flat purple** | a missing normal map wired as `(0,0,0)` — not a direction |
| Head **blotchy**, eye/teeth repainted | layer masks disconnected; check `dead_group_nodes(mat, recurse=True)` |
| Hard, stepped **edges between scale types** in a baked normal map | Blender's own Bake button was used — use **Bake Layer Maps** |
| Palette looks **flat / no gradient** | unharvested seed — try Seed Override |
| Pattern seems to **do nothing** | correct, mostly — diff renders instead of eyeballing |
| Fix **didn't take** | you edited source without rebuild + reinstall + **restart** |
| Everything looks **too dark/bright** | beauty render, not flat albedo; or PNG read as linear |

Two health checks worth knowing:

```python
blender_parts.verify_surface_chain(mat)          # raises with the exact broken nodes named
blender_parts.dead_group_nodes(mat, recurse=True)  # [] is healthy; recurse matters
```

The recursive form matters: a dead group *nested* inside a layer group leaves the material's own
tree looking perfectly healthy while the masks quietly do nothing.

---

## 8. Known rough edges

* `part_manifest.selftest` is pinned to **Psittacosaurus**, which may not be in your extraction; it
  raises `SystemExit` with a "set `JWE3_DINO_ROOTS`" message.
* Several selftests raise `SystemExit` as a friendly CLI message. That is fine from a terminal but
  **fatal inside Blender** — run them headless:
  ```bat
  blender --background --factory-startup --addons VariantEditor --python your_script.py
  ```
* `build_feathers` returns `(mat, report)`, not the material its docstring promises.
* Check `species_dirs` in your config if textures resolve oddly — a wrong species→folder mapping
  there resolves the wrong textures silently.

---

## 9. Status of the colour model

Verified against the game's own unlit GBuffer albedo (Pyroraptor v00):

| region | ours / game |
|---|---|
| feather coverts | **1.01 / 1.06 / 1.06** |
| neck skin (with pattern) | 1.01 / 0.95 / 0.70 |
| thigh skin | 0.89 / 0.63 / 0.63 |
| wing fan | 0.60 / 0.50 / 0.44 — **still short** |

The wing fan remains ~2x dark and hue-shifted; the pattern has been ruled out as the cause. Since
the coverts match exactly on the *same material and shader*, the difference is regional — which card
atlas region / UV1 the fan samples — not the colour maths.

**Treat in-game behaviour of anything you generate as unproven until you have seen it in the game.**
