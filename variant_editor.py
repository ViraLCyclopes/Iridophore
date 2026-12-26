"""Task 7: the runnable JWE3 Variant Editor.

    python variant_editor.py [path\\to\\some_variant_01_00.fgm]

Wires the pieces together: `PreviewBridge` (socket to the Blender add-on) + `VariantEditorWindow`
(the UI) + `fgm_io` (loose .fgm read/write). See README.md for the full workflow.

The controller is deliberately split so it is testable without dialogs and without Blender: every
File action is a thin dialog wrapper around a `do_*` method that takes explicit paths, and those
`do_*` methods are what `selftest()` exercises (against a temp copy of a real shipped .fgm).

PREVIEW ASSET CONVENTIONS (discovered from the existing research folder, not invented here):

    mask_dir     the folder the MODEL (or the .fgm) was imported from -- textures follow the model,
                 not the .fgm, so previewing a Spinosaurus variant on a Baryonyx uses Baryonyx's
                 masks. `Textures/<Species>/` is only a LAST-RESORT fallback and ships EMPTY.
    mask_prefix  <species lowercased>                  e.g. "baryonyx", giving
                                                       baryonyx.playered_blendweights_[00]_A.png
    layers_json  ../LayerJSON/<Species>_<Sex>.json     produced by `python export_layers.py <Species>`

A LayerJSON alone makes a species previewable; the dropdown lists those. The curated
`Textures/<Species>` folder is OPTIONAL -- see `preview_assets.resolve`. (This block used to say a
Textures folder was REQUIRED, which stopped being true when masks moved to following the model.)
Everything else in the tool (editing, saving) works for any species.

NOT connected to the game: this tool only reads and writes loose extracted .fgm files. Injecting
the saved .fgm back into an OVL stays the user's own cobra-tools step.

Run:  python variant_editor.py --selftest   -> selftest ok
"""
import os
import sys
import json
import tempfile

from PyQt5 import QtWidgets

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)                 # the Variant Research folder
for _p in (HERE, PARENT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import fgm_io                                   # noqa: E402
    _FGM_IMPORT_ERROR = None
except Exception as _import_err:
    fgm_io = None
    _FGM_IMPORT_ERROR = str(_import_err)

import skin_layers                              # noqa: E402
import theme                                    # noqa: E402
from editor_ui import VariantEditorWindow       # noqa: E402
from preview_bridge import BlenderWatch, PreviewBridge  # noqa: E402
from variant_model import VariantModel          # noqa: E402

# Asset resolution is shared with the Blender add-on's importer, so it lives in a module that
# imports neither PyQt5 nor bpy. Re-exported here because callers (and the selftest) use these
# names off variant_editor.
from preview_assets import (                    # noqa: E402
    DINO_FILES_DIR, LAYERJSON_DIR, TEXTURES_DIR, AssetError, assets_for, detect_mask_prefix,
    layers_json_for, mask_dir_for, masks_match_species, pick_target_object, preview_paths,
    previewable_species, resolve_assets, sex_from_object_name, species_from_object_name,
)


# -- controller ------------------------------------------------------------
class EditorController:
    """Owns the window's File/Build behaviour. The `do_*` methods take explicit paths (testable);
    the `on_*` methods are the dialog wrappers the QActions are connected to."""

    def __init__(self, window, bridge=None):
        self.window = window
        if bridge is not None:
            window.bridge = bridge
        self.load_selected = False    # take the skin on the model as soon as Blender answers
        self.template_path = None     # set by "New from template" until the first Save As
        self.variantset = None        # cosmetic skin adopted by opening a *_variantset_*.fgm
        self.built = None             # what the last successful Build used (see refresh_preview_info)

        window.act_open.triggered.connect(self.on_open)
        window.act_new.triggered.connect(self.on_new)
        window.act_save.triggered.connect(self.on_save)
        window.act_save_as.triggered.connect(self.on_save_as)
        window.build_button.clicked.connect(self.on_build)
        window.blenderImport.connect(self.on_blender_import)
        window.blenderConnected.connect(self.on_blender_connected)
        window.from_selected_button.clicked.connect(self.on_from_selected)
        window.texture_open_button.clicked.connect(self.on_open_texture)
        window.texture_save_button.clicked.connect(self.on_save_texture)
        window.textures_button.clicked.connect(self.on_pick_textures)
        window.textures_clear.clicked.connect(self.on_clear_textures)
        window.skin_clear_button.clicked.connect(self.do_clear_skin)
        window.species_combo.currentTextChanged.connect(self.on_species_changed)
        window.object_name_edit.textChanged.connect(self.on_species_changed)
        self.refresh_textures_row()

        # The window asks "save the variant?" before discarding it; this is how it saves.
        window.save_variant = self.save_variant_interactive

        window.species_combo.addItems(previewable_species())
        if getattr(window, "material_fgm_tab", None) is not None:
            window.material_fgm_tab.changed.connect(self.on_material_fgm_changed)

    # -- actions (no dialogs) ---------------------------------------------
    def do_open(self, path):
        """Load a loose .fgm into the editor and infer its species/sex for the preview dropdown.

        A VARIANTSET is handled separately: it carries no palette parameters at all, so `load_fgm`
        cannot read one and opening it used to fail outright. It is a cosmetic SKIN -- a base
        diffuse swap over the same layer stack -- so it is adopted as the skin for the next Build
        rather than loaded as a variant.
        """
        # Route per-layer and shared swatch materials to their own editor instead of rejecting
        # them as malformed variants. The Material FGM tab owns its own Save/Save As actions.
        try:
            from material_fgm import MaterialFgm
            material = MaterialFgm.load(path)
        except ValueError:
            material = None
        except Exception:
            material = None
        if material is not None and getattr(self.window, "material_fgm_tab", None) is not None:
            if not self._may_replace(self.window.material_fgm_tab):
                return None
            self.window.material_fgm_tab.load_path(path)
            self.window.tabs.setCurrentWidget(self.window.material_fgm_tab)
            self.window.statusBar().showMessage(
                "opened material FGM %s (%s)" % (os.path.basename(path), material.shader))
            return material
        if fgm_io.is_variantset_fgm(path):
            return self.do_open_variantset(path)
        model = fgm_io.load_fgm(path)          # parse first: a bad file must not cost a prompt
        if not self._may_replace(self.window.scroll):
            return None
        self.template_path = None
        self.window.load_model(model, path)
        species, sex = fgm_io.species_sex_from_filename(path)
        self.select_species(species)
        self.window.statusBar().showMessage(
            "opened %s (%s%s)" % (os.path.basename(path), species or "?", "/" + sex if sex else ""))
        return model

    def do_open_variantset(self, path):
        """Adopt a variantset as the cosmetic skin for the next Build. Returns None (no model).

        Deliberately does NOT touch the loaded variant: skin and colour grade are independent axes
        in game, so opening a skin must not discard the grade you are working on.
        """
        info = fgm_io.load_variantset_fgm(path)
        species, sex = fgm_io.species_sex_from_filename(path)
        # The skin's species is recorded, not inferred later: a base diffuse is painted for one
        # species' UVs, and applying it to another mesh renders a plausible-looking mess.
        info["species"], info["sex"] = species, sex
        self.variantset = info if info.get("base_diffuse") else None
        if species:
            self.select_species(species)
        self.refresh_preview_info()
        if self.variantset is None:
            self.window.statusBar().showMessage(
                "%s is a cosmetic skin, but its base diffuse could not be found next to it "
                "(extract the .png beside the .fgm)" % os.path.basename(path))
            return None
        extra = ""
        if info.get("enableNormalContrast"):
            # Say it rather than silently ignore it -- the render will differ from the game by
            # however much this contributes, and nobody should have to discover that by eye.
            extra = "   (pNormalContrast %.3f is NOT applied - not yet traced)" % info["normalContrast"]
        self.window.statusBar().showMessage(
            "skin: %s -> %s. Press Build to apply it.%s"
            % (os.path.basename(path), os.path.basename(info["base_diffuse"]), extra))
        return None

    def do_new(self, template_path):
        """Start a fresh variant from a template.

        INTENTIONAL RESET: every field the editor shows goes back to the generic defaults
        (`VariantModel.template()`), NOT to the template file's own values. The template supplies
        only what the editor does not edit -- shader, textures and the other ~110 attributes -- and
        Save As builds the output from it. To start from a variant's own colours, Open it instead.

        The template is checked BEFORE anything is replaced, so picking an unsuitable file (a
        pattern or layer FGM) leaves the open document exactly as it was.
        """
        if not os.path.isfile(template_path):
            raise FileNotFoundError("template does not exist: %s" % template_path)
        if not fgm_io.is_variant_fgm(template_path):
            raise ValueError(
                "%s cannot be a variant template: it has no %s attribute. Pick a "
                "<species>_variant_NN_NN.fgm." % (os.path.basename(template_path),
                                                   fgm_io.VARIANT_MARKER_ATTR))
        if not self._may_replace(self.window.scroll):
            return None
        self.template_path = template_path
        model = VariantModel.template()
        model.layerSettings = skin_layers.read_skin(template_path)     # hidden, so Save As keeps them
        self.window.load_model(model, None)
        species, _sex = fgm_io.species_sex_from_filename(template_path)
        self.select_species(species)
        self.window.statusBar().showMessage(
            "new variant from template %s - fields reset to defaults; the template supplies the "
            "shader, textures and hidden attributes. Use Save As." % os.path.basename(template_path))

    def do_save(self):
        """Save the open document over its own file. A never-saved New has no file: use Save As."""
        path = self.window.current_path
        if self.template_path or not path:
            raise ValueError("this variant has not been saved yet -- use Save As")
        return self._write(path, source=path)

    def do_save_as(self, path):
        """Write the model to `path`, built from the OPENED file (or the New template).

        Always built from the source, even when `path` already exists: editing the destination
        instead carried ITS hidden attributes into the output, silently combining two FGMs.
        """
        source = self.template_path or self.window.current_path
        if not source or not os.path.isfile(source):
            raise ValueError(
                "cannot create %s from nothing -- open a variant .fgm first (or use "
                "File > New from template), so its other ~110 attributes can be carried over."
                % os.path.basename(path))
        return self._write(path, source=source)

    def _write(self, path, source):
        """Atomic, verified write (see fgm_io.save_fgm). State changes only after it succeeds."""
        path = os.path.abspath(path)
        fgm_io.save_fgm(self.window.model, path, source=source)
        self.template_path = None
        self.window.current_path = path
        self.window.variant_doc.mark_saved()
        self.window._update_title()
        self.window.statusBar().showMessage("saved %s" % path)
        return path

    def _may_replace(self, tab):
        """Ask about unsaved work in the document `tab` holds. False = the user kept it."""
        ok = self.window.resolve_unsaved([self.window._entry(tab)])
        if not ok:
            self.window.statusBar().showMessage("cancelled - unsaved changes kept")
        return ok

    def save_variant_interactive(self):
        """Save the variant for an unsaved-work prompt: Save, or Save As when it has no file.

        True only if it was actually written -- a failed or cancelled save must cancel whatever
        was about to discard the document.
        """
        if self.window.current_path and not self.template_path:
            return self._guard(self.do_save) is not None
        return self.on_save_as()

    def do_build(self):
        """Build+assign the layer material onto the imported Blender mesh named in the UI."""
        if self.bridge is None:
            self.window.statusBar().showMessage("no Blender connection - start the listener add-on")
            return False
        # Blender object names may legitimately end in whitespace (the MS2 importer currently
        # produces names such as ``deinosuchus_female_L0: ``).  Preserve the exact name sent by
        # Blender; stripping it makes an otherwise valid object impossible to target.
        object_name = self.window.object_name_edit.text()
        if not object_name.strip() and hasattr(self.bridge, "selected"):
            object_name = (self.bridge.selected() or {}).get("object") or ""
            self.window.object_name_edit.setText(object_name)
        if not object_name.strip():
            self.window.statusBar().showMessage("no dinosaur found in Blender - import its .ms2 there first")
            return False
        # Textures follow the MODEL, not the .fgm: previewing a Spinosaurus variant on a Baryonyx
        # must use Baryonyx masks. The object's own species wins over the dropdown when we
        # recognise it; the dropdown is the fallback for meshes we can't identify by name.
        species, sex, _how = self.preview_target()
        fgm_species = fgm_io.species_sex_from_filename(self.window.current_path or "")[0]
        try:
            res = resolve_assets(species, sex, fgm_path=self.window.current_path,
                                 fgm_species=fgm_species, mesh=object_name)
        except AssetError as e:
            self.window.statusBar().showMessage(str(e).split("\n")[0])
            self.refresh_preview_info()
            return False
        vs, skin_problem = self.skin_for(species)
        ok = self.bridge.build_material(
            object_name, res["mask_dir"], res["mask_prefix"], res["layers_json"],
            base_diffuse=(vs or {}).get("base_diffuse"),
            skin_name=(os.path.basename((vs or {}).get("path", "")) or None))
        if ok:
            self.built = {"object": object_name, "species": species, "sex": sex,
                          "skin": (vs or {}).get("path"), **res}
            skin = ("  skin %s" % os.path.basename(vs["path"])) if vs else ""
            self.window._push_now()
            # AFTER the push, which writes its own status: a skin that was withheld must stay
            # on screen, not be replaced by "preview updated".
            self.window.statusBar().showMessage(
                "material built on %r%s%s" % (object_name, skin, "".join(
                    "   " + note for note in (
                        skin_problem, res["layers_note"], getattr(self.bridge, "last_warning", "")) if note)))
        else:
            error = getattr(self.bridge, "last_error", None)
            self.window.statusBar().showMessage(
                "build failed - %s" % (error or "is %r the imported mesh object's name?" % object_name))
        self.refresh_preview_info()
        return ok

    # -- preview provenance: which mesh, masks, LayerJSON and skin ----------------------------
    def preview_target(self):
        """(species, sex, how) of the mesh being previewed. `how` says where the species came from.

        The mesh's own name wins -- textures follow the MODEL -- and the Species dropdown is the
        fallback for a mesh whose name identifies nothing.
        """
        object_name = self.window.object_name_edit.text()
        from_name = species_from_object_name(object_name)
        species = from_name or self.window.species_combo.currentText().strip() or None
        sex = sex_from_object_name(object_name) or self._current_sex()
        how = "from the mesh name" if from_name else ("from the Species box" if species else "unknown")
        return species, sex, how

    def skin_for(self, species):
        """(variantset or None, problem or None): the skin to apply to a `species` mesh.

        A skin whose species is UNKNOWN is not applied -- compatibility is never assumed from a
        filename that did not parse -- and a skin for ANOTHER species is cleared, with a message.
        """
        vs = getattr(self, "variantset", None)
        if not vs:
            return None, None
        name = os.path.basename(vs.get("path", ""))
        skin_species = vs.get("species")
        if not skin_species:
            return None, "skin %s NOT applied: cannot tell which species it is for" % name
        match = masks_match_species(skin_species, species)
        if match is None:
            return None, "skin %s NOT applied: the mesh species is unknown" % name
        if not match:
            self.variantset = None
            return None, "skin %s is for %s, not %s -- cleared" % (name, skin_species, species)
        return vs, None

    def do_clear_skin(self):
        had = getattr(self, "variantset", None)
        self.variantset = None
        self.refresh_preview_info()
        self.window.statusBar().showMessage(
            "skin cleared%s" % (" - press Build to rebuild without it" if had else ""))

    def on_species_changed(self, _text=None):
        """A skin never silently survives a change to a different species."""
        species, _sex, _how = self.preview_target()
        vs = getattr(self, "variantset", None)
        if vs and vs.get("species") and species and not masks_match_species(vs["species"], species):
            self.variantset = None
            self.window.statusBar().showMessage(
                "skin %s is for %s, not %s -- cleared"
                % (os.path.basename(vs.get("path", "")), vs["species"], species))
        self.refresh_preview_info()

    def refresh_preview_info(self):
        """Fill the preview panel's provenance rows. Resolves without generating anything."""
        w = self.window
        if not hasattr(w, "set_preview_info"):
            return
        species, sex, how = self.preview_target()
        target = "%s  -  %s%s (%s)" % (
            w.object_name_edit.text() or "(no object)", species or "unknown species",
            "/" + sex if sex else "", how)
        fgm_species = fgm_io.species_sex_from_filename(w.current_path or "")[0]
        masks_ok = False
        try:
            res = resolve_assets(species, sex, fgm_path=w.current_path, fgm_species=fgm_species,
                                 allow_generate=False)
            masks = "%s  [%s]%s" % (res["mask_prefix"], res["mask_source"],
                                    "  - " + res["layers_note"] if res["layers_note"] else "")
            masks_ok = True
        except AssetError as e:
            masks = str(e).split("\n")[0]
        except Exception as e:
            masks = "lookup failed: %s" % e
        vs = getattr(self, "variantset", None)
        if not vs:
            skin = "none (species base diffuse)"
        else:
            skin = "%s  (%s)" % (os.path.basename(vs.get("path", "")),
                                 vs.get("species") or "species UNKNOWN - will not be applied")
        built = getattr(self, "built", None)
        if built and built.get("object") != w.object_name_edit.text():
            target += "   [last built on %r - press Build]" % built["object"]
        w.set_preview_info(target, masks, masks_ok, skin, bool(vs))

    def on_material_fgm_changed(self, material):
        self._guard(self.do_material_fgm_preview, material)

    @staticmethod
    def _fgm_value(attribute):
        vals = attribute.value.replace(",", " ").split()
        kind = attribute.dtype.rsplit(".", 1)[-1].upper()
        if kind in ("BOOL", "INT"):
            return [int(float(v)) for v in vals]
        return [float(v) for v in vals]

    def do_material_fgm_preview(self, material):
        """Rebuild Blender's layer stack from an in-memory layer/swatch FGM edit.

        A temporary LayerJSON carries unsaved values across the existing bridge. Nothing is
        written back to the source FGM until the Material FGMs tab's Save button is pressed.
        """
        if self.bridge is None:
            self.window.statusBar().showMessage("material edited; no Blender connection")
            return False
        # Keep the exact Blender datablock name; see do_build for the trailing-space case.
        object_name = self.window.object_name_edit.text()
        if not object_name.strip():
            self.window.statusBar().showMessage("material edited; enter a Blender object to preview")
            return False
        species = (species_from_object_name(object_name)
                   or self.window.species_combo.currentText().strip())
        sex = sex_from_object_name(object_name) or self._current_sex()
        mask_dir, mask_prefix, layers_path = assets_for(species, sex,
                                                        fgm_path=material.path,
                                                        fgm_species=species)
        with open(layers_path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
        attrs = {a.name: self._fgm_value(a) for a in material.attributes()}
        stem = os.path.splitext(os.path.basename(material.path))[0].lower()
        touched = 0
        projected = False
        if material.shader == "DinosaurLayered_Layer":
            for layer in data.get("layers", []):
                transform = str(layer.get("transform_fgm") or "").lower()
                if transform == stem or stem.endswith(transform) or transform.endswith(stem):
                    layer.setdefault("params", {}).update(attrs)
                    projected = bool(attrs.get("pUVEnableProjection", [0])[0])
                    touched += 1
        else:
            textures = {t.name: t.array_index for t in material.textures()}
            dependencies = {t.name: t.dependency for t in material.textures()}
            for layer in data.get("layers", []):
                if str(layer.get("swatch") or "").lower() == stem:
                    layer.setdefault("slices", {}).update(textures)
                    layer["swatch_library"] = os.path.dirname(os.path.abspath(material.path))
                    layer.setdefault("swatch_textures", {}).update(dependencies)
                    if "pGlobalColouringWeight" in attrs:
                        layer["swatch_colour_weight"] = attrs["pGlobalColouringWeight"][0]
                    touched += 1
        if not touched:
            raise ValueError("%s is not referenced by %s" % (os.path.basename(material.path),
                                                              os.path.basename(layers_path)))
        fd, temp_path = tempfile.mkstemp(prefix="jwe3_material_live_", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream)
            ok = self.bridge.build_material(object_name, mask_dir, mask_prefix, temp_path)
            if ok:
                self.bridge.push(self.window.model)
        finally:
            try: os.unlink(temp_path)
            except OSError: pass
        note = ("; projection transmitted, Blender projection remains experimental"
                if projected else "")
        self.window.statusBar().showMessage(
            ("live material preview updated (%d layer%s)%s" %
             (touched, "" if touched == 1 else "s", note)) if ok else
            "Blender material rebuild failed")
        return ok

    def on_blender_connected(self):
        if self.load_selected and not self.window.current_path:
            self.on_from_selected()
        self.load_selected = False

    @property
    def bridge(self):
        """The window's: it connects and disconnects as Blender comes and goes."""
        return self.window.bridge

    def _adopt(self, object_name):
        """Point the sliders at a mesh that already has its skin in Blender."""
        self.window.adopt_object(object_name)
        self.built = {"object": object_name}
        self.refresh_preview_info()

    def do_blender_import(self, path, object_name=""):
        """Blender's File > Import loaded `path`; mirror it into this window.

        Loads the same values the importer applied, and adopts the object it targeted so a later
        Build here hits the same mesh. Does NOT re-build the material -- Blender already did.
        """
        model = self.do_open(path)
        if model is None:                    # the user kept their unsaved work
            return None
        if object_name:
            self._adopt(object_name)
        self.window._push_timer.stop()       # Blender shows these values already
        self.window.statusBar().showMessage(
            "%s%s, from Blender. The sliders change it there" % (
                os.path.basename(path), " on %s" % object_name if object_name else ""))
        return model

    def on_blender_import(self, path, object_name):
        self._guard(self.do_blender_import, path, object_name)

    def _current_sex(self):
        if not self.window.current_path:
            return None
        return fgm_io.species_sex_from_filename(self.window.current_path)[1]

    # -- the diffuse preview -------------------------------------------------
    def on_open_texture(self):
        self._guard(self.do_open_texture)

    def do_open_texture(self, path=None):
        """Pick a base diffuse PNG and preview the grade on it.

        Starts in the configured texture folder, since that is where these live once it is set.
        """
        if path is None:
            import jwe3_config
            start = jwe3_config.textures_dir() or self._start_dir() or ""
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self.window, "Base diffuse texture", start,
                "Diffuse textures (*basediffusetexture*.png);;PNG images (*.png);;All files (*)")
            if not path:
                return None
        self.window.load_texture(path)
        self.window.statusBar().showMessage("diffuse: %s" % os.path.basename(path))
        return path

    def on_save_texture(self):
        self._guard(self.do_save_texture)

    def do_save_texture(self, out_path=None):
        """Write the graded diffuse out as a PNG, at the source's full resolution."""
        src = getattr(self.window, "texture_path", None)
        if not src:
            QtWidgets.QMessageBox.information(
                self.window, "Variant Editor",
                'No diffuse loaded. Use "Diffuse..." to pick one first.')
            return None
        if out_path is None:
            stem = os.path.splitext(os.path.basename(src))[0]
            suggested = os.path.join(os.path.dirname(src), "%s.graded.png" % stem)
            out_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self.window, "Save graded texture", suggested, "PNG images (*.png)")
            if not out_path:
                return None
        w, h = self.window.save_graded_texture(out_path)
        self.window.statusBar().showMessage(
            "saved %dx%d -> %s" % (w, h, os.path.basename(out_path)))
        return out_path

    # -- start from what is already in Blender ------------------------------
    def on_from_selected(self):
        self._guard(self.do_from_selected)

    def do_from_selected(self):
        """Adopt the mesh selected in Blender, and open the variant .fgm it was graded from.

        Two useful outcomes, and the weaker one is still worth having:
          * the material records `jwe3_variant_path` -> open that .fgm, so the editor is populated
            without the user finding the file on disk;
          * it does not (built by hand, or never graded) -> still adopt the object name, so a
            later Build targets the right mesh. Say so rather than failing.
        """
        info = self.bridge.selected() if self.bridge is not None else None
        if not info:
            QtWidgets.QMessageBox.information(
                self.window, "Variant Editor",
                "Blender is not connected. Open it with the JWE3 Variant Tools add-on enabled."
                if self.bridge is None else
                "No dinosaur found in Blender. Import its .ms2 there, or click the model, and try again.")
            return None
        obj = info.get("object") or ""
        if obj and (info.get("live") or info.get("variant_path")):
            self._adopt(obj)
        elif obj:
            self.window.object_name_edit.setText(obj)
        path = info.get("variant_path")
        if not path or not os.path.isfile(path):
            self.window.statusBar().showMessage(
                "adopted %s -- no variant .fgm recorded on its material%s"
                % (obj, "" if not path else " (%s is gone)" % os.path.basename(path)))
            return None
        model = self.do_open(path)
        self.window.statusBar().showMessage(
            "from selected: %s on %s" % (os.path.basename(path), obj))
        return model

    # -- the texture folder ------------------------------------------------
    # ONE folder, repointed as you move between species -- see jwe3_config.textures_dir.
    def refresh_textures_row(self):
        self.window.textures_edit.setText(__import__("jwe3_config").textures_dir() or "")

    def on_pick_textures(self):
        import jwe3_config
        start = jwe3_config.textures_dir() or self._start_dir()
        d = QtWidgets.QFileDialog.getExistingDirectory(
            self.window, "Texture folder (masks for the species being previewed)", start or "")
        if not d:
            return
        jwe3_config.set_textures_dir(d)
        self.refresh_textures_row()

    def on_clear_textures(self):
        import jwe3_config
        jwe3_config.set_textures_dir(None)
        self.refresh_textures_row()

    def select_species(self, species):
        if not species:
            return
        i = self.window.species_combo.findText(species)   # default flags = MatchExactly
        if i < 0:                                         # one the LayerJSON library does not know
            self.window.species_combo.addItem(species)
            i = self.window.species_combo.count() - 1
        self.window.species_combo.setCurrentIndex(i)

    # -- dialog wrappers ---------------------------------------------------
    def _start_dir(self):
        return os.path.dirname(self.window.current_path or "") or DINO_FILES_DIR

    def on_open(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self.window, "Open variant .fgm", self._start_dir(), "FGM files (*.fgm)")
        if path:
            self._guard(self.do_open, path)

    def on_new(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self.window, "Pick a template .fgm to base the new variant on",
            self._start_dir(), "FGM files (*.fgm)")
        if path:
            self._guard(self.do_new, path)

    def on_save(self):
        """File > Save / Ctrl+S: saves the ACTIVE tab's document."""
        tab = self.window.tabs.currentWidget()
        if tab is not self.window.scroll and hasattr(tab, "save"):
            return bool(tab.save())
        return self.save_variant_interactive()

    def on_save_as(self):
        """File > Save As / Ctrl+Shift+S: the ACTIVE tab's document. True if written."""
        tab = self.window.tabs.currentWidget()
        if tab is not self.window.scroll and hasattr(tab, "save_as"):
            return bool(tab.save_as())
        start = self._start_dir()
        if self.window.current_path:
            # offer a NEW name beside the original rather than the original itself, so the default
            # action of the dialog is not "overwrite the file I opened"
            stem, ext = os.path.splitext(os.path.basename(self.window.current_path))
            start = os.path.join(start, "%s_edit%s" % (stem, ext or ".fgm"))
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self.window, "Save variant .fgm as", start, "FGM files (*.fgm)")
        if not path:
            return False
        if not os.path.splitext(path)[1]:
            path += ".fgm"          # the dialog does not add it when the user just types a name
        return self._guard(self.do_save_as, path) is not None

    def on_build(self):
        self._guard(self.do_build)

    def _guard(self, fn, *args):
        """Run an action; report failures in the status bar and a message box instead of dying."""
        try:
            return fn(*args)
        except Exception as e:
            self.window.statusBar().showMessage("%s: %s" % (type(e).__name__, e))
            QtWidgets.QMessageBox.critical(self.window, "Variant Editor", "%s: %s" % (type(e).__name__, e))
            return None


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    app = QtWidgets.QApplication(argv)
    theme.apply(app)      # app-level too, so QFileDialog/QMessageBox match the window

    if _FGM_IMPORT_ERROR:
        QtWidgets.QMessageBox.critical(
            None,
            "JWE3 Variant Editor - Configuration Error",
            f"Could not load required modules:\n\n{_FGM_IMPORT_ERROR}\n\n"
            "Please run 'python setup_gui.py' to configure the path to your cobra-tools installation."
        )
        return 1

    window, _controller = start(argv[1:])
    window.show()
    return app.exec_()


def start(args=()):
    """(window, controller), following Blender from now on. Needs a QApplication.

    The window starts without a bridge and never waits for Blender: editing and saving work without
    it, and it connects by itself when there is one. `--from-blender` (the add-on's Edit with
    Sliders button) loads the skin on the model even if it was imported in an earlier session.
    """
    window = VariantEditorWindow(bridge=None)
    controller = EditorController(window, None)
    window.set_blender_connected(False)
    paths = [a for a in args if not a.startswith("-")]
    if paths and os.path.isfile(paths[0]):
        controller.do_open(paths[0])
    controller.load_selected = "--from-blender" in args
    window.follow_blender(BlenderWatch(PreviewBridge()))
    return window, controller


def selftest():
    """Covers the pure path helpers and the controller's do_* methods end to end (fgm_io + UI),
    with a fake bridge. No dialogs, no Blender, no socket."""
    import shutil
    import tempfile

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])   # noqa: F841

    # -- preview asset resolution against the real research folder
    species = previewable_species()
    assert "Baryonyx" in species, species
    # A LayerJSON is what makes a species previewable; the curated Textures/ folder is an OPTIONAL
    # fallback that the packaged software does not ship (masks normally come from the model's own
    # folder). So everything below that needs masks is conditional on it being present.
    paths = preview_paths("Baryonyx", "Female")
    have_textures = paths is not None
    if have_textures:
        mask_dir, mask_prefix, layers_json = paths
        assert os.path.isdir(mask_dir) and os.path.isfile(layers_json), paths
        # NOT pinned to "baryonyx": the folder here is the configured `textures_dir`, which is one
        # folder repointed as you work, so the literal only passed while that was the folder in the
        # config. The check that matters is the next one -- the prefix matches real files.
        assert mask_prefix and mask_prefix == mask_prefix.lower(), mask_prefix
        # the prefix must actually match the mask files on disk, or build silently wires nothing
        assert any(f.startswith(mask_prefix + ".playered_blendweights_")
                   for f in os.listdir(mask_dir)), \
            "mask_prefix does not match the files in %s" % mask_dir
    assert preview_paths("Nosuchsaurus") is None

    class _FakeBridge:
        def __init__(self): self.built = None; self.pushes = 0
        def build_material(self, obj, md, mp, lj, base_diffuse=None, skin_name=None):
            self.built = (obj, md, mp, lj)
            self.skin = (base_diffuse, skin_name)     # variantset build carries the skin through
            return True
        def push(self, model): self.pushes += 1; return True

    def _no_prompt(_parent, label):
        # A modal box in an offscreen selftest blocks forever; an unexpected prompt is a bug here.
        raise AssertionError("unexpected unsaved-work prompt: %s" % label)

    fake = _FakeBridge()
    window = VariantEditorWindow(bridge=fake)
    window.ask_unsaved = _no_prompt
    ctl = EditorController(window, fake)

    # -- open a real shipped variant
    if not os.path.isfile(fgm_io.SAMPLE_FGM):
        print("selftest ok (sample FGM not present on disk, skipped file I/O tests)")
        return

    # The copy keeps a <species>_variant_ name: the editor infers species from the filename, and a
    # generic temp name ("variant_editor_test.fgm") left the species dropdown on whatever came first.
    scratch = tempfile.mkdtemp(prefix="variant_editor_")
    work = os.path.join(scratch, os.path.basename(fgm_io.SAMPLE_FGM))
    shutil.copy(fgm_io.SAMPLE_FGM, work)
    model = ctl.do_open(work)
    assert model.seed == 36, model.seed                       # baryonyx_variant_01_00's real seed
    assert window.model is model and window.current_path == work
    assert window.species_combo.currentText() == "Baryonyx", window.species_combo.currentText()

    # -- edit + save + reload round-trip through the UI
    window.set_field("brightnessBase", 2.75)
    window.set_field("seed", 9)
    ctl.do_save()
    reloaded = fgm_io.load_fgm(work)
    assert reloaded.seed == 9, reloaded.seed
    assert abs(reloaded.brightnessBase - 2.75) < 1e-4, reloaded.brightnessBase
    # values the editor never touched must survive untouched (no clamping, no quantisation)
    assert reloaded.keyColour == [1.0, 1.0, 1.0], reloaded.keyColour
    assert abs(reloaded.paletteOffset - 4.51) < 1e-4, reloaded.paletteOffset

    # -- REGRESSION: Save As from an OPENED file to a BRAND-NEW path must work. This used to throw,
    # because save_fgm edits in place and cannot create a file -- so Save As only ever worked for
    # "New from template", and saving your own separate copy was impossible.
    ctl.do_open(work)
    fresh_out = os.path.join(scratch, "baryonyx_variant_09_09.fgm")
    if os.path.isfile(fresh_out):
        os.remove(fresh_out)
    window.set_field("seed", 123)
    ctl.do_save_as(fresh_out)
    assert os.path.isfile(fresh_out), "Save As did not create the file"
    assert fgm_io.load_fgm(fresh_out).seed == 123
    assert window.current_path == fresh_out
    assert fgm_io.load_fgm(work).seed != 123, "Save As must not also write the original"
    # saving again (now that it exists) goes down the in-place path and still works
    window.set_field("seed", 124)
    ctl.do_save()
    assert fgm_io.load_fgm(fresh_out).seed == 124
    # with nothing open, creating a file from nothing is refused with a clear message
    blank = VariantEditorWindow(bridge=None)
    try:
        EditorController(blank, None).do_save_as(os.path.join(scratch, "nope.fgm"))
    except ValueError as e:
        assert "open a variant" in str(e), str(e)
    else:
        raise AssertionError("saving with no source should be refused")

    # -- New from template -> Save As writes a complete, loadable FGM
    out = os.path.join(scratch, "baryonyx_variant_09_10.fgm")
    if os.path.isfile(out):
        os.remove(out)
    ctl.do_new(fgm_io.SAMPLE_FGM)
    assert window.current_path is None and ctl.template_path == fgm_io.SAMPLE_FGM
    window.set_field("seed", 77)
    ctl.do_save_as(out)
    assert ctl.template_path is None and window.current_path == out
    fresh = fgm_io.load_fgm(out)
    assert fresh.seed == 77, fresh.seed
    assert abs(fresh.paletteStrength - 0.265) < 1e-4, fresh.paletteStrength   # template default

    # -- build wiring passes the resolved asset paths straight through
    window.object_name_edit.setText("models")
    if have_textures:
        assert ctl.do_build() is True
        assert fake.built == ("models", mask_dir, mask_prefix, layers_json), fake.built
        assert fake.pushes >= 1, "a successful build must be followed by a grade push"

    # -- cross-species: a Spinosaurus variant previewed on the Baryonyx model must use BARYONYX
    # textures (the mesh's UVs/masks) while taking its colour from the Spino .fgm
    spino_variant = os.path.join(DINO_FILES_DIR, "Spino Female",
                                 "spinosaurus_female_variant_01_00.fgm")
    if os.path.isfile(spino_variant):
        ctl.do_open(spino_variant)
        assert window.model.seed == 120, window.model.seed        # colour from the Spino file
        window.object_name_edit.setText("baryonyx_female_ob0_L0")  # ... onto the Baryonyx mesh
        if have_textures:
            assert ctl.do_build() is True
            assert fake.built[0] == "baryonyx_female_ob0_L0"
            assert fake.built[2] == "baryonyx", fake.built        # BARYONYX masks, not spinosaurus
            assert "Baryonyx" in fake.built[3], fake.built[3]     # ... and Baryonyx LayerJSON
        else:
            # no curated Textures/: the editor cannot resolve masks for a species whose model it
            # cannot see, and must say so rather than building something wrong
            assert ctl.do_build() is False
            assert "mask" in window.statusBar().currentMessage().lower(), \
                window.statusBar().currentMessage()

    # -- following a Blender File > Import pulls that variant's settings into the open window
    class _ImportBridge(_FakeBridge):
        def __init__(self, path):
            _FakeBridge.__init__(self)
            self.state = {"path": path, "object": "baryonyx_female_ob0_L0",
                          "species": "Baryonyx", "sex": "Female", "serial": 7}
        def last_import(self): return self.state

    ib = _ImportBridge(fgm_io.SAMPLE_FGM)
    w2 = VariantEditorWindow(bridge=ib)
    w2.ask_unsaved = _no_prompt
    c2 = EditorController(w2, ib)
    # a window with nothing open takes the skin that is already on the model
    w2._poll_blender()
    assert w2.current_path == fgm_io.SAMPLE_FGM and w2.model.seed == 36, w2.current_path
    w2.model.seed = 5
    w2._poll_blender()
    assert w2.model.seed == 5, "same serial must not re-trigger"
    w2.load_model(VariantModel.template(), None)
    ib.state = dict(ib.state, serial=8)          # Blender imported something
    w2._poll_blender()
    assert w2.current_path == fgm_io.SAMPLE_FGM, w2.current_path
    assert w2.model.seed == 36, w2.model.seed                     # settings followed across
    assert w2.object_name_edit.text() == "baryonyx_female_ob0_L0"  # and the target object
    # unticking the follow box stops it
    w2.follow_check.setChecked(False)
    ib.state = dict(ib.state, serial=9, path="Z:/nonexistent.fgm")
    w2._poll_blender()
    assert w2.current_path == fgm_io.SAMPLE_FGM, "unticked follow must not load"
    # a bridge with no last_import (older listener) must not raise
    assert VariantEditorWindow(bridge=fake)._safe_last_import() is None

    # -- guard rails: no object name, and no bridge
    window.object_name_edit.setText("")
    assert ctl.do_build() is False
    assert EditorController(VariantEditorWindow(bridge=None), None).do_build() is False

    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
