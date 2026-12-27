"""Regressions for the seed formula, coefficient validation, quarantine and writer locking.

Hermetic: the bundled and user tables are scratch files; nothing touches the real tables.

Run:  python -m unittest test_coeff_store -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import coeff_store as cs
import coeff_table as ct
import seed_gradient

HERE = os.path.dirname(os.path.abspath(__file__))


def row(seed, cx=1, off=200, freq=(51, 102, 51)):
    return {"seed": seed, "complexity": cx, "gradOffset": [off] * 3, "gradAmplitude": [150] * 3,
            "gradFreq": list(freq), "gradPhase": [100] * 3}


def true_row(seed, cx=1):
    """A capture row holding what the game really uses for this seed."""
    return dict(seed_gradient.gradient(seed, cx), seed=seed, complexity=cx)


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="coeff_store_test_")
        self.bundled = os.path.join(self.dir, "bundled.json")
        self.user = os.path.join(self.dir, "user.json")
        self.write(self.bundled, {})
        self.patches = [mock.patch.object(cs, "BUNDLED", self.bundled),
                        mock.patch.dict(os.environ, {cs.ENV_COEFFS: self.user})]
        for p in self.patches:
            p.start()
        cs.rows(force=True)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        cs.rows(force=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, path, table):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(table, fh)
        cs.rows(force=True)


class ValidationTest(Store):
    def test_import_rejects_malformed_rows_with_reasons(self):
        bad = {
            "5_1": dict(row(5), gradFreq=[51, 102]),                 # short triple
            "6_1": {k: v for k, v in row(6).items() if k != "complexity"},
            "7_1": dict(row(7), gradPhase=[1.5, 2, 3]),              # non-integer
            "8_1": dict(row(8), gradOffset=[9999, 0, 0]),            # outside signed 10-bit
            "9_2": row(9),                                           # key disagrees with row
            "300_1": dict(row(300)),                                 # seed outside 0..255
        }
        res = cs.merge(dict(bad, **{"10_1": row(10)}), dest=self.user)
        self.assertEqual(res.added, 1)
        self.assertEqual(set(res.rejected_rows), set(bad))
        self.assertEqual(set(ct.read_table(self.user)), {"10_1"})
        for key in bad:
            self.assertTrue(res.rejected_rows[key], key)

    def test_unreadable_import_is_an_error_not_an_empty_success(self):
        path = os.path.join(self.dir, "broken.json")
        with open(path, "w") as fh:
            fh.write("{")
        with self.assertRaises(ValueError):
            cs.merge(path, dest=self.user)
        with self.assertRaises(ValueError):
            cs.merge(os.path.join(self.dir, "absent.json"), dest=self.user)

    def test_invalid_rows_in_a_table_are_skipped_and_reported(self):
        self.write(self.user, {"11_1": dict(row(11), gradFreq=None), "12_1": row(12)})
        self.assertEqual(set(cs.rows()), {"12_1"})
        self.assertIn("user:11_1", cs.problems()["invalid"])
        self.assertEqual(cs.lookup(11, 1)["row"], seed_gradient.gradient(11, 1))


class FormulaTest(Store):
    def test_formula_reproduces_the_shipped_captures(self):
        table = ct.read_table(os.path.join(HERE, "data", "gradient_coefficients.json"))
        differ = {k for k, r in table.items()
                  if ct.signature(r) != ct.signature(true_row(r["seed"], r["complexity"]))}
        self.assertEqual(differ, {"30_5"}, "30_5 is the known misidentified capture")
        self.assertGreater(len(table), 140)

    def test_every_seed_has_a_gradient_without_any_capture(self):
        for seed in range(1, cs.TOTAL_SEEDS):
            for cx in range(11):
                got = cs.lookup(seed, cx)
                self.assertEqual(got["status"], cs.CALCULATED)
                self.assertGreaterEqual(min(got["row"]["gradAmplitude"]), 128, (seed, cx))
                self.assertIsNone(got["note"])

    def test_seed_zero_is_off_not_unknown(self):
        self.assertEqual(cs.lookup(0, 3)["status"], cs.OFF)

    def test_an_agreeing_capture_counts_as_measured(self):
        self.write(self.user, {"29_1": true_row(29)})
        self.assertEqual(cs.lookup(29, 1)["status"], cs.MEASURED)
        self.assertEqual(cs.lookup(29, 2)["status"], cs.CALCULATED)

    def test_a_contradicting_capture_never_changes_the_colours_but_is_mentioned(self):
        self.write(self.user, {"29_1": row(29)})
        got = cs.lookup(29, 1)
        self.assertEqual(got["status"], cs.CALCULATED)
        self.assertEqual(got["row"], seed_gradient.gradient(29, 1))
        self.assertIn("capture", got["note"])


class ConflictTest(Store):
    def test_quarantine_keeps_the_incumbent_row(self):
        self.write(self.user, {"29_1": row(29)})
        found, conflicts, _ = ct.commit(self.user, {}, {"29_1": [row(29, off=201)]})
        self.assertIn("29", conflicts)
        self.assertEqual(found["29_1"], row(29), "the incumbent must be preserved")
        cs.rows(force=True)
        self.assertIn(29, cs.conflicts())
        self.assertNotIn(29, cs.harvested_seeds(1, exact_only=True))

    def test_import_contradicting_a_held_row_is_quarantined_not_overwritten(self):
        cs.merge({"30_1": row(30)}, dest=self.user)
        res = cs.merge({"30_1": row(30, off=250)}, dest=self.user)
        self.assertEqual(res.conflicts, [30])
        self.assertEqual(ct.read_table(self.user)["30_1"], row(30))
        self.assertIn(30, cs.conflicts())


class LockTest(Store):
    def test_threads_do_not_lose_each_others_rows(self):
        real = ct.read_table

        def slow(path):
            table = real(path)
            time.sleep(0.2)
            return table

        with mock.patch.object(ct, "read_table", slow):
            workers = [threading.Thread(target=ct.commit, args=(self.user, {}, {k: [r]}))
                       for k, r in (("3_1", row(3)), ("4_1", row(4)))]
            workers.append(threading.Thread(target=cs.merge, args=({"5_1": row(5)}, self.user)))
            [w.start() for w in workers]
            [w.join() for w in workers]
        self.assertEqual(set(real(self.user)), {"3_1", "4_1", "5_1"})

    def test_lock_held_by_another_process_blocks_writers(self):
        code = ("import sys, time; sys.path.insert(0, %r); import coeff_table as ct\n"
                "with ct.locked(%r):\n    print('held', flush=True); time.sleep(3)\n"
                % (HERE, self.user))
        holder = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with self.assertRaises(ct.TableBusy):
                ct.commit(self.user, {}, {"6_1": [row(6)]}, timeout=0.5)
            self.assertFalse(os.path.exists(self.user), "a blocked writer must not write")
        finally:
            holder.wait(timeout=10)
            holder.stdout.close()
        ct.commit(self.user, {}, {"6_1": [row(6)]}, timeout=5)
        self.assertIn("6_1", ct.read_table(self.user))

    def test_crashed_holder_releases_the_lock(self):
        code = ("import os, sys; sys.path.insert(0, %r); import coeff_table as ct\n"
                "cm = ct.locked(%r); cm.__enter__(); print('held', flush=True); os._exit(1)\n"
                % (HERE, self.user))
        holder = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        holder.wait(timeout=10)
        holder.stdout.close()
        ct.commit(self.user, {}, {"7_1": [row(7)]}, timeout=5)
        self.assertIn("7_1", ct.read_table(self.user))


if __name__ == "__main__":
    unittest.main()
