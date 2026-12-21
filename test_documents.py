"""Phase 2 regressions: dirty state, unsaved-work prompts, active-tab saves and undo/redo.

Runs against temp COPIES of real extracted FGMs (same fixtures as test_saves). No modal dialog is
ever shown: every window gets a scripted `ask_unsaved` that records what it was asked.

Run:  python -m unittest test_documents -v
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import document_state as ds  # noqa: E402
from test_saves import (LAYER, PATTERN_A, PATTERN_B, VARIANT_A, VARIANT_B, need,  # noqa: E402
                        qapp)


class Scripted:
    """An ask_unsaved stand-in: answers from a list and records every question."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, _parent, label):
        self.asked.append(label)
        if not self.answers:
            raise AssertionError("unexpected unsaved-work prompt: %s" % label)
        return self.answers.pop(0)


@need(VARIANT_A, VARIANT_B, PATTERN_A, PATTERN_B, LAYER)
class Documents(unittest.TestCase):
    def setUp(self):
        qapp()
        import fgm_io
        import variant_editor
        from editor_ui import VariantEditorWindow
        self.fgm_io = fgm_io
        self.dir = tempfile.mkdtemp(prefix="jwe3_docs_")
        self.a, self.b = (shutil.copy2(p, self.dir) for p in (VARIANT_A, VARIANT_B))
        self.pa, self.pb = (shutil.copy2(p, self.dir) for p in (PATTERN_A, PATTERN_B))
        self.layer = shutil.copy2(LAYER, self.dir)
        self.w = VariantEditorWindow(bridge=None)
        self.w.ask_unsaved = Scripted()
        self.ctl = variant_editor.EditorController(self.w, None)
        self.pt, self.mt = self.w.pattern_tab, self.w.material_fgm_tab
        self.pt.note.setText("")

    def tearDown(self):
        self.w.ask_unsaved = lambda *_a: ds.DISCARD
        self.w.close()
        self.w.deleteLater()
        shutil.rmtree(self.dir, ignore_errors=True)

    def bytes_of(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def dirty_markers(self):
        return [self.w.tabs.tabText(i) for i in range(self.w.tabs.count())
                if self.w.tabs.tabText(i).endswith("*")]

    # -- dirty state ------------------------------------------------------------------------
    def test_opening_viewing_and_switching_never_dirties_or_writes(self):
        self.ctl.do_open(self.a)
        self.pt.load(self.pa)
        self.mt.load_path(self.layer)
        before = [self.bytes_of(p) for p in (self.a, self.pa, self.layer)]
        for i in range(self.w.tabs.count()):
            self.w.tabs.setCurrentIndex(i)
        self.w.refresh_widgets()
        self.pt._push()
        self.pt._pull()                      # 8-bit swatch + %.6g text round trip
        self.mt._populate()
        self.assertEqual(self.dirty_markers(), [])
        self.assertFalse(self.w.isWindowModified())
        self.assertEqual([d.is_dirty() for d, _l, _s in self.w.documents()], [False] * 3)
        self.assertEqual(before, [self.bytes_of(p) for p in (self.a, self.pa, self.layer)])
        self.assertEqual(self.w.ask_unsaved.asked, [])

    def test_edit_marks_dirty_save_clears_failed_save_does_not(self):
        self.ctl.do_open(self.a)
        self.w.set_field("seed", 77)
        self.assertTrue(self.w.variant_doc.is_dirty())
        self.assertEqual(self.dirty_markers(), ["Variant *"])
        self.assertTrue(self.w.isWindowModified())
        with mock.patch.object(self.fgm_io, "save_fgm", side_effect=OSError("disk full")), \
                mock.patch("variant_editor.QtWidgets.QMessageBox.critical"):
            self.assertFalse(self.ctl.on_save())
        self.assertTrue(self.w.variant_doc.is_dirty(), "a failed save must not clear dirty state")
        self.assertTrue(self.ctl.on_save())
        self.assertFalse(self.w.variant_doc.is_dirty())
        self.assertEqual(self.dirty_markers(), [])

    def test_set_field_keeps_the_exact_value(self):
        self.ctl.do_open(self.a)
        self.w.set_field("keyThreshold", 0.123456)
        self.assertEqual(self.w.model.keyThreshold, 0.123456, "the 3-decimal spin box must not round it")

    # -- prompts ----------------------------------------------------------------------------
    def test_open_over_dirty_variant_cancel_keeps_everything(self):
        self.ctl.do_open(self.a)
        self.w.set_field("seed", 5)
        self.w.ask_unsaved = Scripted(ds.CANCEL)
        self.assertIsNone(self.ctl.do_open(self.b))
        self.assertEqual(self.w.current_path, self.a)
        self.assertEqual(self.w.model.seed, 5)
        self.assertTrue(self.w.variant_doc.is_dirty())
        self.assertEqual(len(self.w.ask_unsaved.asked), 1)

    def test_open_over_dirty_variant_discard_and_save(self):
        self.ctl.do_open(self.a)
        original_seed = self.fgm_io.load_fgm(self.a).seed
        self.w.set_field("seed", 5)
        self.w.ask_unsaved = Scripted(ds.DISCARD)
        self.ctl.do_open(self.b)
        self.assertEqual(self.w.current_path, self.b)
        self.assertEqual(self.fgm_io.load_fgm(self.a).seed, original_seed, "discard must not save")
        self.assertEqual(self.w.variant_doc.stack.count(), 0, "replacement clears history")
        self.w.set_field("seed", 6)
        self.w.ask_unsaved = Scripted(ds.SAVE)
        self.ctl.do_open(self.a)
        self.assertEqual(self.fgm_io.load_fgm(self.b).seed, 6, "save must write before replacing")
        self.assertEqual(self.w.current_path, self.a)

    def test_failed_save_in_prompt_cancels_the_replacement(self):
        self.ctl.do_open(self.a)
        self.w.set_field("seed", 5)
        self.w.ask_unsaved = Scripted(ds.SAVE)
        with mock.patch.object(self.fgm_io, "save_fgm", side_effect=OSError("locked")), \
                mock.patch("variant_editor.QtWidgets.QMessageBox.critical"):
            self.assertIsNone(self.ctl.do_open(self.b))
        self.assertEqual(self.w.current_path, self.a)
        self.assertEqual(self.w.model.seed, 5)

    def test_new_and_pattern_clear_and_material_open_prompt(self):
        self.ctl.do_open(self.a)
        self.w.set_field("seed", 5)
        self.w.ask_unsaved = Scripted(ds.CANCEL)
        self.assertIsNone(self.ctl.do_new(self.a))
        self.assertEqual(self.w.model.seed, 5)

        self.pt.load(self.pa)
        self.pt._rows[("colour", 0)]._value = [0.1, 0.2, 0.3]
        self.pt._on_slot_edit("colour", 0)
        self.assertTrue(self.pt.doc.is_dirty())
        self.w.ask_unsaved = Scripted(ds.CANCEL, ds.CANCEL)
        self.assertFalse(self.pt.clear())
        self.assertEqual(self.pt.path, self.pa)
        self.assertFalse(self.pt.load(self.pb))
        self.assertEqual(self.pt.path, self.pa)

        self.mt.load_path(self.layer)
        self.mt.attrs.item(0, 1).setText("0.5" if self.mt.attrs.item(0, 1).text() != "0.5" else "0.25")
        self.assertTrue(self.mt.doc.is_dirty(), "uncommitted cell text is unsaved work")
        self.w.ask_unsaved = Scripted(ds.CANCEL)
        self.assertIsNone(self.ctl.do_open(self.layer))

    def test_close_with_several_dirty_tabs(self):
        self.ctl.do_open(self.a)
        self.w.set_field("seed", 5)
        self.pt.load(self.pa)
        self.pt._rows[("colour", 0)]._value = [0.1, 0.2, 0.3]
        self.pt._on_slot_edit("colour", 0)
        self.w.show()
        # Discard the variant, then Cancel on the pattern: nothing may close
        self.w.ask_unsaved = Scripted(ds.DISCARD, ds.CANCEL)
        self.assertFalse(self.w.close())
        self.assertEqual(len(self.w.ask_unsaved.asked), 2)
        self.assertTrue(self.w.isVisible())
        # A Save that fails stops at that document; later ones are not asked
        self.w.ask_unsaved = Scripted(ds.SAVE)
        self.w.save_variant = lambda: False
        self.assertFalse(self.w.close())
        self.assertEqual(len(self.w.ask_unsaved.asked), 1)
        # Discard all: closes
        self.w.ask_unsaved = Scripted(ds.DISCARD, ds.DISCARD)
        self.assertTrue(self.w.close())

    # -- active-tab save routing ------------------------------------------------------------
    def test_save_shortcuts_target_the_active_tab(self):
        self.ctl.do_open(self.a)
        self.pt.load(self.pa)
        with mock.patch.object(self.pt, "save", return_value=True) as psave, \
                mock.patch.object(self.ctl, "save_variant_interactive", return_value=True) as vsave:
            self.w.tabs.setCurrentWidget(self.pt)
            self.w.act_save.trigger()
            self.assertEqual((psave.call_count, vsave.call_count), (1, 0))
            self.w.tabs.setCurrentWidget(self.w.scroll)
            self.w.act_save.trigger()
            self.assertEqual((psave.call_count, vsave.call_count), (1, 1))
        with mock.patch.object(self.mt, "save_as", return_value=True) as msave_as:
            self.w.tabs.setCurrentWidget(self.mt)
            self.w.act_save_as.trigger()
            msave_as.assert_called_once()

    # -- undo / redo ------------------------------------------------------------------------
    def test_slider_drag_is_one_undo_step(self):
        self.ctl.do_open(self.a)
        start = self.w.model.brightnessBase
        row = self.w._rows["brightnessBase"]
        row.slider.sliderPressed.emit()
        for s in (100, 200, 300, 400):
            row.slider.setValue(s)
        row.slider.sliderReleased.emit()
        row.slider.setValue(500)                       # a separate, later edit
        self.assertEqual(self.w.variant_doc.stack.count(), 2)
        self.w.variant_doc.undo()
        self.w.variant_doc.undo()
        self.assertEqual(self.w.model.brightnessBase, start)
        self.assertFalse(self.w.variant_doc.is_dirty())
        self.w.variant_doc.redo()
        self.assertAlmostEqual(self.w._rows["brightnessBase"].value(), row.value())

    def test_undo_is_independent_per_tab_and_routed_to_active_tab(self):
        self.ctl.do_open(self.a)
        self.pt.load(self.pa)
        seed = self.w.model.seed
        self.w.set_field("seed", seed + 1)
        before = self.pt.restored_model().to_dict()
        self.pt._rows[("opacity", 0)].spin.setValue(0.5)
        self.assertTrue(self.pt.doc.is_dirty() and self.w.variant_doc.is_dirty())

        self.w.tabs.setCurrentWidget(self.pt)
        self.w.act_undo.trigger()
        self.assertEqual(self.pt.restored_model().to_dict(), before)
        self.assertFalse(self.pt.doc.is_dirty())
        self.assertEqual(self.w.model.seed, seed + 1, "undo on the Pattern tab must not touch the variant")

        self.w.tabs.setCurrentWidget(self.w.scroll)
        self.w.act_undo.trigger()
        self.assertEqual(self.w.model.seed, seed)
        self.w.act_redo.trigger()
        self.assertEqual(self.w.model.seed, seed + 1)

    def test_pattern_undo_past_a_save_restores_raw_floats(self):
        self.pt.load(self.pa)
        orig = self.pt.restored_model().to_dict()
        self.pt._rows[("colour", 0)]._value = [0.1, 0.2, 0.3]
        self.pt._on_slot_edit("colour", 0)
        self.assertTrue(self.pt.save())
        self.assertFalse(self.pt.doc.is_dirty())
        self.pt.doc.undo()
        self.assertEqual(self.pt.restored_model().to_dict(), orig)
        self.assertTrue(self.pt.doc.is_dirty(), "the file now holds the edit; undoing it is unsaved")

    def test_material_commit_undo_and_history_survives_save(self):
        self.mt.load_path(self.layer)
        row = next(r for r in range(self.mt.attrs.rowCount())
                   if self.mt.attrs.item(r, 2).text().endswith("FLOAT"))
        name = self.mt.attrs.item(row, 0).text()
        old = self.mt.attrs.item(row, 1).text()
        self.mt.attrs.item(row, 1).setText("0.375")
        self.mt._emit_changed()
        self.assertEqual({a.name: a.value for a in self.mt.model.attributes()}[name], "0.375")
        self.assertTrue(self.mt.save())
        self.assertEqual(self.mt.doc.stack.count(), 1, "a save must not clear history")
        self.mt.doc.undo()
        self.assertEqual({a.name: a.value for a in self.mt.model.attributes()}[name], old)
        self.assertEqual(self.mt.attrs.item(row, 1).text(), old)
        self.assertTrue(self.mt.doc.is_dirty())
        self.mt.load_path(self.layer)
        self.assertEqual(self.mt.doc.stack.count(), 0, "a replacement clears history")


if __name__ == "__main__":
    unittest.main()
