"""Phase 3 regressions: preview provenance, skin/species compatibility, evidence labels, targets.

Hermetic: a scratch config directory and scratch mask folders; asset resolution for Build is the
real `resolve_assets` pointed at those folders. No Blender -- the bridge is a recording fake.

Run:  python -m unittest test_preview -v
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import preview_assets as pa  # noqa: E402
from test_saves import VARIANT_A, need, qapp  # noqa: E402


def make_masks(folder, prefix):
    os.makedirs(folder, exist_ok=True)
    for ch in "RGBA":
        open(os.path.join(folder, "%s.playered_blendweights_[00]_%s.png" % (prefix, ch)), "wb").close()
    return folder


class Scratch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="jwe3_preview_")
        self.cfg = os.path.join(self.dir, "cfg")
        os.makedirs(self.cfg)
        self.env = mock.patch.dict(os.environ, {"JWE3_CONFIG_DIR": self.cfg})
        self.env.start()
        self.deino = make_masks(os.path.join(self.dir, "Deinosuchus", "Female"), "deinosuchus_female")
        self.bary = make_masks(os.path.join(self.dir, "Baryonyx", "Female"), "baryonyx")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def configure_textures(self, folder):
        import jwe3_config
        jwe3_config.set_textures_dir(folder)


@need(VARIANT_A)
class SkinLayerSettings(unittest.TestCase):
    """Blender must get the layer settings the saved file would give the game."""

    def setUp(self):
        import fgm_io
        self.model = fgm_io.load_fgm(VARIANT_A)

    def test_block_carries_the_files_settings(self):
        import skin_layers
        from preview_bridge import model_to_block
        sent = model_to_block(self.model)["layerSettings"]
        saved = skin_layers.read_skin(VARIANT_A)
        self.assertEqual(len(saved), 16 * 8)
        self.assertEqual(set(sent), set(saved))
        for name, value in saved.items():
            self.assertAlmostEqual(sent[name][0], value[0], places=5, msg=name)

    def test_unsaved_slider_edits_are_sent_and_survive_undo(self):
        from preview_bridge import model_to_block
        from variant_model import VariantModel
        self.model.layerColourWeights[2] = .125
        restored = VariantModel.from_dict(self.model.to_dict())
        self.assertEqual(model_to_block(restored)["layerSettings"]["u_globalColourWeight3"], [.125])
        self.assertEqual(restored.layerSettings, self.model.layerSettings)

    def test_new_from_template_keeps_the_templates_hidden_settings(self):
        """Save As copies the remap rows and enable flags from the template, so preview them too."""
        qapp()
        import skin_layers
        import variant_editor
        from editor_ui import VariantEditorWindow
        window = VariantEditorWindow(bridge=None)
        window.ask_unsaved = lambda *_a: "discard"
        try:
            variant_editor.EditorController(window, None).do_new(VARIANT_A)
            self.assertEqual(window.model.layerSettings, skin_layers.read_skin(VARIANT_A))
            self.assertEqual(window.model.layerColourWeights, [1.0] * 16)
        finally:
            window.close()


class MaskResolution(Scratch):
    def test_configured_folder_only_answers_for_its_own_species(self):
        self.configure_textures(self.deino)
        folder, source, note = pa.mask_source_for("Deinosuchus")
        self.assertEqual((folder, source), (self.deino, "configured texture folder"))
        folder, source, note = pa.mask_source_for("Baryonyx")
        self.assertIsNone(folder)
        self.assertIn("deinosuchus_female masks, not Baryonyx", note)
        with self.assertRaises(pa.AssetError) as ctx:
            pa.resolve_assets("Baryonyx", "Female", allow_generate=False)
        self.assertIn("not Baryonyx", str(ctx.exception))

    def test_unknown_mesh_species_is_an_error_not_a_guess(self):
        self.configure_textures(self.deino)
        with self.assertRaises(pa.AssetError) as ctx:
            pa.resolve_assets(None, allow_generate=False)
        self.assertIn("cannot tell which species", str(ctx.exception))

    def test_model_folder_wins_and_provenance_is_reported(self):
        self.configure_textures(self.deino)
        res = pa.resolve_assets("Baryonyx", "Female", model_dir=self.bary, allow_generate=False)
        self.assertEqual((res["mask_dir"], res["mask_prefix"]), (self.bary, "baryonyx"))
        self.assertEqual(res["mask_source"], "the model's own folder")
        self.assertTrue(res["layers_json"])

    def test_species_key(self):
        for a, b in (("indominus_rex_female", "IndominusRex"), ("baryonyx", "Baryonyx"),
                     ("Herrerasaurus_Male", "herrerasaurus"), ("tyrannosaurus rex", "TyrannosaurusRex")):
            self.assertTrue(pa.masks_match_species(a, b), (a, b))
        self.assertFalse(pa.masks_match_species("deinosuchus_female", "Baryonyx"))
        self.assertIsNone(pa.masks_match_species(None, "Baryonyx"))


class LayersFollowTheSex(Scratch):
    """The library holds one sex of most species. Another sex has its own scales and colours."""

    def make_layers(self, name):
        open(os.path.join(self.bary, name + ".dinosaurmateriallayers"), "wb").close()

    def resolve(self, sex, **kw):
        with mock.patch.object(pa, "generate_layers_json", return_value="made.json") as make:
            return pa.resolve_assets("Baryonyx", sex, model_dir=self.bary, **kw), make

    def test_missing_sex_is_made_from_the_models_folder(self):
        self.make_layers("baryonyx_juvenile_layers")
        res, make = self.resolve("Juvenile")
        make.assert_called_once_with("Baryonyx", "Juvenile", folder=self.bary)
        self.assertEqual((res["layers_json"], res["layers_note"]), ("made.json", ""))

    def test_a_file_without_a_sex_in_its_name_belongs_to_the_model_beside_it(self):
        self.make_layers("baryonyx_layers")
        self.assertEqual(self.resolve("Male")[0]["layers_json"], "made.json")

    def test_another_sexs_layers_are_never_used_silently(self):
        for prepare in (lambda: None, lambda: self.make_layers("baryonyx_female_layers")):
            prepare()
            res, make = self.resolve("Male")
            make.assert_not_called()
            self.assertEqual(os.path.basename(res["layers_json"]), "Baryonyx_Female.json")
            self.assertIn("Female layers on a Male", res["layers_note"])

    def test_looking_without_building_makes_nothing_but_still_says_so(self):
        self.make_layers("baryonyx_juvenile_layers")
        res, make = self.resolve("Juvenile", allow_generate=False)
        make.assert_not_called()
        self.assertIn("Juvenile", res["layers_note"])

    def test_the_right_sex_needs_no_note(self):
        res, make = self.resolve("Female")
        make.assert_not_called()
        self.assertEqual(res["layers_note"], "")

    def test_male_is_not_found_inside_female(self):
        pa.vendor_path()
        import layer_chain
        self.make_layers("baryonyx_female_layers")
        self.make_layers("baryonyx_male_layers")
        for sex in ("Male", "Female"):
            self.assertIn("_%s_" % sex.lower(), os.path.basename(layer_chain.find_layers_file(self.bary, sex)))


class FakeBridge:
    def __init__(self):
        self.builds, self.pushes, self._object, self.last_error = [], [], None, None
        self.fail = None

    def build_material(self, obj, md, mp, lj, base_diffuse=None, skin_name=None):
        if self.fail:
            self.last_error = self.fail
            return False
        self.builds.append({"object": obj, "mask_dir": md, "prefix": mp, "diffuse": base_diffuse,
                            "skin": skin_name})
        self._object = obj
        return True

    def push(self, model, object_name=None):
        self.pushes.append(object_name)
        return True


@need(VARIANT_A)
class Skins(Scratch):
    def setUp(self):
        super().setUp()
        qapp()
        import variant_editor
        from editor_ui import VariantEditorWindow
        self.fake = FakeBridge()
        self.w = VariantEditorWindow(bridge=self.fake)
        self.w.ask_unsaved = lambda *_a: (_ for _ in ()).throw(AssertionError("prompt"))
        self.ctl = variant_editor.EditorController(self.w, self.fake)
        self.variant = shutil.copy2(VARIANT_A, os.path.join(self.bary, "baryonyx_variant_01_00.fgm"))
        self.ctl.do_open(self.variant)

    def tearDown(self):
        self.w.ask_unsaved = lambda *_a: "discard"
        self.w.close()
        super().tearDown()

    def skin(self, species, name="deinosuchus_variantset_01.fgm"):
        self.ctl.variantset = {"path": os.path.join(self.dir, name),
                               "base_diffuse": os.path.join(self.dir, "skin.png"), "species": species}
        self.ctl.refresh_preview_info()

    def test_other_species_skin_is_never_applied_and_is_cleared(self):
        self.skin("Deinosuchus")
        self.w.object_name_edit.setText("baryonyx_female_ob0_L0")   # cleared as soon as it is known
        self.assertIsNone(self.ctl.variantset)
        self.assertIn("cleared", self.w.statusBar().currentMessage())
        self.assertTrue(self.ctl.do_build())
        self.assertIsNone(self.fake.builds[-1]["diffuse"], "a Deinosuchus skin reached a Baryonyx mesh")
        # ...and at Build time too, for a skin adopted while the target already named the mesh
        self.skin("Deinosuchus")
        self.assertTrue(self.ctl.do_build())
        self.assertIsNone(self.fake.builds[-1]["diffuse"])
        self.assertIn("not Baryonyx -- cleared", self.w.statusBar().currentMessage())

    def test_species_change_clears_incompatible_skin(self):
        self.skin("Baryonyx", "baryonyx_variantset_01.fgm")
        self.assertTrue(self.w.skin_clear_button.isEnabled())
        self.w.object_name_edit.setText("spinosaurus_female_ob0_L0")
        self.assertIsNone(self.ctl.variantset)
        self.assertIn("not Spinosaurus", self.w.statusBar().currentMessage())
        self.assertFalse(self.w.skin_clear_button.isEnabled())

    def test_same_species_skin_survives_colour_edits_and_variant_reopen(self):
        self.skin("Baryonyx", "baryonyx_variantset_01.fgm")
        self.w.object_name_edit.setText("baryonyx_female_ob0_L0")
        self.w.set_field("seed", 12)
        self.w.ask_unsaved = lambda *_a: "discard"
        self.ctl.do_open(self.variant)
        self.assertIsNotNone(self.ctl.variantset)
        self.assertTrue(self.ctl.do_build())
        self.assertEqual(self.fake.builds[-1]["diffuse"], os.path.join(self.dir, "skin.png"))
        self.assertEqual(self.fake.builds[-1]["skin"], "baryonyx_variantset_01.fgm")

    def test_unknown_skin_species_is_refused_not_assumed(self):
        self.skin(None, "mystery.fgm")
        self.w.object_name_edit.setText("baryonyx_female_ob0_L0")
        self.assertTrue(self.ctl.do_build())
        self.assertIsNone(self.fake.builds[-1]["diffuse"])
        self.assertIn("cannot tell which species", self.w.statusBar().currentMessage())
        self.assertIn("UNKNOWN", self.w.skin_label.text())

    def test_clear_skin_action(self):
        self.skin("Baryonyx", "baryonyx_variantset_01.fgm")
        self.w.skin_clear_button.click()
        self.assertIsNone(self.ctl.variantset)
        self.assertIn("none", self.w.skin_label.text())

    def test_provenance_rows_and_build_failure_reason(self):
        self.w.object_name_edit.setText("baryonyx_female_ob0_L0")
        self.assertIn("Baryonyx", self.w.target_label.text())
        self.assertIn("from the mesh name", self.w.target_label.text())
        self.assertIn("baryonyx", self.w.masks_label.text())
        self.assertIn("the .fgm's folder", self.w.masks_label.text())
        self.fake.fail = "no mesh object matching 'baryonyx_female_ob0_L0'"
        self.assertFalse(self.ctl.do_build())
        self.assertIn("no mesh object matching", self.w.statusBar().currentMessage())
        self.fake.fail = None
        self.assertTrue(self.ctl.do_build())
        self.assertEqual(self.fake.pushes[-1], "baryonyx_female_ob0_L0")
        self.w.object_name_edit.setText("spinosaurus_female_ob0_L0")
        self.assertIn("last built on", self.w.target_label.text())

    def test_wrong_species_texture_folder_blocks_build_with_reason(self):
        self.configure_textures(self.deino)
        self.w.object_name_edit.setText("baryonyx_female_ob0_L0")
        with mock.patch.object(self.w, "current_path", None):
            self.assertFalse(self.ctl.do_build())
        self.assertIn("not Baryonyx", self.w.statusBar().currentMessage())
        self.assertEqual(self.fake.builds, [])


class Badges(unittest.TestCase):
    def test_each_coefficient_status_has_a_distinct_honest_label(self):
        qapp()
        from editor_ui import VariantEditorWindow
        w = VariantEditorWindow(bridge=None)
        seen = {}
        cases = {"measured": dict(status="measured", source_complexity=1, uncertain=None),
                 "reconstructed": dict(status="reconstructed", source_complexity=1, uncertain=None),
                 "uncertain": dict(status="reconstructed", source_complexity=0,
                                   uncertain="only complexity 0 is measured"),
                 "missing": dict(status="missing", source_complexity=None, uncertain=None),
                 "invalid": dict(status="invalid", source_complexity=None, uncertain=None),
                 "conflict": dict(status="conflict", source_complexity=1, uncertain=None)}
        for name, found in cases.items():
            with mock.patch.object(VariantEditorWindow, "_gradient_status", return_value=found):
                w._refresh_badge()
            seen[name] = (w.badge_label.text(), w.badge_label.toolTip())
        self.assertEqual(len({t for t, _ in seen.values()}), len(cases), seen)
        self.assertNotIn("flat", seen["reconstructed"][1])
        self.assertIn("uncertain", seen["uncertain"][0])
        self.assertIn("only complexity 0", seen["uncertain"][1])
        self.assertIn("disputed", seen["conflict"][0])
        self.assertIn("coefficients only", seen["measured"][1], "must not promise the whole preview")
        w.close()


if __name__ == "__main__":
    unittest.main()
