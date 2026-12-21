"""Phase 5 regressions: append-only evidence, active quarantine, deliberate conflict resolution.

Hermetic: scratch bundled and user tables.

Run:  python -m unittest test_coeff_review -v
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import coeff_review
import coeff_store as cs
import coeff_table as ct


def row(seed, cx=1, off=200, phase=100, freq=(51, 102, 51)):
    return {"seed": seed, "complexity": cx, "gradOffset": [off] * 3, "gradAmplitude": [150] * 3,
            "gradFreq": list(freq), "gradPhase": [phase] * 3}


class Review(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="coeff_review_")
        self.bundled_path = os.path.join(self.dir, "bundled.json")
        self.user = os.path.join(self.dir, "user.json")
        self.bundled = {"157_1": row(157, phase=509), "30_1": row(30), "30_5": row(30, 5, phase=320)}
        with open(self.bundled_path, "w") as fh:
            json.dump(self.bundled, fh)
        self.patches = [mock.patch.object(cs, "BUNDLED", self.bundled_path),
                        mock.patch.dict(os.environ, {cs.ENV_COEFFS: self.user})]
        for p in self.patches:
            p.start()
        cs.rows(force=True)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        cs.rows(force=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def lines(self):
        with open(ct.evidence_path(self.user), encoding="utf-8") as fh:
            return fh.read().splitlines()

    def test_evidence_is_append_only_and_report_is_active_state_only(self):
        ct.commit(self.user, self.bundled, {"12_1": [row(12)]}, {"operation": "harvest", "captures": ["a"]})
        first = self.lines()
        ct.commit(self.user, self.bundled, {"13_1": [row(13)]}, {"operation": "import"})
        self.assertEqual(self.lines()[:len(first)], first, "earlier evidence was rewritten")
        self.assertEqual(len(self.lines()), 2)
        self.assertEqual(json.loads(self.lines()[0])["captures"], ["a"])
        report = ct.read_report(self.user)
        self.assertNotIn("captures", report)
        self.assertNotIn("observations", report)

    def test_audit_finds_preexisting_contradictions_without_writing(self):
        ct.atomic_json(self.user, {"157_1": row(157, phase=13)})
        before = os.listdir(self.dir)
        found = coeff_review.audit(self.user, self.bundled_path)
        self.assertEqual(sorted(found), ["157", "30"])
        self.assertEqual(os.listdir(self.dir), before, "audit must not write")
        cs.rows(force=True)
        self.assertEqual(cs.lookup(157, 1)["status"], cs.MEASURED, "unflagged until quarantined")
        coeff_review.quarantine_audit(self.user, self.bundled_path)
        cs.rows(force=True)
        self.assertEqual(cs.lookup(157, 1)["status"], cs.CONFLICT)
        self.assertEqual(ct.read_table(self.user), {"157_1": row(157, phase=13)}, "no row may change")

    def test_resolution_accepts_a_consistent_set_and_masks_rejected_shipped_rows(self):
        ct.atomic_json(self.user, {"157_1": row(157, phase=13)})
        coeff_review.quarantine_audit(self.user, self.bundled_path)
        entries = ct.read_report(self.user)["conflicts"]["157"]
        mine = next(i for i, e in enumerate(entries) if e["row"]["gradPhase"] == [13] * 3)
        with self.assertRaises(ValueError):
            ct.resolve_conflict(self.user, self.bundled, 157, [mine], reason="  ")
        with self.assertRaises(ValueError):
            ct.resolve_conflict(self.user, self.bundled, 157, [0, 1], reason="both")   # contradictory
        rec = ct.resolve_conflict(self.user, self.bundled, 157, [mine], reason="re-captured twice")
        self.assertEqual(len(rec["rejected"]), 1)
        cs.rows(force=True)
        got = cs.lookup(157, 1)
        self.assertEqual(got["status"], cs.MEASURED)
        self.assertEqual(got["row"]["gradPhase"], [13] * 3)
        report = ct.read_report(self.user)
        self.assertNotIn("157", report["conflicts"])
        self.assertEqual(report["resolutions"][-1]["reason"], "re-captured twice")
        self.assertEqual(json.loads(self.lines()[-1])["kind"], "resolution")

    def test_rejecting_a_shipped_row_hides_it_across_complexities(self):
        coeff_review.quarantine_audit(self.user, self.bundled_path)
        entries = ct.read_report(self.user)["conflicts"]["30"]
        keep = [i for i, e in enumerate(entries) if e["key"] == "30_1"]
        ct.resolve_conflict(self.user, self.bundled, 30, keep, reason="30_5 misattributed")
        cs.rows(force=True)
        self.assertNotIn("30_5", cs.rows())
        self.assertEqual(cs.lookup(30, 5)["status"], cs.RECONSTRUCTED)
        self.assertEqual(cs.lookup(30, 5)["source_complexity"], 1)

    def test_reobserving_a_rejected_row_requarantines_the_seed(self):
        ct.atomic_json(self.user, {"157_1": row(157, phase=13)})
        coeff_review.quarantine_audit(self.user, self.bundled_path)
        entries = ct.read_report(self.user)["conflicts"]["157"]
        mine = next(i for i, e in enumerate(entries) if e["row"]["gradPhase"] == [13] * 3)
        ct.resolve_conflict(self.user, self.bundled, 157, [mine], reason="kept mine")
        _found, conflicts, _ = ct.commit(self.user, self.bundled, {"12_1": [row(12)]})
        self.assertNotIn("157", conflicts, "a resolved seed must stay resolved without new evidence")
        _found, conflicts, _ = ct.commit(self.user, self.bundled, {"157_1": [row(157, phase=509)]})
        self.assertIn("157", conflicts, "new evidence for a rejected value must reopen the dispute")
        self.assertEqual(ct.read_table(self.user)["157_1"]["gradPhase"], [13] * 3)

    def test_cli_resolve_requires_accept(self):
        coeff_review.quarantine_audit(self.user, self.bundled_path)
        with self.assertRaises(SystemExit):
            coeff_review.main(["--table", self.user, "--resolve", "157", "--reason", "x"])


if __name__ == "__main__":
    unittest.main()
