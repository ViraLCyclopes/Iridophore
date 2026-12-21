"""Restore the seed sweep: the journaled run first, then any LEGACY (.ovl-only) backups.

JOURNALED RUNS (`sweep_install`) back up every file of every OVL family with hashes, so restore is
exact: files still holding what the sweep deployed are put back, files the sweep created are
removed, and anything that changed since is reported and left alone.

LEGACY BACKUPS predate the journal. `gen_seedsweep_v2.py` used to back up only the `.ovl` while
`update_aux` also rewrote the `.aux`/`.ovs.*` companions, and `stage_females()` never wrote its
hosts back to the manifest -- so the BACKUP FOLDER is treated as the source of truth, and the live
path of an unrecorded backup is rebuilt from the species' realm. Two limits are stated, not hidden:

  * coverage: only the .ovl can come back. Verify the game files with Steam afterwards.
  * no hashes: a live file modified well AFTER that sweep ran (a game update, a Steam verify) is
    NOT the sweep's edit any more, and copying the old backup over it would DOWNGRADE it. Those are
    listed and skipped unless `--force-legacy`.

    python restore_seedsweep_all.py              # dry run: print exactly what WOULD be done
    python restore_seedsweep_all.py --apply      # do it (THE GAME MUST BE CLOSED)

Close JWE3 first. It holds the .ovl/.aux open while running and a copy fails partway through.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
import _hpaths  # noqa: E402
import sweep_install  # noqa: E402
# The manifest is the ONLY record of which OVLs a legacy run modified and where their backups are,
# so it lives in your config folder, not inside the install where an update would delete it.
MANIFEST = _hpaths.manifest()


def _dino_dir(manifest):
    """The game's dinosaur folder, inferred from any live path the manifest recorded."""
    for h in manifest["hosts"]:
        # ...\ovldata\Dinosaurs\<Realm>\<Species>\<Sex>\<Species>_<Sex>.ovl  -> up 4
        d = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(h["ovl"]))))
        if os.path.isdir(d):
            return d
    raise SystemExit("cannot locate the game dinosaur folder from the manifest")


def plan():
    """[(backup_path, live_path, identical, changed_after_sweep)] for every LEGACY backup on disk.

    Empty for a journaled manifest -- those backups are restored by `sweep_install`. A manifest that
    cannot map backups to live files RAISES: unknown must never read as "nothing to restore".
    """
    man = json.load(open(MANIFEST))
    if man.get("journal"):
        return []
    if not man.get("backup") or not man.get("hosts"):
        raise SystemExit("the sweep manifest records no backup folder or hosts, so legacy backups "
                         "cannot be mapped to live files: %s" % MANIFEST)
    backup_dir = man["backup"]
    if not os.path.isdir(backup_dir):
        raise SystemExit("backup folder is gone: %s" % backup_dir)

    known = {}                      # Species -> realm, from the rows the manifest did record
    live_by_name = {}               # <Species>_<Sex>.ovl -> live path
    for h in man["hosts"]:
        known[h["species"]] = h["realm"]
        live_by_name[os.path.basename(h["ovl"])] = h["ovl"]

    dino_dir = _dino_dir(man)
    rows = []
    for name in sorted(os.listdir(backup_dir)):
        if not name.lower().endswith(".ovl"):
            continue
        bak = os.path.join(backup_dir, name)
        live = live_by_name.get(name)
        if live is None:
            # not in the manifest (the Females): rebuild the path from the species' realm
            species, sex = name[:-4].rsplit("_", 1)
            realm = known.get(species)
            candidates = ([os.path.join(dino_dir, realm, species, sex, name)] if realm else
                          [os.path.join(dino_dir, r, species, sex, name)
                           for r in sorted(os.listdir(dino_dir))
                           if os.path.isdir(os.path.join(dino_dir, r))])
            live = next((c for c in candidates if os.path.isfile(c)), None)
        if live is None:
            rows.append((bak, None, False, False))
            continue
        same = (os.path.getsize(bak) == os.path.getsize(live)
                and open(bak, "rb").read() == open(live, "rb").read())
        after = (not same) and sweep_install.legacy_changed_after(live, backup_dir)
        rows.append((bak, live, same, after))
    return rows


def _game_running():
    import harvest_state
    return harvest_state.game_is_running()


def restore_journal(apply_it):
    """Restore the journaled run, if any. Returns an exit code contribution (0 ok, 5 unresolved)."""
    journal = os.environ.get("JWE3_SWEEP_JOURNAL") or sweep_install.default_journal()
    modified = sweep_install.modified_files(journal)
    if not modified:
        return 0
    print("journaled sweep: %d live file(s) still hold sweep edits" % len(modified))
    for p in modified:
        print("  restore <- %s" % p)
    if not apply_it:
        return 0
    try:
        report = sweep_install.restore(journal_path=journal, game_running=_game_running)
    except sweep_install.UnsafeState as e:
        print("REFUSED: %s" % e)
        return 1
    print("restored %d, removed %d created, run state %s"
          % (len(report["restored"]), len(report["removed"]), report["state"]))
    for path, why in report["unresolved"]:
        print("  UNRESOLVED %s: %s" % (path, why))
    return 5 if report["unresolved"] else 0


def main(apply_it, force_legacy=False):
    code = restore_journal(apply_it)
    if code == 1:
        return code

    try:
        rows = plan() if os.path.isfile(MANIFEST) else []
    except (SystemExit, KeyError, ValueError) as e:
        print("legacy restore unavailable: %s" % e)
        return 1
    if not rows:
        if not apply_it:
            print("\nDRY RUN. Nothing was written.")
        return code
    missing = [b for b, l, _s, _a in rows if l is None]
    stale = [(b, l) for b, l, same, after in rows if l is not None and not same and after]
    modified = [(b, l) for b, l, same, after in rows
                if l is not None and not same and (force_legacy or not after)]
    clean = [1 for _b, l, same, _a in rows if l is not None and same]

    print("\nlegacy backups found : %d" % len(rows))
    print("already clean        : %d" % len(clean))
    print("still modified       : %d" % len(modified if force_legacy else
                                           [m for m in modified if m not in stale]))
    if missing:
        print("NO LIVE PATH         : %d  %s" % (len(missing), [os.path.basename(m) for m in missing]))
    if stale:
        print("CHANGED AFTER SWEEP  : %d -- %s" % (
            len(stale), "WILL BE OVERWRITTEN (--force-legacy)" if force_legacy else
            "skipped: restoring would DOWNGRADE a newer file (game update?)"))
        for _b, live in stale:
            print("  newer <- %s" % live)
    for _bak, live in modified:
        print("  restore <- %s" % os.path.basename(live))
    if modified:
        print("\n" + sweep_install.LEGACY_COVERAGE)
    if not apply_it:
        print("\nDRY RUN. Nothing was written. Re-run with --apply (with JWE3 CLOSED) to restore.")
        return code
    if _game_running():
        print("\nREFUSED: Jurassic World Evolution 3 is running. Close it first.")
        return 1

    done = 0
    for bak, live in modified:
        try:
            sweep_install._atomic_copy(bak, live)
            done += 1
        except PermissionError:
            print("\nPERMISSION DENIED on %s -- JWE3 is still running. Close it and re-run; the %d "
                  "already restored are fine." % (os.path.basename(live), done))
            return 1
    print("\nrestored %d legacy OVLs" % done)
    return code


if __name__ == "__main__":
    sys.exit(main("--apply" in sys.argv, force_legacy="--force-legacy" in sys.argv))
