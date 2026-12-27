"""Phase 3 regressions: preview provenance, skin/species compatibility, evidence labels, targets.

Hermetic: a scratch config directory and scratch mask folders; asset resolution for Build is the
real `resolve_assets` pointed at those folders. No Blender -- the bridge is a recording fake.

Run:  python -m unittest test_preview -v
"""
import os
import shutil
import sys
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
    """The dinosaur's own folder decides. The library holds one sex of most species, and another sex
    has its own scales and colours."""

    def make_layers(self, name):
        open(os.path.join(self.bary, name + ".dinosaurmateriallayers"), "wb").close()

    def resolve(self, sex, **kw):
        with mock.patch.object(pa, "layers_from_file", return_value="made.json") as make:
            return pa.resolve_assets("Baryonyx", sex, model_dir=self.bary, **kw), make

    def path(self, name):
        return os.path.join(self.bary, name + ".dinosaurmateriallayers")

    def test_missing_sex_is_made_from_the_models_folder(self):
        self.make_layers("baryonyx_juvenile_layers")
        res, make = self.resolve("Juvenile")
        make.assert_called_once_with(self.path("baryonyx_juvenile_layers"), "Baryonyx", "juvenile")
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
        self.assertEqual((res["layers_source"], res["layers_note"]), (self.path("baryonyx_juvenile_layers"), ""))

    def test_the_models_own_file_wins_over_the_library(self):
        """A modded Baryonyx has its own layers. The library's are the original's."""
        self.make_layers("baryonyx_female_layers")
        self.assertEqual(self.resolve("Female")[0]["layers_json"], "made.json")

    def test_a_dinosaur_the_library_has_never_seen(self):
        folder = make_masks(os.path.join(self.dir, "New"), "virasaurus")
        open(os.path.join(folder, "virasaurus_layers.dinosaurmateriallayers"), "wb").close()
        with mock.patch.object(pa, "layers_from_file", return_value="made.json"):
            for where in ({"model_dir": folder}, {"fgm_path": os.path.join(folder, "virasaurus_variant_01_00.fgm")}):
                res = pa.resolve_assets("Virasaurus", "Female", **where)
                self.assertEqual((res["mask_prefix"], res["layers_json"]), ("virasaurus", "made.json"))

    def test_several_dinosaurs_in_one_folder(self):
        for name in ("albertosaurus", "baryonyx_juvenile", "spinosaurus", "spinosaurusjwr"):
            make_masks(self.bary, name)
            self.make_layers(name + "_layers")
        self.make_layers("baryonyx_layers")
        for mesh, masks, layers in (
                ("baryonyx_female_L0: ", "baryonyx", "baryonyx_layers"),
                ("baryonyx_juvenile_L0: ", "baryonyx_juvenile", "baryonyx_juvenile_layers"),
                ("spinosaurus_female_L0: ", "spinosaurus", "spinosaurus_layers"),
                ("spinosaurusjwr_female_L0: ", "spinosaurusjwr", "spinosaurusjwr_layers")):
            self.assertEqual(pa.detect_mask_prefix(self.bary, mesh), masks)
            self.assertEqual(pa.layers_file([self.bary], mesh, own=self.bary), self.path(layers))
        self.assertIsNone(pa.layers_file([self.bary], "pyroraptor_female_L0: fur", own=self.bary))

    def test_another_folder_must_hold_the_same_dinosaur(self):
        self.make_layers("baryonyx_layers")
        self.assertIsNone(pa.layers_file([self.bary], "testy_L0: "))
        self.assertIsNotNone(pa.layers_file([self.bary], "testy_L0: ", own=self.bary))

    def test_what_is_missing_is_said_by_name(self):
        folder = os.path.join(self.dir, "Empty")
        os.makedirs(folder)
        fgm = os.path.join(folder, "virasaurus_variant_01_00.fgm")
        with self.assertRaisesRegex(pa.AssetError, "skin textures of Virasaurus are missing.*playered_blendweights"):
            pa.resolve_assets("Virasaurus", "Female", fgm_path=fgm)
        make_masks(folder, "virasaurus")
        with mock.patch.object(pa, "generate_layers_json", side_effect=pa.AssetError("no game")), \
                self.assertRaisesRegex(pa.AssetError, "layer list of Virasaurus is missing.*dinosaurmateriallayers"):
            pa.resolve_assets("Virasaurus", "Female", fgm_path=fgm)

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


class WhichMesh(unittest.TestCase):
    """A skin goes on the body, not on whatever cobra-tools left active after the import."""
    SPINO = ["spinosaurus_juvenile_L%d: " % n for n in range(6)]
    DEINO = ["deinonychus_female_L0: fur", "deinonychus_female_L1: fur"]

    def test_the_hidden_straps_are_not_a_choice(self):
        straps = "spinosaurus_juvenile_airliftstraps_L5: airliftstraps"
        self.assertEqual(pa.body_for(self.SPINO, straps, False, "Spinosaurus", "Juvenile"), self.SPINO[0])
        # a dinosaur nobody has heard of, and a skin made for another one
        self.assertEqual(pa.body_for(["testy_L0: "], "testy_airliftstraps_L5: airliftstraps", False, "Virasaurus"),
                         "testy_L0: ")

    def test_a_visible_choice_wins_over_the_skins_own_species(self):
        both = self.SPINO + self.DEINO
        self.assertEqual(pa.body_for(both, self.DEINO[0], True, "Spinosaurus"), self.DEINO[0])
        self.assertEqual(pa.body_for(both, self.SPINO[2], True, "Spinosaurus"), self.SPINO[2])
        for part in ("deinonychus_female_L0: fur_fin", "deinonychus_female_airliftstraps_L0: airliftstraps"):
            self.assertEqual(pa.body_for(both, part, True, "Spinosaurus"), self.DEINO[0])
        # left over from the last import: the skin's own dinosaur is in the scene, so use that
        self.assertEqual(pa.body_for(both, "deinonychus_female_airliftstraps_L5: airliftstraps", False,
                                     "Spinosaurus"), self.SPINO[0])

    def test_a_juvenile_is_not_its_parent(self):
        both = ["tyrannosaurusrex_L0: ", "tyrannosaurusrex_juvenile_L0: "]
        straps = "tyrannosaurusrex_juvenile_airliftstraps_L0: airliftstraps"
        self.assertEqual(pa.body_for(both, straps, True, "TyrannosaurusRex"), both[1])

    def test_something_else_selected(self):
        self.assertEqual(pa.body_for(self.SPINO, "Cube", True, "Spinosaurus", "Juvenile"), self.SPINO[0])
        self.assertEqual(pa.body_for(self.SPINO, None, False, "Spinosaurus"), self.SPINO[0])
        self.assertIsNone(pa.body_for([], "Cube", True, "Spinosaurus"))


class SpeciesFromAFolder(Scratch):
    """What Generate LayerJSON and `export_layers.py <folder>` call a folder."""

    def name(self, folder, layers=None):
        pa.vendor_path()
        import export_layers
        path = os.path.join(self.dir, *folder.split("/"))
        os.makedirs(path, exist_ok=True)
        if layers:
            open(os.path.join(path, layers + ".dinosaurmateriallayers"), "w").close()
        return export_layers.species_sex_from_path(path)

    def test_sex_in_the_folder_name(self):
        for folder in ("Spinosaurus_Juvenile", "Spinosaurus Juvenile", "Spinosaurus/Juvenile"):
            self.assertEqual(self.name(folder), ("Spinosaurus", "Juvenile"))

    def test_a_renamed_folder_follows_the_games_file(self):
        self.assertEqual(self.name("Testy", "spinosaurus_juvenile_layers"), ("Spinosaurus", "Juvenile"))
        self.assertEqual(self.name("Trex Male", "tyrannosaurusrex_male_layers"), ("Tyrannosaurusrex", "Male"))

    def test_the_folder_fills_in_what_the_file_leaves_out(self):
        self.assertEqual(self.name("SpinosaurusJWR/Female", "spinosaurusjwr_layers"), ("SpinosaurusJWR", "Female"))
        self.assertEqual(self.name("Lokiceratops/Male", "lokiceratops_layers"), ("Lokiceratops", "Male"))
        self.assertEqual(self.name("Distortus Rex", "distortusrex_layers"), ("Distortus Rex", "Female"))


@need(VARIANT_A)
class BlenderComesAndGoes(Scratch):
    """Nobody has to start things in order, press Reconnect, or press Build after an import."""

    def setUp(self):
        super().setUp()
        qapp()
        import variant_editor
        self.on_model = shutil.copy2(VARIANT_A, os.path.join(self.bary, "baryonyx_variant_01_00.fgm"))
        self.fake = FakeBridge()
        self.watch = mock.Mock(state=None, bridge=self.fake)
        with mock.patch.object(variant_editor, "BlenderWatch", return_value=self.watch):
            self.w, self.ctl = variant_editor.start([])
        self.w.ask_unsaved = lambda *_a: (_ for _ in ()).throw(AssertionError("prompt"))

    def tearDown(self):
        self.w.ask_unsaved = lambda *_a: "discard"
        self.w.close()
        self.watch.stop.assert_called_once_with()
        super().tearDown()

    def blender(self, serial=0, session=1, path=None, obj="baryonyx_female_L0: "):
        self.watch.state = {"path": path, "object": obj if path else None, "serial": serial, "session": session}
        self.w._poll_blender()

    def closed(self):
        self.watch.state = False
        self.w._poll_blender()

    def slide(self, value):
        self.w.set_field("brightnessBase", value)
        self.assertTrue(self.w._push_timer.isActive())
        self.w._push_now()
        return self.fake.pushes

    def test_opened_before_blender(self):
        self.w._poll_blender()
        self.closed()
        self.assertIn("not connected", self.w.blender_label.text())
        self.blender()
        self.assertIn("Blender: connected", self.w.blender_label.text())
        self.assertIs(self.ctl.bridge, self.fake)
        self.closed()
        self.assertIsNone(self.ctl.bridge)

    def test_an_import_made_before_the_editor_opened_can_be_tuned_at_once(self):
        self.blender(4, path=self.on_model)
        self.assertEqual(self.w.current_path, self.on_model)
        self.assertFalse(self.w._push_timer.isActive(), "Blender already shows it")
        self.assertEqual(self.slide(1.5), ["baryonyx_female_L0: "])
        self.assertEqual(self.fake.builds, [])
        self.assertNotIn("press Build", self.w.target_label.text())

    def test_a_file_opened_first_is_kept(self):
        other = shutil.copy2(VARIANT_A, os.path.join(self.bary, "baryonyx_variant_01_07.fgm"))
        self.ctl.do_open(other)
        self.blender(4, path=self.on_model)
        self.assertEqual((self.w.current_path, self.w.object_name_edit.text()), (other, ""))
        self.assertEqual(self.slide(1.5), [], "it is not the skin on that model")

    def test_the_same_file_goes_straight_to_its_model(self):
        self.ctl.do_open(self.on_model)
        self.blender(4, path=self.on_model)
        self.assertEqual(self.slide(1.5), ["baryonyx_female_L0: "])

    def test_the_first_import_after_blender_restarts_is_not_taken_for_an_old_one(self):
        self.blender(1, path=self.on_model)
        self.closed()
        self.w.variant_doc.mark_saved()
        self.assertIsNone(self.fake._object)
        self.blender(0, session=2)
        second = shutil.copy2(VARIANT_A, os.path.join(self.bary, "baryonyx_variant_01_07.fgm"))
        self.blender(1, session=2, path=second)
        self.assertEqual(self.w.current_path, second)

    def test_build_finds_the_model_by_itself(self):
        self.ctl.do_open(self.on_model)
        self.blender()
        self.fake.selected = lambda: {"object": "baryonyx_female_L0: ", "live": False}
        self.assertTrue(self.ctl.do_build())
        self.assertEqual(self.fake.builds[-1]["object"], "baryonyx_female_L0: ")

    def test_a_dinosaur_the_library_does_not_know(self):
        folder = make_masks(os.path.join(self.dir, "New"), "virasaurus")
        fgm = shutil.copy2(VARIANT_A, os.path.join(folder, "virasaurus_variant_01_00.fgm"))
        open(os.path.join(folder, "virasaurus_layers.dinosaurmateriallayers"), "wb").close()
        with mock.patch.object(pa, "layers_from_file", return_value="made.json"):
            self.ctl.do_open(fgm)
            self.assertEqual(self.w.species_combo.currentText(), "Virasaurus")
            self.assertEqual((self.w._layers_json("Virasaurus"), self.w._mask_dir("Virasaurus")),
                             ("made.json", folder))


class SeveralBlenders(unittest.TestCase):
    def test_each_one_gets_its_own_port(self):
        import blender_listener as bl
        with mock.patch.object(bl, "PORT", 18990), mock.patch.object(bl, "_port", None):
            first = bl._listen()
            try:
                one = bl._port
                second = bl._listen()
                try:
                    self.assertNotEqual(one, bl._port)
                finally:
                    second.close()
            finally:
                first.close()

    def test_the_link_answers_without_a_thread(self):
        """Blender 4.5 crashes during operators when any other Python thread is running."""
        import threading
        import blender_listener as bl
        import preview_bridge
        with mock.patch.object(bl, "PORT", 19090), mock.patch.object(bl, "_port", None), \
                mock.patch.object(bl, "_server_sock", None):
            before = threading.active_count()
            bl._server_sock = sock = bl._listen()
            self.assertEqual(threading.active_count(), before)
            self.assertEqual(bl._drain_queue(), bl.DRAIN_INTERVAL, "nobody is waiting")
            silent = preview_bridge.socket.create_connection((bl.HOST, bl._port))
            silent.close()                                    # connects and hangs up
            answers = []
            asker = threading.Thread(target=lambda: answers.append(
                preview_bridge.PreviewBridge(port=bl._port).connect()))
            asker.start()                                     # the editor's side, not Blender's
            for _ in range(200):
                bl._drain_queue()
                if not asker.is_alive():
                    break
                asker.join(0.01)
            sock.close()
        self.assertEqual(answers, [True])

    def test_the_editor_opened_from_blender_talks_to_that_blender(self):
        import subprocess
        env = dict(os.environ, JWE3_BRIDGE_PORT="8993")
        out = subprocess.run([sys.executable, "-c", "import preview_bridge as p; print(p.PreviewBridge().port)"],
                             env=env, cwd=os.path.dirname(os.path.abspath(pa.__file__)),
                             capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "8993", out.stderr)


class FurMask(unittest.TestCase):
    def test_an_unknown_folder_is_no_crash(self):
        pa.vendor_path()
        import variant_parts
        self.assertIsNone(variant_parts._fur_mask_png(""))
        self.assertIsNone(variant_parts._fur_mask_png(None))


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

    def adopt(self, name):
        self._object = name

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


class Gradients(unittest.TestCase):
    def test_each_gradient_status_has_its_own_honest_label(self):
        qapp()
        from editor_ui import VariantEditorWindow
        w = VariantEditorWindow(bridge=None)
        seen = {}
        cases = {"measured": dict(status="measured", note=None),
                 "calculated": dict(status="calculated", note=None),
                 "contradicted": dict(status="calculated", note="a saved capture differs"),
                 "off": dict(status="off", note=None)}
        for name, found in cases.items():
            with mock.patch.object(VariantEditorWindow, "_gradient_status", return_value=found):
                w._refresh_badge()
            seen[name] = (w.badge_label.text(), w.badge_label.toolTip())
        w.close()
        self.assertEqual(len({t for t, _ in seen.values()}), len(cases), seen)
        self.assertIn("a saved capture differs", seen["contradicted"][1])
        self.assertIn("Seed 0", seen["off"][1])
        for name in ("measured", "calculated"):
            self.assertIn("gradient only", seen[name][1], "must not promise the whole preview")

    def test_a_seed_nobody_captured_shows_its_gradient(self):
        from palette_preview import ramp
        from preview_bridge import model_to_block
        from variant_model import VariantModel
        with mock.patch("coeff_store.rows", return_value={}):
            block = model_to_block(VariantModel(seed=191, complexity=2))
        self.assertTrue(block["gradientEnabled"])
        self.assertGreater(len(set(ramp(block, steps=32))), 1)

    def test_seed_zero_has_no_gradient_like_the_game(self):
        from preview_bridge import model_to_block
        from variant_model import VariantModel
        self.assertFalse(model_to_block(VariantModel(seed=0, complexity=2))["gradientEnabled"])


if __name__ == "__main__":
    unittest.main()
