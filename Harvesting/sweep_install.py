"""Stage, verify, deploy and restore seed-sweep edits to COMPLETE OVL families, with a journal.

WHY. The sweep used to save straight into the live game install and back up only the `.ovl`. A
dinosaur OVL is a FAMILY -- `<Stem>.ovl`, a hashed `.aux`, and up to a dozen `<Stem>.ovs.*` streams
-- and `update_aux` rewrites the `.aux`. A failed save can truncate the `.ovl` and any unwritten
`.ovs` stream in place (it destroyed a live Deinosuchus install on 2026-08-23), and restoring only
the `.ovl` leaves a mixed family that fails to load. Restore also copied backups back blindly, so
a game update that landed after a sweep would be silently DOWNGRADED by "restore".

THE RULES, in order:

  1. PLAN      inventory every target family and hash every file, before writing anything
  2. GUARD     refuse if the game is running, another run holds the lock, or an earlier run is
               not finished (a new backup of an edited file would destroy the pristine original)
  3. BACK UP   copy every family file, verify each copy against the planned hash
  4. STAGE     copy the PRISTINE backup into a staging folder and edit THERE (`edit`), reopen and
               check it (`verify`), then hash the staged family, including any new `.aux`
  5. DEPLOY    only after every family staged and verified. Per file: temp copy beside the live
               file, then `os.replace`. Refuse any live file whose hash no longer matches the plan.
  6. RESTORE   from the recorded inventory. A live file is put back only if it is still what we
               deployed (or missing); anything else changed after the sweep and is REPORTED, never
               overwritten. Files the edit created are removed only if unchanged.

Replacing many files is not atomic, so every transition is journaled BEFORE it happens. After a
crash, `restore` reconciles by hash: each file is pristine, ours (staged hash), or foreign.

The journal lock is `coeff_table.locked`, an OS lock released automatically if the process dies,
shared by the CLI and the GUI (which runs the CLI), so two runs cannot overlap.

Nothing here knows about FGMs or cobra-tools -- `edit` and `verify` are supplied by the caller
(`gen_seedsweep_v2`), which is what keeps this testable against fixture folders.

Run:  python -m unittest test_sweep_install -v
"""
import hashlib
import json
import os
import shutil
import time

import _hpaths  # noqa: F401  (package root on sys.path)
import coeff_table

JOURNAL_VERSION = 1

# run states
PLANNED, BACKING_UP, STAGING, DEPLOYING = "planned", "backing_up", "staging", "deploying"
DEPLOYED, ABORTED, ROLLED_BACK = "deployed", "aborted", "rolled_back"
RESTORED, RESTORE_INCOMPLETE = "restored", "restore_incomplete"
#: a run in one of these states left the install as it found it -- a new run may start
FINISHED = (ABORTED, ROLLED_BACK, RESTORED)
#: family states in which this run may have written live files
DEPLOY_STATES = ("deploying", "deployed", "restore_incomplete")


class InstallError(RuntimeError):
    pass


class UnsafeState(InstallError):
    """Refused before touching anything: game running, unfinished run, unexpected live files."""


class Cancelled(InstallError):
    """The user cancelled at a recoverable boundary -- before anything live was written."""


class SkipFamily(Exception):
    """Raised by `edit` when a target turns out to be unsuitable. The family is dropped, not fatal."""


def default_journal():
    return os.path.join(_hpaths.work_dir(), "sweep_journal.json")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def family_files(ovl_path):
    """Filenames of the family `ovl_path` belongs to: <stem>.ovl, <stem>.ovs.*, and the .aux files.

    `.aux` names are hashes, not stems, so they are attributed by FOLDER -- which is only sound when
    the folder holds exactly one OVL. Anything else is refused rather than guessed.
    """
    folder, name = os.path.split(os.path.abspath(ovl_path))
    stem = name[:-4] if name.lower().endswith(".ovl") else None
    if not stem or not os.path.isfile(ovl_path):
        raise InstallError("not an existing .ovl: %s" % ovl_path)
    files = sorted(f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f)))
    ovls = [f for f in files if f.lower().endswith(".ovl")]
    if len(ovls) != 1:
        raise InstallError("%s holds %d OVLs; .aux companions cannot be attributed safely"
                           % (folder, len(ovls)))
    return [f for f in files if f == name or f.lower().startswith(stem.lower() + ".ovs.")
            or f.lower().endswith(".aux")]


def snapshot(folder, names):
    return {n: {"sha256": sha256(os.path.join(folder, n)),
                "size": os.path.getsize(os.path.join(folder, n))} for n in names}


def _atomic_copy(src, dest):
    """Copy `src` over `dest` via a temp file in dest's folder, so dest is never half-written."""
    tmp = os.path.join(os.path.dirname(dest),
                       ".%s.sweep-%d.tmp" % (os.path.basename(dest), os.getpid()))
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# -- journal -------------------------------------------------------------------------------------
def load_journal(path):
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        j = json.load(fh)
    if not isinstance(j, dict) or j.get("version") != JOURNAL_VERSION:
        raise InstallError("unrecognised sweep journal %s (version %r)"
                           % (path, j.get("version") if isinstance(j, dict) else None))
    return j


def _save(path, journal):
    journal["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    coeff_table.atomic_json(path, journal)


def install_blockers(journal_path, game_running):
    """Reasons a new run must not start. Shared by the CLI and the GUI."""
    reasons = []
    try:
        j = load_journal(journal_path)
    except (InstallError, ValueError) as e:
        return ["the sweep journal is unreadable (%s); inspect it before installing" % e]
    if j is not None and j.get("state") not in FINISHED:
        reasons.append(
            "an earlier sweep run is '%s' (%s). Restore it first -- installing now would back up "
            "edited files as if they were originals." % (j.get("state"), j.get("run_id")))
    if game_running():
        reasons.append("Jurassic World Evolution 3 is running. Close it first.")
    return reasons


def modified_files(journal_path):
    """Live files the journaled run deployed and has not restored (empty if none, or no journal)."""
    try:
        j = load_journal(journal_path)
    except (InstallError, ValueError):
        return ["(unreadable sweep journal %s)" % journal_path]
    if not j:
        return []
    out = []
    for fam in j["families"]:
        if fam["state"] in DEPLOY_STATES:
            out.extend(os.path.join(fam["dir"], n) for n, meta in fam["staged"].items()
                       if fam["pristine"].get(n, {}).get("sha256") != meta["sha256"])
    return out


def _check_not_ours(previous, families):
    """Refuse to back up a live file an earlier run deployed and never restored: not an original."""
    if not previous:
        return
    for old in previous.get("families", []):
        for fam in families:
            if old["dir"].lower() != fam["dir"].lower():
                continue
            for n, meta in fam["pristine"].items():
                staged = old.get("staged", {}).get(n, {}).get("sha256")
                original = old.get("pristine", {}).get(n, {}).get("sha256")
                if staged and staged != original and meta["sha256"] == staged:
                    raise UnsafeState("%s is still the file an earlier sweep deployed, not an "
                                      "original; restore that run first"
                                      % os.path.join(fam["dir"], n))


# -- install -------------------------------------------------------------------------------------
def plan_families(targets):
    """Inventory + hashes for [{"key", "ovl", "meta"}]. Reads only. The inspectable plan."""
    families = []
    for t in targets:
        folder = os.path.dirname(os.path.abspath(t["ovl"]))
        names = family_files(t["ovl"])
        families.append({"key": t["key"], "dir": folder, "ovl": os.path.basename(t["ovl"]),
                         "meta": t.get("meta", {}), "pristine": snapshot(folder, names),
                         "staged": {}, "created": [], "state": PLANNED})
    if len({f["dir"].lower() for f in families}) != len(families):
        raise UnsafeState("two targets share one folder")
    if len({f["key"] for f in families}) != len(families):
        raise UnsafeState("two targets share one key")
    return families


def run_install(targets, edit, verify, *, journal_path, work_root, game_running,
                identity=None, lock_timeout=5.0, log=print, should_cancel=None):
    """Install `targets` ([{"key", "ovl", "meta"}]) through plan -> back up -> stage -> deploy.

    `edit(staged_ovl, meta)` edits the staged copy in place (may raise SkipFamily).
    `verify(staged_ovl, meta)` must return True for the staged copy to be deployable.
    `should_cancel()` is polled at RECOVERABLE boundaries only: between families while backing up
    and staging, and once more immediately before deployment. Cancelling there raises Cancelled
    with the install untouched. Deployment itself is never interrupted by a cancel -- stopping
    between replaced files is exactly the partial state the journal exists to avoid.

    Returns the final journal. Raises UnsafeState before any write, InstallError after a rollback.
    """
    def checkpoint(where):
        if should_cancel is not None and should_cancel():
            raise Cancelled("cancelled %s; nothing in the game folder was changed" % where)

    with coeff_table.locked(journal_path, timeout=lock_timeout):
        reasons = install_blockers(journal_path, game_running)
        if reasons:
            raise UnsafeState("; ".join(reasons))
        families = plan_families(targets)
        previous = load_journal(journal_path)
        _check_not_ours(previous, families)
        run_id = time.strftime("%Y%m%d_%H%M%S")
        run_dir = os.path.join(work_root, "SweepRun_" + run_id)
        if os.path.exists(run_dir):
            raise UnsafeState("run folder already exists: %s" % run_dir)
        if previous is not None:
            # keep the finished run's record beside its backups instead of overwriting it
            coeff_table.atomic_json(
                os.path.join(os.path.dirname(previous["backup_dir"]), "journal.json"), previous)
        journal = {"version": JOURNAL_VERSION, "run_id": run_id, "state": PLANNED,
                   "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "identity": identity or {},
                   "backup_dir": os.path.join(run_dir, "backup"),
                   "staging_dir": os.path.join(run_dir, "staging"), "families": families}
        _save(journal_path, journal)          # nothing on disk has changed yet
        log("planned %d families -> journal %s" % (len(families), journal_path))

        try:
            journal["state"] = BACKING_UP
            _save(journal_path, journal)
            for fam in families:
                checkpoint("while backing up")
                _backup(journal, fam)
                fam["state"] = "backed_up"
                _save(journal_path, journal)
            journal["state"] = STAGING
            _save(journal_path, journal)
            for fam in families:
                checkpoint("while staging")
                try:
                    _stage(journal, fam, edit, verify)
                except SkipFamily as e:
                    log("  skip %s: %s" % (fam["key"], e))
                    fam["state"] = "skipped"
                else:
                    fam["state"] = "verified"
                    log("  staged + verified %s (%d files)" % (fam["key"], len(fam["staged"])))
                _save(journal_path, journal)
            checkpoint("before deploying")
        except BaseException:
            # Nothing live has been touched, so the install is as it was found.
            journal["state"] = ABORTED
            try:
                _save(journal_path, journal)
            except Exception:
                pass            # journal on disk still says an earlier pre-deploy state
            raise

        journal["state"] = DEPLOYING
        _save(journal_path, journal)
        try:
            for fam in families:
                if fam["state"] == "verified":
                    _deploy(journal_path, journal, fam)
            journal["state"] = DEPLOYED
            _save(journal_path, journal)
        except BaseException as exc:
            log("deploy failed (%s: %s) -- rolling back" % (type(exc).__name__, exc))
            report = _restore_families(journal_path, journal, force=False)
            journal["state"] = ROLLED_BACK if not report["unresolved"] else RESTORE_INCOMPLETE
            _save(journal_path, journal)
            raise InstallError("deploy failed and was %s: %s" % (
                "rolled back" if not report["unresolved"] else
                "only PARTLY rolled back (%s)" % report["unresolved"], exc)) from exc
        log("deployed %d families" % sum(f["state"] == "deployed" for f in families))
        return journal


def _backup(journal, fam):
    dest = os.path.join(journal["backup_dir"], fam["key"])
    os.makedirs(dest, exist_ok=True)
    for n, meta in fam["pristine"].items():
        target = os.path.join(dest, n)
        shutil.copy2(os.path.join(fam["dir"], n), target)
        if sha256(target) != meta["sha256"]:
            raise InstallError("backup of %s does not match the planned original "
                               "(changed during the run?)" % os.path.join(fam["dir"], n))


def _stage(journal, fam, edit, verify):
    stage = os.path.join(journal["staging_dir"], fam["key"])
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    os.makedirs(stage)
    backup = os.path.join(journal["backup_dir"], fam["key"])
    for n in fam["pristine"]:
        shutil.copy2(os.path.join(backup, n), os.path.join(stage, n))
    staged_ovl = os.path.join(stage, fam["ovl"])
    edit(staged_ovl, fam["meta"])
    if not verify(staged_ovl, fam["meta"]):
        raise InstallError("staged %s failed verification" % fam["key"])
    names = sorted(f for f in os.listdir(stage) if os.path.isfile(os.path.join(stage, f)))
    # A save may retire an .aux under a new hashed name. The live original is then simply left in
    # place on deploy (nothing references it) and stays covered by the pristine inventory.
    fam["removed"] = sorted(set(fam["pristine"]) - set(names))
    fam["staged"] = snapshot(stage, names)
    fam["created"] = sorted(set(names) - set(fam["pristine"]))


def _deploy(journal_path, journal, fam):
    stage = os.path.join(journal["staging_dir"], fam["key"])
    for n, meta in fam["pristine"].items():
        live = os.path.join(fam["dir"], n)
        if not os.path.isfile(live) or sha256(live) != meta["sha256"]:
            raise InstallError("%s changed since it was planned; not deploying" % live)
    for n in fam["created"]:
        if os.path.exists(os.path.join(fam["dir"], n)):
            raise InstallError("%s already exists in the install; not deploying"
                               % os.path.join(fam["dir"], n))
    fam["state"] = "deploying"
    _save(journal_path, journal)            # recorded BEFORE the first live file changes
    for n, meta in fam["staged"].items():
        if fam["pristine"].get(n, {}).get("sha256") != meta["sha256"]:
            _atomic_copy(os.path.join(stage, n), os.path.join(fam["dir"], n))
    for n, meta in fam["staged"].items():
        if sha256(os.path.join(fam["dir"], n)) != meta["sha256"]:
            raise InstallError("deployed %s does not match its staged copy"
                               % os.path.join(fam["dir"], n))
    fam["state"] = "deployed"
    _save(journal_path, journal)


# -- restore -------------------------------------------------------------------------------------
def restore(*, journal_path, game_running, force=False, lock_timeout=5.0):
    """Put every journaled family back. Returns {"restored","clean","removed","unresolved","state"}.

    `force` overwrites files that changed after the sweep (a game update, another mod). Without it
    those are listed in `unresolved` and left alone -- restoring a stale backup over a newer file
    is a downgrade, not a restore.
    """
    empty = {"restored": [], "clean": [], "removed": [], "unresolved": []}
    with coeff_table.locked(journal_path, timeout=lock_timeout):
        journal = load_journal(journal_path)
        if journal is None:
            return dict(empty, state=None)
        if game_running():
            raise UnsafeState("Jurassic World Evolution 3 is running. Close it before restoring.")
        if not any(f["state"] in DEPLOY_STATES for f in journal["families"]):
            if journal["state"] not in FINISHED:
                journal["state"] = ABORTED        # interrupted before deploying: nothing live
                _save(journal_path, journal)
            return dict(empty, state=journal["state"])
        report = _restore_families(journal_path, journal, force=force)
        journal["state"] = RESTORED if not report["unresolved"] else RESTORE_INCOMPLETE
        _save(journal_path, journal)
        report["state"] = journal["state"]
        return report


def _restore_families(journal_path, journal, force):
    report = {"restored": [], "clean": [], "removed": [], "unresolved": []}
    for fam in journal["families"]:
        if fam["state"] not in DEPLOY_STATES:
            continue            # never deployed, or already restored: this run left it alone
        problems = []
        for n, meta in fam["pristine"].items():
            live = os.path.join(fam["dir"], n)
            bak = os.path.join(journal["backup_dir"], fam["key"], n)
            cur = sha256(live) if os.path.isfile(live) else None
            if cur == meta["sha256"]:
                report["clean"].append(live)
                continue
            if cur is not None and cur != fam["staged"].get(n, {}).get("sha256") and not force:
                problems.append((live, "changed after the sweep (game update or another tool?); "
                                       "not overwritten -- verify the game files with Steam"))
                continue
            if not os.path.isfile(bak) or sha256(bak) != meta["sha256"]:
                problems.append((live, "backup missing or damaged: %s" % bak))
                continue
            _atomic_copy(bak, live)
            if sha256(live) == meta["sha256"]:
                report["restored"].append(live)
            else:
                problems.append((live, "restored copy does not match the original"))
        for n in fam.get("created", []):
            live = os.path.join(fam["dir"], n)
            if not os.path.exists(live):
                continue
            if force or sha256(live) == fam["staged"].get(n, {}).get("sha256"):
                os.unlink(live)
                report["removed"].append(live)
            else:
                problems.append((live, "created by the sweep but changed since; not removed"))
        fam["state"] = "restored" if not problems else "restore_incomplete"
        report["unresolved"].extend(problems)
        _save(journal_path, journal)
    return report


# -- legacy (.ovl-only) backups -------------------------------------------------------------------
LEGACY_COVERAGE = ("LEGACY BACKUP: only the .ovl was backed up. The .aux and .ovs.* companions that "
                   "update_aux rewrote were NOT, so this cannot restore a complete family. After "
                   "restoring, verify the game files with Steam.")


def legacy_run_time(backup_dir):
    """Epoch seconds of a `Backup_SeedSweepV2_YYYYmmdd_HHMMSS` folder, or None."""
    parts = os.path.basename(os.path.normpath(backup_dir)).split("_")
    try:
        return time.mktime(time.strptime("_".join(parts[-2:]), "%Y%m%d_%H%M%S"))
    except ValueError:
        return None


def legacy_changed_after(live, backup_dir, slack=12 * 3600):
    """True if `live` was modified well after the legacy sweep ran -- i.e. by something else.

    Legacy runs recorded no hashes, so modification time is the only evidence left: a sweep writes
    its files during the run (and a Female staging pass the same day), while a later game update or
    Steam verify stamps them later. Unknown run time -> False, and the caller must say so.
    """
    t = legacy_run_time(backup_dir)
    return t is not None and os.path.getmtime(live) > t + slack
