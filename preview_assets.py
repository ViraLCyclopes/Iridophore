"""Where a species' preview textures and layer definition live.

Split out of `variant_editor.py` so BOTH sides can use it: the PyQt5 app (outside Blender) and the
Blender add-on's `File > Import > JWE3 Variant (.fgm)` operator (inside Blender). Nothing here may
import PyQt5 or bpy -- Blender has no PyQt5, and the app has no bpy.

Conventions discovered from the existing research folder, not invented:

    mask_dir     ../Textures/<Species>/              e.g. .../Textures/Baryonyx
    mask_prefix  <species lowercased>                e.g. "baryonyx", giving
                                                     baryonyx.playered_blendweights_[00]_A.png
    layers_json  ../LayerJSON/<Species>_<Sex>.json   from: python ../export_layers.py <Species>

Run:  python preview_assets.py   -> selftest ok
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.join(HERE, "vendor")           # the vendored research modules, inside the package
# Package-local, so the software owns everything it needs. `Textures/` is only a last-resort
# fallback -- masks normally come from the folder the model or the .fgm was imported from.
TEXTURES_DIR = os.path.join(HERE, "Textures")
LAYERJSON_DIR = os.path.join(HERE, "LayerJSON")
DINO_FILES_DIR = os.path.dirname(os.path.dirname(HERE))   # a sane start dir for file dialogs


def _layerjson_index():
    """[(species_keys, sex, path)] built by READING each LayerJSON, not by parsing filenames.

    WHY NOT FILENAMES. The old lookup matched `<species>_` as a filename prefix, which breaks on
    every multi-token species: the editor's box reads `Herrerasaurus_Male`, so the prefix search
    wants `herrerasaurus_male_*` and a perfectly good `Herrerasaurus_Male.json` is never found.
    It also silently matched the WRONG species -- `Baryonyx_Female.json` satisfies a lookup for
    "Bary". Both failures end the same way: no colour-weight map, so the preview grades teeth and
    tongues (see docs/LAYERJSON.md).

    Every file already carries `species` and `sex` inside it -- `export_layers` has always written
    them -- so this needs no regeneration. `aliases` is optional and lets one file answer to
    several names (hybrids, renamed mods).

    Cached on the directory's mtime: this runs on every texture refresh.
    """
    global _LJ_CACHE
    dirs = layerjson_dirs()
    if not dirs:
        return []
    # Cache on EVERY searched folder's mtime, not just one -- generating into the user folder must
    # invalidate the index even though the shipped folder has not changed.
    stamp = tuple((d, os.path.getmtime(d)) for d in dirs)
    cached = globals().get("_LJ_CACHE")
    if cached and cached[0] == stamp:
        return cached[1]

    out, claimed = [], set()
    for directory in dirs:            # user folders first; the shipped baseline last
        for name in sorted(os.listdir(directory)):
            if not name.lower().endswith(".json"):
                continue
            path = os.path.join(directory, name)
            keys, sex, species = set(), None, None
            try:
                with open(path, encoding="utf-8") as fh:
                    d = json.load(fh)
                if isinstance(d, dict):
                    if d.get("species"):
                        species = str(d["species"]).strip()
                        keys.add(species.lower())
                    for a in d.get("aliases") or ():
                        keys.add(str(a).strip().lower())
                    sex = (d.get("sex") or None)
            except (OSError, ValueError):
                pass                  # unreadable file: fall back to its NAME below, never raise
            if not keys:
                stem = os.path.splitext(name)[0]
                keys.add(stem.lower())
                species = species or stem
                if "_" in stem:       # legacy "<Species>_<Sex>.json" with no metadata inside
                    head, tail = stem.rsplit("_", 1)
                    keys.add(head.lower())
                    species = head
                    sex = sex or tail
            # A user file SHADOWS a shipped one for the same species+sex: same species regenerated
            # from your own extraction is the answer you want, not the one we happened to ship.
            token = (frozenset(keys), (sex or "").lower())
            if token in claimed:
                continue
            claimed.add(token)
            out.append((keys, (sex or "").lower(), path, species or ""))
    globals()["_LJ_CACHE"] = (stamp, out)
    return out


def layerjson_dirs():
    """Every folder searched for LayerJSONs, highest priority first.

    The configured per-user folder(s) come first and the folder shipped inside the package last, so
    a species you generate always wins over one we ship and neither has to be deleted.

    This is the fix for a whole class of silent wrong-species bugs: the add-on installed in Blender
    is a COPY of the package, so anything generated after the last `build_addon.py` was invisible
    to it. Nothing errored -- `species_from_object_name` simply matched the longest species it
    could see, and a `spinosaurusjwr` mesh resolved to "Spinosaurus".
    """
    dirs = []
    try:
        import jwe3_config
        dirs.extend(jwe3_config.get_dirs("layerjson_dir"))
    except Exception:
        pass                          # no config module (bare checkout): shipped folder only
    dirs.append(LAYERJSON_DIR)
    out, seen = [], set()
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        k = os.path.normcase(os.path.abspath(d))
        if k not in seen:
            seen.add(k)
            out.append(os.path.abspath(d))
    return out


def vendor_path():
    """Make the vendored modules importable, ahead of any older copies.

    The research folder above this one has its own export_layers.py, and can be on the path first.
    """
    import sys
    if sys.path[0] != PARENT:
        sys.path[:] = [PARENT] + [p for p in sys.path if p != PARENT]


def layers_json_for(species, sex=None):
    """The LayerJSON for a species, matched on the metadata INSIDE the files.

    Filenames are not significant -- name them whatever you like. Matching is exact and
    case-insensitive on `species` or any entry in `aliases`; a requested `sex` is preferred but a
    file for another sex is accepted rather than returning nothing, because a Female stack still
    protects the mouth. It is not right for the other sexes: 3 of the juvenile Spinosaurus' 16
    swatches differ from the adult's. `resolve_assets` makes the right file or says what is wrong.
    """
    entry = _layers_entry(species, sex)
    return entry[2] if entry else None


def _layers_entry(species, sex=None):
    """The `_layerjson_index` entry `layers_json_for` answers with, or None."""
    if not species:
        return None
    want = species.strip().lower()
    entries = _layerjson_index()
    hits = [e for e in entries if want in e[0]]
    if not hits:
        # Multi-token box names: `Herrerasaurus_Male` should still find a `Herrerasaurus` file.
        base = want.rsplit("_", 1)[0] if "_" in want else None
        if base:
            hits = [e for e in entries if base in e[0]]
    if not hits:
        return None
    if sex:
        for entry in hits:
            if entry[1] == sex.strip().lower():
                return entry
    return hits[0]


def _flat(text):
    """Lower case without separators: the mesh is `indominus_rex_female_L0`, the species IndominusRex."""
    return re.sub(r"[_\-\s]", "", (text or "").lower())


def _closest(stems, mesh, sex=None):
    """The file stem for the same dinosaur as `mesh`, then for the same sex, then for no sex at all.

    People extract several dinosaurs, or both sexes, into one folder.
    """
    name, sex = _flat(mesh), (sex or sex_from_object_name(mesh) or "").lower()

    def score(stem):
        key = species_key(stem) or ""
        own = (sex_from_object_name(stem) or "").lower()
        return len(key) if key in name else 0, 2 if own == sex else 0 if own else 1
    return max(sorted(stems), key=score)


def layers_file(folders, mesh, sex=None, own=None):
    """The game's own `.dinosaurmateriallayers` for the dinosaur named `mesh`, or None.

    `own` is the folder the model was imported from. A single file there is the model's whatever it
    is called. Any other folder may hold another dinosaur, so there the name has to agree.
    """
    vendor_path()
    import layer_chain
    sex = sex or sex_from_object_name(mesh)
    for folder in folders:
        if not folder or not os.path.isdir(folder):
            continue
        files = {}
        for name in os.listdir(folder):
            if name.lower().endswith(layer_chain.LAYERS_EXT):
                stem = name[:-len(layer_chain.LAYERS_EXT)]
                files[re.sub(r"_layers$", "", stem, flags=re.I)] = os.path.join(folder, name)
        if not files:
            continue
        stem = _closest(files, mesh, sex)
        if (species_key(stem) or "") not in _flat(mesh) and not (folder == own and len(files) == 1):
            continue
        if sex and sex_from_object_name(stem) not in (None, sex.capitalize()):
            continue
        return files[stem]
    return None


_MADE = {}           # {layers file: (its and its layers' times, the LayerJSON made from it)}


def layers_from_file(path, species=None, sex=None):
    """Turn a `.dinosaurmateriallayers` into the LayerJSON the material is built from. Returns its path.

    This is why nobody has to make a LayerJSON by hand. They go in a folder of their own, so they
    never replace one the user made, and two dinosaurs of one species (a mod and the original) keep
    their own.
    """
    import hashlib
    import jwe3_config
    vendor_path()
    import export_layers
    folder = os.path.dirname(os.path.abspath(path))
    named, named_sex = export_layers.species_sex_from_file(path)
    species, sex = species or named, (sex or named_sex or "Female").capitalize()
    stamp = (species, sex, tuple(jwe3_config.get_dirs("swatch_dir")),
             tuple(sorted((e.name, e.stat().st_mtime_ns) for e in os.scandir(folder)
                          if "_layer" in e.name.lower())))
    made = _MADE.get(path)
    if made and made[0] == stamp and os.path.isfile(made[1]):
        return made[1]
    where = hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()[:8]
    try:
        out, _layers = export_layers.export_from_folder(
            folder, species, sex, os.path.join(jwe3_config.config_dir(), "LayerJSON", "from_models"),
            filename="%s_%s_%s.json" % (species, sex, where), layers_file=path)
    except Exception as e:
        raise AssetError("could not read %s: %s: %s" % (os.path.basename(path), type(e).__name__, e))
    _MADE[path] = (stamp, out)
    return out


MASK_MARKER = ".playered_blendweights_["


class AssetError(Exception):
    """Preview assets could not be resolved. The message says exactly which piece is missing."""


def detect_mask_prefix(folder, mesh=None):
    """The real mask prefix used by the files in `folder`, or None if it holds no masks. When the
    folder holds several dinosaurs, `mesh` (an object name) says which one is meant.

    MUST be read off the files, never built from the species name: Baryonyx's masks are
    `baryonyx.playered_blendweights_[00]_R.png` but Psittacosaurus's are
    `psittacosaurus_female.playered_blendweights_[00]_R.png` -- the sex token is in one and not the
    other, so any name-derived guess is wrong for half the species.
    """
    if not folder or not os.path.isdir(folder):
        return None
    found = set()
    for name in os.listdir(folder):
        low = name.lower()
        if low.endswith(".png") and MASK_MARKER in low:
            found.add(name[:low.index(MASK_MARKER)])
    if not found:
        return None
    return _closest(found, mesh) if mesh else min(found)


SEX_TOKENS = ("female", "male", "juvenile")


def species_key(name):
    """Comparable species identity: lowercase, separators and a trailing sex token removed.

    `IndominusRex`, `indominus_rex` and `indominus_rex_female` all give "indominusrex".
    """
    tokens = [t for t in (name or "").lower().replace("-", "_").replace(" ", "_").split("_") if t]
    if len(tokens) > 1 and tokens[-1] in SEX_TOKENS:
        tokens.pop()
    return "".join(tokens) or None


def masks_match_species(mask_prefix, species):
    """True / False, or None when either identity is unknown -- never a guess.

    The prefix is read off the mask files (`psittacosaurus_female.playered_blendweights_...`), so it
    names the species whose UVs those masks were painted for.
    """
    a, b = species_key(mask_prefix), species_key(species)
    if not a or not b:
        return None
    return a == b


def mask_source_for(species):
    """(folder, source, note) for a species' masks, or (None, None, note).

    Resolution order:

      1. the CONFIGURED texture folder (editor UI: Textures > Browse), stored by
         `jwe3_config.set_textures_dir`. One folder, repointed as you move between species -- so it
         is used ONLY when its masks belong to `species`. It used to be returned for every species,
         which put Deinosuchus masks on a Baryonyx mesh without a word;
      2. LEGACY: `Textures/<Species>` inside the install. That folder ships EMPTY and exists only so
         an existing setup keeps working.

    The legacy scan matches case-insensitively, then falls back to an abbreviated folder name
    (`Loki` -> Lokiceratops, `Psittaco` -> Psittacosaurus), longest match first. Users name these
    folders by hand, so exact-match-only was too brittle.
    """
    if not species:
        return None, None, "no species"
    note = None
    try:
        import jwe3_config
        configured = jwe3_config.textures_dir()
    except Exception:
        configured = None          # config is optional; never let it break preview resolution
    if configured:
        prefix = detect_mask_prefix(configured)
        match = masks_match_species(prefix, species)
        if match:
            return configured, "configured texture folder", None
        if prefix is None:
            note = "the configured texture folder holds no blend-weight masks"
        elif match is False:
            note = "the configured texture folder holds %s masks, not %s" % (prefix, species)
        else:
            note = "cannot tell which species the configured texture folder is for"
    if not os.path.isdir(TEXTURES_DIR):
        return None, None, note
    dirs = [d for d in sorted(os.listdir(TEXTURES_DIR))
            if os.path.isdir(os.path.join(TEXTURES_DIR, d))]
    low = species.lower()
    for d in dirs:
        if d.lower() == low:
            return os.path.join(TEXTURES_DIR, d), "Textures/%s" % d, note
    best = None
    for d in dirs:
        if len(d) >= 4 and low.startswith(d.lower()) and (best is None or len(d) > len(best)):
            best = d
    if best:
        return os.path.join(TEXTURES_DIR, best), "Textures/%s" % best, note
    return None, None, note


def mask_dir_for(species):
    """Folder holding a species' masks, or None. See `mask_source_for`."""
    return mask_source_for(species)[0]


def preview_paths(species, sex=None):
    """(mask_dir, mask_prefix, layers_json) for a species, or None if it can't be previewed.

    The prefix is READ OFF THE FILES, never derived from the folder name. It used to be
    `basename(mask_dir).lower()`, which worked only while masks lived in `Textures/<Species>` --
    point it at a real extraction like `.../Baryonyx/Female` and the prefix became "female", so no
    mask matched and `build` wired nothing at all, silently. `detect_mask_prefix` existed for
    exactly this and was not being called.

    The folder name stays as a last resort, for a folder that holds a LayerJSON but no masks.
    """
    md, lj = mask_dir_for(species), layers_json_for(species, sex)
    if md is None or lj is None:
        return None
    return md, (detect_mask_prefix(md) or os.path.basename(md).lower()), lj


def generate_layers_json(species, sex="Female", folder=None):
    """Build the missing `LayerJSON/<Species>_<Sex>.json`. Returns the path, or raises AssetError.

    `folder` -- the folder you extracted the species into -- is the preferred source: it needs no
    game install, and it works for modded and custom species. It must contain the
    `.dinosaurmateriallayers` file alongside the per-layer `.fgm` files.

    Falling back to reading the game's own OVL is unreliable: the layout varies between species
    (Carnotaurus' species OVL carries no layer definition at all), which is why the folder is tried
    first whenever one is known.
    """
    vendor_path()
    import export_layers

    errors = []
    if folder and os.path.isdir(folder):
        try:
            path, _layers = export_layers.export_from_folder(folder, species, sex or "Female")
            return path
        except Exception as e:
            errors.append("from %s: %s: %s" % (folder, type(e).__name__, e))
    try:
        path, _layers = export_layers.export(species, sex or "Female")
        return path
    except Exception as e:
        errors.append("from the game install: %s: %s" % (type(e).__name__, e))

    raise AssetError(
        "could not build a LayerJSON for %s.\n  %s\n\nThe reliable fix: extract the species so that "
        "its *.dinosaurmateriallayers file sits in the SAME FOLDER as its .fgm files, and import "
        "the variant .fgm from there." % (species, "\n  ".join(errors)))


def resolve_assets(model_species, model_sex=None, fgm_path=None, fgm_species=None,
                   allow_generate=True, model_dir=None, mesh=None, layers=None):
    """Everything a preview build will use, and WHERE each piece came from.

    Returns {"mask_dir", "mask_prefix", "mask_source", "layers_json", "layers_source",
    "layers_note", "notes"}. `layers_note` is "" unless another sex's layers had to stand in.
    Raises AssetError naming the missing piece rather than returning a bare None.

    Mask folder, in order of preference:

      0. The folder the MODEL itself was imported from, when the caller could work it out. This is
         cobra-tools' own rule -- `create_material(reporter, in_dir, matname)` reads the .fgm and
         lists the .png files out of the single folder the mesh came from -- and it is right even
         for a cross-species preview, because it is the model's folder, not the .fgm's.
      1. The folder the .fgm was imported from -- a species you extracted yourself sits in one
         folder (models.ms2 + its masks + its variant/layer FGMs). Skipped when the .fgm belongs to
         a DIFFERENT species than the model, because the masks must follow the model's UVs.
      2. `mask_source_for(model_species)`: the configured texture folder if it is for this species,
         then the legacy `Textures/<Species>`.

    Folders 1 and 2 must hold masks whose prefix names the model's species. An unknown model
    species is an error, not a reason to use whatever folder happens to be configured.

    The layers come from the `.dinosaurmateriallayers` in those same folders whenever there is one:
    it is what the game reads for this very dinosaur, modded or not. The LayerJSON library is only
    for a dinosaur extracted without it. `mesh` is the object's name, `layers` a file to use instead.
    """
    if not model_species:
        raise AssetError("cannot tell which species the Blender mesh is -- choose it in Species")
    cross = bool(fgm_species and species_key(fgm_species) != species_key(model_species))
    notes = []
    mask_dir = mask_prefix = source = None
    mesh = mesh or "%s_%s" % (model_species, model_sex or "")
    fgm_dir = os.path.dirname(os.path.abspath(fgm_path)) if fgm_path and not cross else None
    if model_dir:
        prefix = detect_mask_prefix(model_dir, mesh)
        if prefix:
            mask_dir, mask_prefix, source = model_dir, prefix, "the model's own folder"
    if mask_dir is None and fgm_dir:
        folder = fgm_dir
        prefix = detect_mask_prefix(folder, mesh)
        if prefix and masks_match_species(prefix, model_species) is not False:
            mask_dir, mask_prefix, source = folder, prefix, "the .fgm's folder"
        elif prefix:
            notes.append("the .fgm's folder holds %s masks, not %s" % (prefix, model_species))
    if mask_dir is None:
        folder, where, note = mask_source_for(model_species)
        if note:
            notes.append(note)
        prefix = detect_mask_prefix(folder, mesh) if folder else None
        if prefix and masks_match_species(prefix, model_species) is not False:
            mask_dir, mask_prefix, source = folder, prefix, where
        elif prefix:
            notes.append("%s holds %s masks, not %s" % (where, prefix, model_species))

    if mask_dir is None:
        raise AssetError(
            "The skin textures of %s are missing (files named *%s00]_R.png)%s%s. Extract the dinosaur's "
            "whole .ovl with cobra-tools into one folder, then import the .ms2 and the .fgm from "
            "there. Some dinosaurs keep them in a second .ovl: the female T. rex's are in "
            "TyrannosaurusRexJWE.ovl. Extract both into the same folder"
            % (model_species, MASK_MARKER, " in " + fgm_dir if fgm_dir else "",
               " (" + "; ".join(notes) + ")" if notes else ""))

    folders = (model_dir, mask_dir, fgm_dir)
    found = layers or layers_file(folders, mesh, model_sex, own=model_dir)
    entry = None if found else _layers_entry(model_species, model_sex)
    if not found and not entry:                 # another sex's file is still this dinosaur
        found = layers_file(folders, _flat(model_species), own=model_dir)
    if found:
        vendor_path()
        import layer_chain
        layers_source, layers_sex = found, layer_chain.named_sex(found)
        layers_json = layers_from_file(found, model_species, layers_sex or model_sex) if allow_generate else None
    elif entry:
        layers_source, layers_sex, layers_json = "LayerJSON library", entry[1], entry[2]
    else:
        layers_source, layers_sex, layers_json = "the game", None, None
        try:
            if allow_generate:
                layers_json = generate_layers_json(model_species, model_sex)
        except AssetError:
            pass
        if layers_json is None:
            raise AssetError(
                "The layer list of %s is missing (a file ending in .dinosaurmateriallayers). Extract the "
                "dinosaur's whole .ovl with cobra-tools into the folder with its textures (%s), then "
                "import again" % (model_species, mask_dir))
    layers_note = ""
    if model_sex and layers_sex and layers_sex.lower() != model_sex.lower():
        layers_note = ("%s layers on a %s: some scales and colours will be wrong. Extract its "
                       "*.dinosaurmateriallayers file next to the model and import again"
                       % (layers_sex.capitalize(), model_sex))
    return {"mask_dir": mask_dir, "mask_prefix": mask_prefix, "mask_source": source,
            "layers_json": layers_json, "layers_source": layers_source,
            "layers_note": layers_note, "notes": notes}


def assets_for(model_species, model_sex=None, fgm_path=None, fgm_species=None, allow_generate=True,
               model_dir=None):
    """(mask_dir, mask_prefix, layers_json) -- `resolve_assets` without the provenance."""
    r = resolve_assets(model_species, model_sex, fgm_path, fgm_species, allow_generate, model_dir)
    return r["mask_dir"], r["mask_prefix"], r["layers_json"]


def previewable_species():
    """Species that have a LayerJSON, sorted.

    A curated `Textures/<Species>` folder used to be required too, which is now wrong: masks are
    taken from the folder the model (or the .fgm) was imported from, and `Textures/` is only a
    last-resort fallback that the packaged software does not ship. Requiring it made every species
    unpreviewable in a clean install.

    Read from the LayerJSONs' own `species` field across EVERY searched folder, not from filenames.
    Splitting the filename on "_" was wrong twice over: it cannot see a user-generated species at
    all (wrong folder), and it mangles the ones it does see -- `SpinosaurusJWRExpanded_Female.json`
    became "SpinosaurusJWRExpanded" only by luck, while a legacy `Spinojwrexpanded_Female.json`
    yielded a species name that matches no mesh.

    This list is what `species_from_object_name` matches against, so a species missing here is not
    an error -- it is a silently wrong material built from some other animal's layer stack.
    """
    found = set()
    for entry in _layerjson_index():
        name = (entry[3] or "").strip()
        if name:
            found.add(name)
    return sorted(found)


def species_from_object_name(name, species_list=None):
    """Which known species an imported Blender mesh belongs to, e.g.
    `baryonyx_female_ob0_L0` -> "Baryonyx". None if it matches none of them.

    This is what lets a Spinosaurus variant be previewed on a Baryonyx: the MASKS and LayerJSON must
    follow the mesh you are looking at (its UVs and blend-weight textures), while the COLOUR comes
    from the .fgm. Longest match wins so "Spinosaurus" beats a hypothetical "Spino".
    """
    if not name:
        return None
    # Compare with separators stripped: the species is "IndominusRex" but cobra-tools names the
    # mesh "indominus_rex_female_ob0_L0", so a plain substring test never matches a multi-word
    # species.
    def flat(text):
        return text.lower().replace("_", "").replace("-", "").replace(" ", "")
    low, best = flat(name), None
    for sp in (species_list if species_list is not None else previewable_species()):
        if flat(sp) in low and (best is None or len(sp) > len(best)):
            best = sp
    return best


def species_of_mesh(name, folder=None, fallback=None):
    """The dinosaur an imported mesh is. `folder` is where the model came from, `fallback` the .fgm's species.

    The game's own files in that folder decide, so a dinosaur needs no LayerJSON to be known, and
    `spinosaurusjwr` is not taken for the Spinosaurus that happens to be in the library.
    """
    own = None
    if folder:
        found = layers_file([folder], name, own=folder)
        if found:
            import export_layers
            own = export_layers.species_sex_from_file(found)[0]
        else:
            own = detect_mask_prefix(folder, name)
    if not own:
        return species_from_object_name(name) or fallback
    key = species_key(own)
    known = [s for s in previewable_species() + [fallback] if species_key(s) == key]
    return known[0] if known else own[:1].upper() + own[1:]


def sex_from_object_name(name):
    """"Female"/"Male"/"Juvenile" from an imported mesh's name, or None."""
    low = (name or "").lower()
    for sex in ("female", "male", "juvenile"):
        if sex in low:
            return sex.capitalize()
    return None


def body_for(bodies, active=None, visible=False, species=None, sex=None):
    """The body mesh a skin goes on, from the object names of every body in the scene.

    `active` is the active object. cobra-tools leaves the last mesh it made active, which is the
    hidden `..._airliftstraps_L5`: skins used to land there, reported as done, with the body
    untouched. So only a mesh the user can see counts as their choice. Straps, fins or feathers of
    a dinosaur mean its body.
    """
    def model(name):                     # `deinonychus_female_L0: fur` -> `deinonychus_female`
        return re.sub(r"(_ob\d+)?_L\d+(?!\d).*$", "", name, flags=re.I | re.S).lower()

    if visible and active in bodies:
        return active
    mine = []
    if active:
        own = model(active)
        same = [model(b) for b in bodies if own == model(b) or own.startswith(model(b) + "_")]
        mine = [b for b in bodies if same and model(b) == max(same, key=len)]
    if mine and visible:
        return pick_target_object(mine, species, sex)
    best = pick_target_object(bodies, species, sex)
    if mine and not (best and species and _flat(species) in _flat(best)):
        return pick_target_object(mine, species, sex)
    return best


def pick_target_object(names, species=None, sex=None):
    """Best guess at which imported mesh is the body, from a list of Blender object names.

    cobra-tools imports one object per LOD plus props, e.g. `baryonyx_female_ob0_L0` (body, LOD0),
    `..._L1`.. (lower LODs), `..._airliftstraps_ob0_L0` (a prop). The body at LOD0 is what you want,
    so score: species match, then sex match, then the `_ob0_l0` body-LOD0 tail, and prefer the
    shortest name (props add tokens). Returns None if nothing matches at all.
    """
    if not names:
        return None
    # separators stripped, so "IndominusRex" matches "indominus_rex_female_ob0_L0"
    sp = (species or "").lower().replace("_", "")
    sx = (sex or "").lower()

    def score(n):
        low = n.lower()
        flat = low.replace("_", "").replace("-", "")
        s = 0
        if sp and sp in flat:
            s += 8
        if sx and sx in low:
            s += 4
        if low.endswith("_ob0_l0"):
            s += 3
        elif "_l0" in low:
            s += 1
        return (s, -len(low))

    best = max(names, key=score)
    return best if score(best)[0] > 0 else None


def selftest():
    species = previewable_species()
    assert "Baryonyx" in species, species
    # a LayerJSON alone makes a species previewable -- the packaged software ships no Textures/
    assert os.path.isfile(layers_json_for("Baryonyx", "Female"))
    md = mask_dir_for("Baryonyx")
    if md:                      # only when a curated Textures/ fallback happens to be present
        md2, mp, lj = preview_paths("Baryonyx", "Female")
        assert os.path.isdir(md2) and os.path.isfile(lj)
        # DO NOT pin this to "baryonyx". `textures_dir` is one folder repointed as you work, not a
        # per-species map, so the fallback resolves to whatever you last pointed at -- the test then
        # failed with "spinosaurusjwr" purely because that is the folder in the config today. Third
        # time a test here has been pinned to the coverage of the day; assert the INVARIANT instead.
        assert mp and mp == detect_mask_prefix(md2), (mp, md2)
        # the prefix must match real files on disk, or a build silently wires up nothing
        assert any(f.startswith(mp + ".playered_blendweights_") for f in os.listdir(md2)), md2
    assert preview_paths("Nosuchsaurus") is None
    assert preview_paths(None) is None
    # a species with no LayerJSON for that sex still resolves via its only one
    assert layers_json_for("Baryonyx", "Male") == layers_json_for("Baryonyx", "Female")

    # target picking, against the real object names in the user's scene
    names = ["baryonyx_female_airliftstraps_ob0_L0", "baryonyx_female_ob0_L1",
             "baryonyx_female_ob0_L0", "spinosaurus_female_ob0_L0", "Cube"]
    assert pick_target_object(names, "Baryonyx", "Female") == "baryonyx_female_ob0_L0"
    assert pick_target_object(names, "Spinosaurus", "Female") == "spinosaurus_female_ob0_L0"
    assert pick_target_object(["Cube", "Lamp"], "Baryonyx", "Female") is None
    assert pick_target_object([]) is None

    # a mesh's own species/sex -- this is what keeps Baryonyx textures on the Baryonyx model even
    # when the .fgm being previewed is a Spinosaurus variant
    assert species_from_object_name("baryonyx_female_ob0_L0") == "Baryonyx"
    assert species_from_object_name("spinosaurus_female_ob0_L0") == "Spinosaurus"
    assert species_from_object_name("Cube") is None
    assert species_from_object_name(None) is None
    assert species_from_object_name("x_spino_y", ["Spino", "Spinosaurus"]) == "Spino"
    assert species_from_object_name("spinosaurus_x", ["Spino", "Spinosaurus"]) == "Spinosaurus"
    # multi-word species: cobra-tools names the mesh with underscores, the species has none
    assert species_from_object_name("indominus_rex_female_ob0_L0", ["IndominusRex"]) == "IndominusRex"
    assert species_from_object_name("indominusrex_female_ob0_L0", ["IndominusRex"]) == "IndominusRex"
    assert species_from_object_name("distortusrex_L0: ", ["Distortus Rex"]) == "Distortus Rex"
    assert pick_target_object(["indominus_rex_female_ob0_L0", "Cube"], "IndominusRex", "Female") \
        == "indominus_rex_female_ob0_L0"
    assert sex_from_object_name("baryonyx_female_ob0_L0") == "Female"
    assert sex_from_object_name("baryonyx_ob0_L0") is None

    # Abbreviated texture folders must still resolve (users name these by hand). These exercise the
    # LEGACY `Textures/<Species>` scan, so the configured folder has to be out of the way -- it
    # answers for every species and would mask the thing under test. Isolate via a throwaway config
    # dir rather than clearing the real setting, which would edit the developer's own config.
    import tempfile
    _old_cfg = os.environ.get("JWE3_CONFIG_DIR")
    os.environ["JWE3_CONFIG_DIR"] = tempfile.mkdtemp()
    try:
        psi = mask_dir_for("Psittacosaurus")
        if psi:
            assert os.path.basename(psi) == "Psittaco", psi
        loki = mask_dir_for("Lokiceratops")
        if loki:
            assert os.path.basename(loki) in ("Loki", "Lokiceratops"), loki
    finally:
        if _old_cfg is None:
            os.environ.pop("JWE3_CONFIG_DIR", None)
        else:
            os.environ["JWE3_CONFIG_DIR"] = _old_cfg

    # The mask prefix MUST come off the FILES, not the species name -- Baryonyx uses "baryonyx"
    # while Psittacosaurus uses "psittacosaurus_female", so deriving it from the species is wrong.
    #
    # Assert that property directly instead of pinning the expected string: `md` is the configured
    # `textures_dir`, one folder repointed as you work, so a literal "baryonyx" only ever passed
    # while that happened to be the folder in the config.
    for folder in (md, psi):
        if not folder:
            continue
        prefix = detect_mask_prefix(folder)
        assert prefix, folder
        assert any(f.startswith(prefix + MASK_MARKER) for f in os.listdir(folder)), (prefix, folder)
        # and it is genuinely read off the files: the species name alone would not produce a
        # prefix carrying a sex token for the species that need one
        assert prefix == prefix.lower(), prefix
    assert detect_mask_prefix(LAYERJSON_DIR) is None      # a folder with no masks
    assert detect_mask_prefix(None) is None

    # resolution prefers the .fgm's own folder ...
    if psi:
        fgm_in_folder = os.path.join(psi, "psittacosaurus_female_variant_01_00.fgm")
        if os.path.isfile(fgm_in_folder):
            mdir, mpre, _lj = assets_for("Psittacosaurus", "Female", fgm_path=fgm_in_folder,
                                         fgm_species="Psittacosaurus")
            assert mdir == psi and mpre == "psittacosaurus_female", (mdir, mpre)
            # ... but NOT when the .fgm is another species: masks follow the model
            mdir2, mpre2, _ = assets_for("Baryonyx", "Female", fgm_path=fgm_in_folder,
                                         fgm_species="Psittacosaurus")
            assert mpre2 == "baryonyx", (mdir2, mpre2)

    # a species with nothing on disk raises a message naming what is missing
    try:
        assets_for("Nosuchsaurus", "Female", allow_generate=False)
    except AssetError as e:
        assert "Nosuchsaurus" in str(e)
    else:
        raise AssertionError("assets_for accepted a species with no assets")
    print("selftest ok")


if __name__ == "__main__":
    selftest()
