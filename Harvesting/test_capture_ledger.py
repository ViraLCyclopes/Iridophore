"""Phase 5 regressions: per-capture harvest records, seed-table parsing, per-capture results.

Synthetic captures (the same 12-word blocks as test_harvest_integrity) in temp folders; the
coefficient table, report and ledger are all scratch files.

Run:  python -m unittest test_capture_ledger -v
"""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import capture_ledger as ledger
import harvest_blocks as hb
import harvest_integrity as hi
import harvest_state
from test_harvest_integrity import block, row


class Harvest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = Path(self._td.name)
        self.data = self.td / "data"
        self.data.mkdir()
        (self.data / "gradient_coefficients.json").write_text("{}")
        self.caps = self.td / "caps"
        self.caps.mkdir()
        self.out = str(self.td / "out.json")
        self.tab = {key: [row()] for key in hb._fingerprints(row())}
        self.patches = [patch.object(hb, "CAPS", str(self.caps)), patch.object(hb, "OUT", self.out),
                        patch.object(hb._hpaths, "DATA", str(self.data)),
                        patch.object(hb._hpaths, "work_dir", return_value=str(self.td)),
                        patch.object(hb, "variant_table", return_value=self.tab),
                        patch.object(ledger._hpaths, "all_seeds", return_value=str(self.data / "none.json"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self._td.cleanup()

    def capture(self, name, payload=None):
        path = self.caps / name
        path.write_bytes(payload if payload is not None else block())
        return str(path)

    def harvest(self, *args, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = hb.main(*args, **kw)
        return code, out.getvalue()

    def states(self):
        paths = sorted(str(p) for p in self.caps.glob("*.rdc"))
        return {k: sorted(os.path.basename(p) for p in v) for k, v in ledger.classify(paths).items()}


class Records(Harvest):
    def test_new_capture_is_pending_on_first_use_then_skipped(self):
        self.capture("a.rdc")
        self.assertEqual(self.states()["pending"], ["a.rdc"])
        code, text = self.harvest()
        self.assertEqual(code, 0)
        self.assertEqual(self.states()["completed"], ["a.rdc"])
        code, text = self.harvest()
        self.assertEqual(code, 3, text)
        self.assertIn("nothing to harvest", text)

    def test_capture_arriving_during_a_scan_stays_pending(self):
        self.capture("a.rdc")
        real_scan = hb.scan

        def scan_and_new_capture(path, tab, *a, **k):
            self.capture("b.rdc")           # written while a.rdc is being scanned
            yield from real_scan(path, tab, *a, **k)

        with patch.object(hb, "scan", side_effect=scan_and_new_capture):
            self.harvest()
        st = self.states()
        self.assertEqual(st["completed"], ["a.rdc"])
        self.assertEqual(st["pending"], ["b.rdc"], "a capture from mid-scan was marked harvested")

    def test_changed_capture_becomes_pending_again(self):
        path = self.capture("a.rdc")
        self.harvest()
        Path(path).write_bytes(block() + b"\0" * 4)
        self.assertEqual(self.states()["pending"], ["a.rdc"])

    def test_failed_commit_leaves_every_scanned_capture_pending(self):
        self.capture("a.rdc")
        self.capture("b.rdc")
        with patch.object(hi, "commit", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.harvest()
        self.assertEqual(self.states()["pending"], ["a.rdc", "b.rdc"])
        rec = ledger.record(str(self.caps / "a.rdc"), ledger.default_path())
        self.assertEqual(rec["status"], ledger.FAILED)
        self.assertIn("disk full", rec["error"])
        self.assertEqual(hi.read_table(self.out), {}, "nothing may be committed")

    def test_interrupted_scan_stays_pending(self):
        path = self.capture("a.rdc")

        class Killed(BaseException):
            pass

        with patch.object(hb, "scan", side_effect=Killed()), \
                patch.object(ledger, "mark_failed", side_effect=Killed()):   # the process died
            with self.assertRaises(Killed):
                self.harvest()
        self.assertEqual(ledger.record(path, ledger.default_path())["status"], ledger.SCANNING)
        self.assertEqual(self.states()["pending"], ["a.rdc"])

    def test_scanner_version_or_sweep_association_makes_it_outdated_not_pending(self):
        path = self.capture("a.rdc")
        self.harvest()
        with patch.object(ledger, "SCANNER_VERSION", "future"):
            self.assertEqual(self.states()["outdated"], ["a.rdc"])
            code, _ = self.harvest()
            self.assertEqual(code, 3, "outdated captures are not rescanned without --rescan")
            code, _ = self.harvest(rescan=True)
            self.assertEqual(code, 0)
            self.assertEqual(self.states()["completed"], ["a.rdc"])
        table = self.td / "seeds.json"
        table.write_text(json.dumps([row()]))
        hi.capture_mapping(path, str(self.td), str(table))
        self.assertEqual(self.states()["outdated"], ["a.rdc"])

    def test_legacy_timestamp_migrates_to_outdated(self):
        old = self.capture("old.rdc")
        past = time.time() - 1000
        os.utime(old, (past, past))
        self.capture("new.rdc")
        with patch.object(harvest_state, "has_stamp", return_value=True), \
                patch.object(harvest_state, "last_harvest_stamp", return_value=past + 10):
            code, text = self.harvest()
        self.assertIn("skipping 1", text)
        st = self.states()
        self.assertEqual(st["outdated"], ["old.rdc"])
        self.assertEqual(st["completed"], ["new.rdc"])


class Results(Harvest):
    def test_per_capture_new_matched_conflict_and_nothing(self):
        a = self.capture("a.rdc")
        self.capture("empty.rdc", b"\0" * 64)
        code, text = self.harvest()
        self.assertIn("a.rdc: 1 new, 0 already held", text)
        self.assertIn("empty.rdc: RECOVERED NOTHING (no sweep association", text)
        self.assertEqual(ledger.record(a, ledger.default_path())["result"]["new"], ["29_1"])
        b = self.capture("b.rdc")
        code, text = self.harvest()
        self.assertIn("b.rdc: 0 new, 1 already held", text)
        self.assertEqual(ledger.record(b, ledger.default_path())["result"]["matched"], ["29_1"])
        self.capture("c.rdc", block(offset=201))
        code, text = self.harvest()
        self.assertEqual(code, 2)
        self.assertIn("c.rdc: 0 new, 0 already held, 1 disputed", text)


class SeedTable(unittest.TestCase):
    def test_generator_rows_are_read_back(self):
        import gen_seedsweep_v2 as gen
        template = {k: [0.5] for k in ("u_globalColourRotationOffsetBase",
                                       "u_globalColourRotationOffsetPalette",
                                       "u_instancePaletteOffset", "u_instancePaletteScale",
                                       "u_instancePaletteStrength")}
        template["u_globalPaletteMaximumComplexity"] = [1.0]
        rows = [gen.seed_row("X_Male.ovl", {"species": "X", "seed": s,
                                            "fingerprint": [1.0, 1.5, 2.0, 2.5]}, template)
                for s in (41, 7, 41)]
        self.assertEqual(harvest_state.swept_seeds_from(json.loads(json.dumps(rows))), [7, 41])
        self.assertEqual(harvest_state.swept_seeds_from([3, 4, "5"]), [3, 4, 5])
        self.assertEqual(harvest_state.swept_seeds_from({"seeds": [9]}), [9])
        self.assertEqual(harvest_state.swept_seeds_from([{"ovl": "x"}, True, None, "x"]), [])


if __name__ == "__main__":
    unittest.main()
