"""Phase 1 regressions: editor saves are faithful and recoverable.

Runs against temp COPIES of real extracted FGMs. Point these at a folder of extracted files if the
research-kit defaults below are absent (tests that need a missing fixture are skipped, not passed):

    JWE3_FIXTURE_VARIANT_DIR   folder with <species>_variant_01_00.fgm .. _01_11.fgm
    JWE3_FIXTURE_MATERIAL_DIR  folder with a *_layer_01.fgm and a swatch_*.fgm

Run:  python -m unittest test_saves -v
"""
import glob
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))          # ...\Dinosaur Files
VARIANT_DIR = os.environ.get("JWE3_FIXTURE_VARIANT_DIR") or os.path.join(
    KIT, "Base Game Dinos", "Baryonyx", "Female")
MATERIAL_DIR = os.environ.get("JWE3_FIXTURE_MATERIAL_DIR") or os.path.join(KIT, "Acro Female")

import safe_write  # noqa: E402


def _first(pattern):
    hits = sorted(glob.glob(pattern))
    return hits[0] if hits else None


VARIANT_A = os.path.join(VARIANT_DIR, "baryonyx_variant_01_00.fgm")
VARIANT_B = os.path.join(VARIANT_DIR, "baryonyx_variant_01_08.fgm")
PATTERN_A = os.path.join(VARIANT_DIR, "baryonyx_pattern_01_00.fgm")
PATTERN_B = os.path.join(VARIANT_DIR, "baryonyx_pattern_01_01.fgm")
LAYER = _first(os.path.join(MATERIAL_DIR, "*_layer_01.fgm"))
SWATCH = _first(os.path.join(MATERIAL_DIR, "swatch_*.fgm"))


_APP = []


def qapp():
    """One QApplication for the whole run. A per-test app is garbage collected with the test, and
    the next widget built without one hard-crashes the interpreter (no traceback, no summary)."""
    from PyQt5 import QtWidgets
    if not _APP:
        _APP.append(QtWidgets.QApplication.instance() or QtWidgets.QApplication([]))
    return _APP[0]


def need(*paths):
    missing = [p for p in paths if not p or not os.path.isfile(p)]
    return unittest.skipIf(missing, "fixture missing: %s" % missing)


class Workdir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="jwe3_saves_")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def copy(self, src, name=None):
        dst = os.path.join(self.dir, name or os.path.basename(src))
        shutil.copy2(src, dst)
        return dst

    def bytes_of(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def leftovers(self):
        return [f for f in os.listdir(self.dir) if f.startswith(".") and ".saving" in f]


class AtomicWriteTest(Workdir):
    def test_failures_leave_destination_and_no_temp(self):
        dest = os.path.join(self.dir, "x.fgm")
        with open(dest, "wb") as fh:
            fh.write(b"original")

        def write(tmp):
            with open(tmp, "wb") as fh:
                fh.write(b"new")

        def bad_write(tmp):
            write(tmp)
            raise RuntimeError("serializer died")

        def bad_validate(_tmp):
            raise ValueError("reload disagrees")

        for kwargs in ({"write": bad_write}, {"write": write, "validate": bad_validate}):
            with self.assertRaises(Exception):
                safe_write.atomic_write(dest, **kwargs)
            self.assertEqual(self.bytes_of(dest), b"original")
            self.assertEqual(self.leftovers(), [])
        with mock.patch.object(safe_write.os, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                safe_write.atomic_write(dest, write)
        self.assertEqual(self.bytes_of(dest), b"original")
        self.assertEqual(self.leftovers(), [])
        safe_write.atomic_write(dest, write)
        self.assertEqual(self.bytes_of(dest), b"new")

    def test_semantic_diff_ignores_float_spelling(self):
        a = os.path.join(self.dir, "a.fgm")
        b = os.path.join(self.dir, "b.fgm")
        with open(a, "w") as fh:
            fh.write('<F><attributes><attribinfo name="p"><value>0.1 1</value></attribinfo>'
                     '<attribinfo name="q"><value>2</value></attribinfo></attributes></F>')
        with open(b, "w") as fh:
            fh.write('<F>\n <attributes>\n  <attribinfo name="p"><value>0.10000000149011612 1.0'
                     '</value></attribinfo>\n  <attribinfo name="q"><value>3</value></attribinfo>'
                     '\n </attributes>\n</F>')
        diff = safe_write.semantic_diff(safe_write.fgm_semantics(a), safe_write.fgm_semantics(b))
        self.assertEqual(list(diff), ["attributes/attribinfo[q]"])


@need(VARIANT_A, VARIANT_B)
class VariantSaveTest(Workdir):
    def setUp(self):
        super().setUp()
        import fgm_io
        from editor_ui import VariantEditorWindow
        from PyQt5 import QtWidgets
        import variant_editor
        self.fgm_io = fgm_io
        self.app = qapp()
        self.window = VariantEditorWindow(bridge=None)
        self.ctl = variant_editor.EditorController(self.window, None)
        self.a = self.copy(VARIANT_A)
        self.b = self.copy(VARIANT_B)

    def hidden(self, path):
        sem = safe_write.fgm_semantics(path)
        return {k: v for k, v in sem.items() if "u_remapIndex" in k}

    def test_save_as_over_existing_takes_opened_source(self):
        self.assertNotEqual(self.hidden(self.a), self.hidden(self.b), "fixtures must differ")
        self.ctl.do_open(self.a)
        self.window.set_field("seed", 201)
        self.ctl.do_save_as(self.b)
        self.assertEqual(self.hidden(self.b), self.hidden(self.a),
                         "Save As carried the DESTINATION's hidden attributes")
        diff = safe_write.semantic_diff(safe_write.fgm_semantics(self.a),
                                        safe_write.fgm_semantics(self.b))
        self.assertEqual(set(diff), {"attributes/attribinfo[u_globalPaletteSeed]"})
        self.assertEqual(self.fgm_io.load_fgm(self.b).seed, 201)
        self.assertEqual(self.window.current_path, self.b)

    def test_no_edit_save_preserves_semantics(self):
        before = safe_write.fgm_semantics(self.a)
        self.ctl.do_open(self.a)
        self.ctl.do_save()
        self.assertEqual(safe_write.semantic_diff(before, safe_write.fgm_semantics(self.a)), {})

    def test_save_as_same_file_is_not_a_self_copy(self):
        self.ctl.do_open(self.a)
        self.window.set_field("seed", 5)
        self.ctl.do_save_as(os.path.join(self.dir, ".", os.path.basename(self.a)))
        self.assertEqual(self.fgm_io.load_fgm(self.a).seed, 5)

    def test_new_from_template_then_save_as_over_existing(self):
        self.ctl.do_new(self.a)
        self.window.set_field("seed", 77)
        self.ctl.do_save_as(self.b)
        self.assertEqual(self.hidden(self.b), self.hidden(self.a))
        self.assertEqual(self.fgm_io.load_fgm(self.b).seed, 77)
        self.assertIsNone(self.ctl.template_path)

    def test_failed_replace_keeps_destination_and_state(self):
        self.ctl.do_open(self.a)
        self.window.set_field("seed", 99)
        original = self.bytes_of(self.b)
        with mock.patch.object(safe_write.os, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                self.ctl.do_save_as(self.b)
        self.assertEqual(self.bytes_of(self.b), original)
        self.assertEqual(self.window.current_path, self.a)
        self.assertEqual(self.window.model.seed, 99, "the unsaved edit must survive a failed save")
        self.assertEqual(self.leftovers(), [])

    def test_failed_serializer_keeps_destination(self):
        self.ctl.do_open(self.a)
        original = self.bytes_of(self.a)
        with mock.patch.object(self.fgm_io.FgmHeader, "to_xml_file",
                               side_effect=RuntimeError("serializer died")):
            with self.assertRaises(RuntimeError):
                self.ctl.do_save()
        self.assertEqual(self.bytes_of(self.a), original)
        self.assertEqual(self.leftovers(), [])

    def test_save_without_path_requires_save_as(self):
        self.ctl.do_new(self.a)
        with self.assertRaises(ValueError):
            self.ctl.do_save()

    def test_unsuitable_template_rejected_before_state_changes(self):
        self.ctl.do_open(self.a)
        self.window.set_field("seed", 42)
        not_variant = self.copy(PATTERN_A) if os.path.isfile(PATTERN_A) else None
        if not_variant is None:
            self.skipTest("pattern fixture missing")
        with self.assertRaises(ValueError):
            self.ctl.do_new(not_variant)
        self.assertEqual(self.window.current_path, self.a)
        self.assertEqual(self.window.model.seed, 42)
        self.assertIsNone(self.ctl.template_path)


@need(PATTERN_A, PATTERN_B)
class PatternSaveTest(Workdir):
    def setUp(self):
        super().setUp()
        import pattern_io
        self.io = pattern_io
        self.a = self.copy(PATTERN_A)
        self.b = self.copy(PATTERN_B)

    def test_no_edit_save_preserves_semantics(self):
        before = safe_write.fgm_semantics(self.a)
        self.io.save_pattern_fgm(self.io.load_pattern_fgm(self.a), self.a)
        self.assertEqual(safe_write.semantic_diff(before, safe_write.fgm_semantics(self.a)), {})

    def test_save_as_over_existing_takes_source(self):
        model = self.io.load_pattern_fgm(self.a)
        self.io.save_pattern_fgm(model, self.b, source=self.a)
        self.assertEqual(safe_write.semantic_diff(safe_write.fgm_semantics(self.a),
                                                  safe_write.fgm_semantics(self.b)), {})

    def test_tab_save_as_uses_loaded_file(self):
        from PyQt5 import QtWidgets
        import pattern_tab
        qapp()
        tab = pattern_tab.PatternTab()
        self.assertTrue(tab.load(self.a))
        self.assertTrue(tab._save_to(self.b))
        self.assertEqual(safe_write.semantic_diff(safe_write.fgm_semantics(self.a),
                                                  safe_write.fgm_semantics(self.b)), {})

    def test_failed_replace_keeps_destination(self):
        original = self.bytes_of(self.b)
        with mock.patch.object(safe_write.os, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                self.io.save_pattern_fgm(self.io.load_pattern_fgm(self.a), self.b, source=self.a)
        self.assertEqual(self.bytes_of(self.b), original)
        self.assertEqual(self.leftovers(), [])


@need(LAYER, SWATCH)
class MaterialSaveTest(Workdir):
    def setUp(self):
        super().setUp()
        from PyQt5 import QtWidgets
        import material_fgm
        import material_fgm_tab
        self.app = qapp()
        self.mf = material_fgm
        self.tab = material_fgm_tab.MaterialFgmTab()

    def test_no_edit_save_preserves_semantics(self):
        for src in (LAYER, SWATCH):
            path = self.copy(src)
            before = safe_write.fgm_semantics(path)
            self.tab.load_path(path)
            self.assertTrue(self.tab.save())
            self.assertEqual(safe_write.semantic_diff(before, safe_write.fgm_semantics(path)), {},
                             os.path.basename(src))

    def test_invalid_later_cell_mutates_nothing(self):
        path = self.copy(LAYER)
        self.tab.load_path(path)
        attrs = self.tab.attrs
        float_rows = [r for r in range(attrs.rowCount())
                      if attrs.item(r, 2).text().rsplit(".", 1)[-1].upper() == "FLOAT"]
        self.assertGreaterEqual(len(float_rows), 2)
        first, later = float_rows[0], float_rows[-1]
        name = attrs.item(first, 0).text()
        before = {a.name: a.value for a in self.tab.model.attributes()}
        attrs.item(first, 1).setText("0.123")
        attrs.item(later, 1).setText("not a number")
        with self.assertRaises(ValueError):
            self.tab._commit()
        self.assertEqual({a.name: a.value for a in self.tab.model.attributes()}, before,
                         "an earlier valid cell was committed before a later one failed")
        self.assertEqual(attrs.item(later, 1).text(), "not a number", "bad input must stay visible")
        with mock.patch.object(self.tab, "_report_error") as report:
            self.assertFalse(self.tab.save(), "save must refuse while a cell is invalid")
        report.assert_called_once()
        self.assertNotEqual(before[name], "0.123")

    def test_load_failure_restores_signals(self):
        bad = os.path.join(self.dir, "bad.fgm")
        with open(bad, "w") as fh:
            fh.write('<FgmHeader shader_name="Nope"/>')
        with self.assertRaises(ValueError):
            self.tab.load_path(bad)
        self.assertFalse(self.tab.attrs.signalsBlocked())
        self.assertFalse(self.tab.textures.signalsBlocked())

    def test_failed_save_as_keeps_destination_and_document(self):
        path = self.copy(LAYER)
        other = self.copy(SWATCH, "dest.fgm")
        original = self.bytes_of(other)
        self.tab.load_path(path)
        with mock.patch.object(safe_write.os, "replace", side_effect=PermissionError("locked")), \
                mock.patch.object(self.tab, "_report_error") as report:
            self.assertFalse(self.tab.save_as(other))
        report.assert_called_once()
        self.assertEqual(self.bytes_of(other), original)
        self.assertEqual(self.tab.model.path, path)
        self.assertEqual(self.leftovers(), [])


if __name__ == "__main__":
    unittest.main()
