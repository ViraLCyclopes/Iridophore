"""Fault-injection regressions for sweep staging, deployment and restore.

Every test builds a fake install of OVL families in a temp folder: `.ovl`, a hashed `.aux` and
`.ovs.*` streams. The fake `edit` changes the OVL, rewrites the AUX and creates a new AUX -- the
three things a real `update_aux` save can do. No game file and no cobra-tools is involved.

Run:  python -m unittest test_sweep_install -v
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import _hpaths  # noqa: F401  (package root on sys.path)
import coeff_table  # noqa: E402
import sweep_install as si  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def digest_tree(root):
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def edit(staged_ovl, meta):
    folder = os.path.dirname(staged_ovl)
    with open(staged_ovl, "ab") as fh:
        fh.write(b"seed=%d" % meta["seed"])
    aux = [f for f in os.listdir(folder) if f.endswith(".aux")][0]
    with open(os.path.join(folder, aux), "ab") as fh:
        fh.write(b"aux-update")
    with open(os.path.join(folder, "NEW%d_.aux" % meta["seed"]), "wb") as fh:
        fh.write(b"new aux")


def verify(staged_ovl, meta):
    with open(staged_ovl, "rb") as fh:
        return fh.read().endswith(b"seed=%d" % meta["seed"])


class Install(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sweep_install_")
        self.game = os.path.join(self.root, "Dinosaurs")
        self.work = os.path.join(self.root, "work")
        self.journal = os.path.join(self.work, "sweep_journal.json")
        self.targets = []
        for i, sp in enumerate(("Minmi", "Lystrosaurus", "Dimetrodon")):
            d = os.path.join(self.game, "Land", sp, "Male")
            os.makedirs(d)
            for name, data in (("%s_Male.ovl" % sp, b"ovl-" + sp.encode()),
                               ("ABC%d_.aux" % i, b"aux-" + sp.encode()),
                               ("%s_Male.ovs.Models_L0" % sp, b"L0-" + sp.encode()),
                               ("%s_Male.ovs.Models_L1" % sp, b"L1-" + sp.encode())):
                with open(os.path.join(d, name), "wb") as fh:
                    fh.write(data)
            self.targets.append({"key": "%s_Male" % sp, "ovl": os.path.join(d, "%s_Male.ovl" % sp),
                                 "meta": {"seed": i}})
        self.pristine = digest_tree(self.game)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def install(self, **kw):
        args = dict(journal_path=self.journal, work_root=self.work, game_running=lambda: False,
                    log=lambda *_a: None)
        args.update(kw)
        e, v = args.pop("edit", edit), args.pop("verify", verify)
        return si.run_install(self.targets, e, v, **args)

    def restore(self, **kw):
        return si.restore(journal_path=self.journal, game_running=kw.pop("game_running", lambda: False), **kw)

    def state(self):
        with open(self.journal, encoding="utf-8") as fh:
            return json.load(fh)["state"]


class HappyPath(Install):
    def test_install_then_restore_returns_complete_family_to_original_hashes(self):
        j = self.install()
        self.assertEqual(j["state"], si.DEPLOYED)
        live = digest_tree(self.game)
        self.assertNotEqual(live, self.pristine)
        self.assertIn(os.path.join("Land", "Minmi", "Male", "NEW0_.aux"), live)
        self.assertTrue(si.modified_files(self.journal))
        self.assertTrue(si.install_blockers(self.journal, lambda: False),
                        "a deployed run must block the next install")
        report = self.restore()
        self.assertEqual(report["unresolved"], [])
        self.assertEqual(report["state"], si.RESTORED)
        self.assertEqual(digest_tree(self.game), self.pristine)
        self.assertEqual(si.modified_files(self.journal), [])
        self.assertEqual(si.install_blockers(self.journal, lambda: False), [])

    def test_backup_covers_every_family_file(self):
        j = self.install()
        for fam in j["families"]:
            backed = set(os.listdir(os.path.join(j["backup_dir"], fam["key"])))
            self.assertEqual(backed, set(os.listdir(fam["dir"])) - set(fam["created"]))
            self.assertEqual(len(backed), 4)

    def test_second_run_after_restore_archives_first_journal(self):
        first = self.install()
        self.restore()
        with mock.patch.object(si.time, "strftime", return_value="20990101_000000"):
            self.install()
        archived = os.path.join(os.path.dirname(first["backup_dir"]), "journal.json")
        self.assertTrue(os.path.isfile(archived))


class Faults(Install):
    def test_staging_failure_touches_nothing_live(self):
        def bad_edit(staged, meta):
            if meta["seed"] == 1:
                raise RuntimeError("serializer died at Anim_L0")
            edit(staged, meta)

        with self.assertRaises(RuntimeError):
            self.install(edit=bad_edit)
        self.assertEqual(digest_tree(self.game), self.pristine)
        self.assertEqual(self.state(), si.ABORTED)
        self.assertEqual(si.install_blockers(self.journal, lambda: False), [])

    def test_verification_failure_touches_nothing_live(self):
        with self.assertRaises(si.InstallError):
            self.install(verify=lambda staged, meta: meta["seed"] != 2)
        self.assertEqual(digest_tree(self.game), self.pristine)
        self.assertEqual(self.state(), si.ABORTED)

    def test_skipped_family_is_not_deployed(self):
        def skipping(staged, meta):
            if meta["seed"] == 1:
                raise si.SkipFamily("only 11 variants")
            edit(staged, meta)

        j = self.install(edit=skipping)
        lyst = [f for f in j["families"] if f["key"] == "Lystrosaurus_Male"][0]
        self.assertEqual(lyst["state"], "skipped")
        self.assertEqual({k: v for k, v in digest_tree(self.game).items() if "Lystrosaurus" in k},
                         {k: v for k, v in self.pristine.items() if "Lystrosaurus" in k})
        self.restore()
        self.assertEqual(digest_tree(self.game), self.pristine)

    def test_deploy_failure_midway_rolls_back_every_family(self):
        real = si._atomic_copy
        calls = []

        def flaky(src, dest):
            calls.append(dest)
            if len(calls) == 5:           # second family, partway through
                raise PermissionError("file locked by the game")
            real(src, dest)

        with mock.patch.object(si, "_atomic_copy", side_effect=flaky):
            with self.assertRaises(si.InstallError) as ctx:
                self.install()
        self.assertIn("rolled back", str(ctx.exception))
        self.assertEqual(digest_tree(self.game), self.pristine)
        self.assertEqual(self.state(), si.ROLLED_BACK)

    def test_journal_write_failure_before_deploy_touches_nothing_live(self):
        real = coeff_table.atomic_json
        count = []

        def failing(path, value):
            if path == self.journal and value.get("state") == si.STAGING:
                count.append(1)
                if len(count) == 2:
                    raise OSError("disk full")
            real(path, value)

        with mock.patch.object(coeff_table, "atomic_json", side_effect=failing):
            with self.assertRaises(OSError):
                self.install()
        self.assertEqual(digest_tree(self.game), self.pristine)

    def test_crash_mid_deploy_is_recovered_by_restore(self):
        real = si._atomic_copy
        calls = []

        class Crash(BaseException):
            pass

        def crashing(src, dest):
            calls.append(dest)
            if len(calls) == 3:
                raise Crash()
            real(src, dest)

        # the process "dies": rollback itself cannot run
        with mock.patch.object(si, "_atomic_copy", side_effect=crashing), \
                mock.patch.object(si, "_restore_families", side_effect=Crash()):
            with self.assertRaises(Crash):
                self.install()
        self.assertEqual(self.state(), si.DEPLOYING)
        self.assertNotEqual(digest_tree(self.game), self.pristine)
        self.assertTrue(si.install_blockers(self.journal, lambda: False))
        report = self.restore()
        self.assertEqual(report["unresolved"], [])
        self.assertEqual(digest_tree(self.game), self.pristine)

    def test_restore_failure_keeps_pristine_backup_and_reports_incomplete(self):
        j = self.install()
        real = si._atomic_copy

        def once_broken(src, dest):
            if dest.endswith("Minmi_Male.ovl"):
                raise PermissionError("locked")
            real(src, dest)

        with mock.patch.object(si, "_atomic_copy", side_effect=once_broken):
            with self.assertRaises(PermissionError):
                self.restore()
        backup = digest_tree(j["backup_dir"])
        self.assertEqual(sorted(backup.values()), sorted(
            v for k, v in self.pristine.items()))
        report = self.restore()
        self.assertEqual(report["unresolved"], [])
        self.assertEqual(digest_tree(self.game), self.pristine)


class Cancellation(Install):
    def test_cancel_at_each_recoverable_boundary_leaves_install_untouched(self):
        # 3 families: polls 1-3 back up, 4-6 stage, 7 is the last check before deploying
        for polls_before_cancel in (0, 2, 3, 5, 6):
            with self.subTest(polls=polls_before_cancel):
                shutil.rmtree(self.work, ignore_errors=True)
                calls = []

                def should_cancel():
                    calls.append(1)
                    return len(calls) > polls_before_cancel

                with self.assertRaises(si.Cancelled):
                    self.install(should_cancel=should_cancel)
                self.assertEqual(digest_tree(self.game), self.pristine)
                self.assertEqual(self.state(), si.ABORTED)
                self.assertEqual(si.install_blockers(self.journal, lambda: False), [])

    def test_cancel_requested_during_deploy_does_not_interrupt_it(self):
        flag = []
        real = si._atomic_copy

        def copy_then_request_cancel(src, dest):
            flag.append(1)                  # the user presses Cancel mid-deploy
            real(src, dest)

        with mock.patch.object(si, "_atomic_copy", side_effect=copy_then_request_cancel):
            j = self.install(should_cancel=lambda: bool(flag))
        self.assertEqual(j["state"], si.DEPLOYED)
        self.restore()
        self.assertEqual(digest_tree(self.game), self.pristine)


class Guards(Install):
    def test_external_change_after_sweep_is_reported_not_overwritten(self):
        j = self.install()
        updated = os.path.join(j["families"][0]["dir"], "Minmi_Male.ovs.Models_L0")
        with open(updated, "wb") as fh:
            fh.write(b"game update")
        report = self.restore()
        self.assertEqual([p for p, _why in report["unresolved"]], [updated])
        with open(updated, "rb") as fh:
            self.assertEqual(fh.read(), b"game update", "a newer file must never be downgraded")
        self.assertEqual(report["state"], si.RESTORE_INCOMPLETE)
        # everything else did come back
        others = {k: v for k, v in digest_tree(self.game).items() if "Models_L0" not in k
                  or "Minmi" not in k}
        self.assertEqual(others, {k: v for k, v in self.pristine.items()
                                  if "Models_L0" not in k or "Minmi" not in k})
        self.assertTrue(si.install_blockers(self.journal, lambda: False))
        forced = self.restore(force=True)
        self.assertEqual(forced["unresolved"], [])
        self.assertEqual(digest_tree(self.game), self.pristine)

    def test_live_change_between_plan_and_deploy_aborts_deploy(self):
        def sneaky(staged, meta):
            edit(staged, meta)
            if meta["seed"] == 2:           # something rewrites a live file during staging
                with open(self.targets[0]["ovl"], "ab") as fh:
                    fh.write(b"patched")

        with self.assertRaises(si.InstallError):
            self.install(edit=sneaky)
        for k, v in digest_tree(self.game).items():
            if "Minmi_Male.ovl" not in k:
                self.assertEqual(v, self.pristine[k], k)

    def test_game_running_refuses_install_and_restore(self):
        with self.assertRaises(si.UnsafeState):
            self.install(game_running=lambda: True)
        self.assertFalse(os.path.exists(self.journal))
        self.install()
        with self.assertRaises(si.UnsafeState):
            self.restore(game_running=lambda: True)
        self.assertNotEqual(digest_tree(self.game), self.pristine)

    def test_unfinished_run_blocks_a_new_install(self):
        self.install()
        with self.assertRaises(si.UnsafeState):
            self.install()

    def test_overlapping_run_in_another_process_is_refused(self):
        code = ("import sys, time; sys.path.insert(0, %r); sys.path.insert(0, %r)\n"
                "import coeff_table\nwith coeff_table.locked(%r):\n"
                "    print('held', flush=True); time.sleep(3)\n"
                % (HERE, os.path.dirname(HERE), self.journal))
        os.makedirs(self.work, exist_ok=True)
        holder = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with self.assertRaises(coeff_table.TableBusy):
                self.install(lock_timeout=0.3)
            self.assertEqual(digest_tree(self.game), self.pristine)
        finally:
            holder.wait(timeout=10)
            holder.stdout.close()

    def test_folder_with_two_ovls_is_refused(self):
        with open(os.path.join(os.path.dirname(self.targets[0]["ovl"]), "Other.ovl"), "wb") as fh:
            fh.write(b"x")
        with self.assertRaises(si.InstallError):
            self.install()
        self.assertFalse(os.path.exists(os.path.join(self.work)) and
                         any(n.startswith("SweepRun_") for n in os.listdir(self.work)))


class Legacy(unittest.TestCase):
    def test_legacy_changed_after(self):
        d = tempfile.mkdtemp()
        try:
            live = os.path.join(d, "x.ovl")
            open(live, "wb").close()
            bak = os.path.join(d, "Backup_SeedSweepV2_20260807_153418")
            t = si.legacy_run_time(bak)
            self.assertIsNotNone(t)
            os.utime(live, (t + 3600, t + 3600))
            self.assertFalse(si.legacy_changed_after(live, bak))
            os.utime(live, (t + 13 * 86400, t + 13 * 86400))
            self.assertTrue(si.legacy_changed_after(live, bak))
            self.assertFalse(si.legacy_changed_after(live, os.path.join(d, "weird")))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
