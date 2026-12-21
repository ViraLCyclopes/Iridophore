"""Build a CONTIGUOUS-RUN seed sweep across many host species, for cracking the seed generator.

WHY THIS IS DIFFERENT FROM v1. The first sweep put twelve seeds on the twelve variants of one
species. That was wrong twice over: the game keeps only ~1 material block per species resident, so
one capture yielded one block; and coverage of arbitrary shipped seeds is the wrong goal anyway.

The goal now is IDENTIFICATION, not coverage. `gradOffset`/`gradAmplitude`/`gradPhase` are a
function of the seed alone (an 8-bit input) that looks like packed PRNG output, and a generator is
exposed by feeding it CONSECUTIVE inputs -- the step between seed N and seed N+1 is what reveals its
structure, and scattered samples hide it. So this stages a run of consecutive seeds, one per host
species, and relies on the measured fact that harvest yield tracks SPECIES DIVERSITY: one animal of
each host on screen gives ~one block per host.

DESIGN.
  * One seed per host OVL, written to ALL TWELVE of its variants. Whichever variant the game
    surfaces then carries the seed we wanted -- no need to control variant selection.
  * Every variant is flattened to one template so the seed is the only thing that differs; the
    template's complexity is fixed, so gradFreq is constant across the whole sweep and the three
    seed-only coefficients are isolated.
  * Each host gets a UNIQUE brightness/saturation fingerprint, checked against `all_seeds.json` so
    it collides with none of the shipped variants. This is what lets `harvest_blocks` tell the
    blocks apart -- without it every block is ambiguous across every seed (the v1 trap).

Small Male/Juvenile OVLs (~0.15 MB) are valid hosts: verified to contain all twelve variant FGMs,
and they pack in a fraction of the time a 2 MB Female takes.

INSTALLING goes through `sweep_install`: every file of every target OVL family is hashed and backed
up, edits are made and re-verified on STAGED copies, and only then deployed, with a journal that
`--restore` uses to put back exactly what was changed (and nothing that changed since).

    python gen_seedsweep_v2.py --plan-only     # the inspectable plan: targets + family inventories
    python gen_seedsweep_v2.py                 # stage, verify, deploy (journaled)
    python gen_seedsweep_v2.py --with-females  # ...also each Male host's Female OVL, same run
    python gen_seedsweep_v2.py --restore       # restore the journaled run
    python gen_seedsweep_v2.py --selftest      # validate the plan, touch no game file
"""
import json
import logging
import os
import shutil
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
import _hpaths  # noqa: E402  (package paths; puts the package + vendor/ on sys.path)
RESEARCH = _hpaths.PKG                                   # for the vendored module imports below
KIT = os.environ.get("JWE3_BACKUP_DIR") or _hpaths.backup_root()

import jwe3_config
import sweep_install  # noqa: E402  (staging / journal / restore backend)
REPO = jwe3_config.get("cobra_tools")
GAME = "Jurassic World Evolution 3"


def find_dinodir():
    """The game's `...\\ovldata\\Content0\\Dinosaurs`, from the shared config.

    Resolution (env -> config file -> Steam's own library list on every drive) lives in
    `jwe3_config`, so this script, the editor and the Blender add-on all agree on which install is
    being modded. Set it once with `python setup_gui.py`; hard-coding a `C:\\Program Files (x86)\\`
    path only ever worked on one machine.
    """
    sys.path.insert(0, os.path.dirname(HERE))          # VariantEditor/
    import jwe3_config
    ovldata = jwe3_config.get("game_dir")
    if not ovldata:
        return None
    dino = os.path.join(ovldata, "Content0", "Dinosaurs")
    return dino if os.path.isdir(dino) else None


DINODIR = find_dinodir() or ""

MANIFEST = _hpaths.manifest()
SEED_TABLE = _hpaths.seed_table()
FINGERPRINTS = _hpaths.FINGERPRINTS          # ships with the package (read-only input table)

TEMPLATE_SPECIES = "Spinosaurus"
TEMPLATE_REALM = "Land"
TEMPLATE_VARIANT = "variant_01_07.fgm"

SEED_LO, SEED_HI = 0, 63          # the contiguous run to complete
FINGERPRINT_FIELDS = ("u_globalColourBrightnessBase", "u_globalColourBrightnessPalette",
                      "u_globalColourSaturationBase", "u_globalColourSaturationPalette")


def _cobra():
    sys.path.insert(0, REPO)
    if not hasattr(logging, "success"):
        logging.success = lambda *a, **k: None
    logging.disable(logging.WARNING)
    from utils.config import Config
    from generated.formats.ovl import OvlFile
    return Config, OvlFile


def species_ovl(species, sex, realm):
    return os.path.join(DINODIR, realm, species, sex, f"{species}_{sex}.ovl")


def open_ovl(path, Config, OvlFile):
    ovl = OvlFile()
    cfg = Config(REPO)
    cfg.load()
    ovl.cfg = cfg
    ovl.game = GAME
    ovl.load_hash_table()
    ovl.load(path, {"game": GAME})
    return ovl


def variant_loaders(ovl):
    out = [(n, l) for n, l in ovl.loaders.items()
           if n.endswith(".fgm") and getattr(l.header, "shader_name", "") == "DinosaurLayered_Variant"]
    out.sort(key=lambda t: t[0])
    return out


def param_dict(loader):
    a = loader.header.attributes.data
    v = loader.header.value_foreach_attributes.data
    return {a[i].name: [x for x in v[i].value] for i in range(len(a))}


def apply(loader, seed, template, fingerprint):
    a = loader.header.attributes.data
    v = loader.header.value_foreach_attributes.data
    fp = dict(zip(FINGERPRINT_FIELDS, fingerprint))
    for i in range(len(a)):
        name = a[i].name
        if name == "u_globalPaletteSeed":
            v[i].value[0] = seed
        elif name in fp:
            v[i].value[0] = fp[name]
        elif name in template:
            src = template[name]
            for j in range(len(v[i].value)):
                v[i].value[j] = src[j]
    loader.write_memory_data()


def held_seeds():
    """Every seed whose coefficients we already hold. ONE definition, used by plan and selftest.

    Reads the LAYERED store (`coeff_store`), which is the shipped table plus everything the user
    has harvested. `export_palette.by_seed()` sees only the shipped half, so using it here made the
    planner blind to its own results -- it re-staged the same seeds every pass and the plan looked
    frozen no matter how much was banked. The selftest asserted contiguity against a DIFFERENT
    held-set than the planner used, so it could not catch that; hence one function for both.
    """
    sys.path.insert(0, RESEARCH)
    try:
        import coeff_store
        return set(coeff_store.harvested_seeds())
    except Exception:
        # Bare checkout without the layered store: still plans, just conservatively. Re-staging a
        # held seed only wastes capture time; skipping a missing one would lose it silently.
        import export_palette as ep
        return set(ep.by_seed())


#: Realms hosts are drawn from. The game's folders are Air / Land / Shared / Water -- this used to
#: list "Marine", which does not exist, so its intent (aquatic hosts) silently did nothing. Water
#: hosts need a lagoon to spawn, so they stay opt-in: `--realms Land,Air,Water`.
HOST_REALMS = ("Land", "Air")


def realms():
    """Realm folders that actually exist under the dinosaur folder."""
    if not os.path.isdir(DINODIR):
        return []
    return sorted(d for d in os.listdir(DINODIR) if os.path.isdir(os.path.join(DINODIR, d)))


def enumerate_hosts(host_realms=HOST_REALMS):
    """[(species, sex, realm, size)] for every dinosaur OVL in `host_realms`, smallest first.

    Sexless species (IndominusRex has no Female folder) simply contribute fewer rows: every path
    is checked, none is assumed.
    """
    hosts = []
    for realm in realms():
        if realm not in host_realms:
            continue
        base = os.path.join(DINODIR, realm)
        for sp in sorted(os.listdir(base)):
            for sex in ("Female", "Male", "Juvenile"):
                p = species_ovl(sp, sex, realm)
                if os.path.isfile(p):
                    hosts.append((sp, sex, realm, os.path.getsize(p)))
    hosts.sort(key=lambda h: h[3])
    return hosts


def parse_seed_range(text):
    """"64-127" or "12" -> (lo, hi), validated against the seed field's 0..255."""
    parts = [x.strip() for x in str(text).split("-")]
    if len(parts) == 1:
        parts = parts * 2
    if len(parts) != 2 or not all(x.isdigit() for x in parts):
        raise ValueError("seed range must look like 64-127, got %r" % text)
    lo, hi = int(parts[0]), int(parts[1])
    if not 0 <= lo <= hi <= 255:
        raise ValueError("seed range must lie within 0-255 with lo <= hi, got %r" % text)
    return lo, hi


def plan_batch(exclude=(), host_realms=HOST_REALMS, seed_range=(SEED_LO, SEED_HI), batch=None):
    """The next batch of a sweep. Never touches a game file.

    Returns {"seeds", "hosts", "fingerprints", "wanted", "remaining", "capacity"}: `wanted` is every
    unheld seed in `seed_range`, `seeds` the ones this batch stages (the lowest first), `remaining`
    how many are left for later batches, and `capacity` how many one batch CAN stage -- the number
    of distinct host species left after exclusions, capped by the shipped fingerprint count.

    An empty `wanted` is a normal answer ("everything in range is held"), not an error. The old
    planner refused outright when the range held more seeds than there were hosts, which made
    anything beyond the first 64 seeds unreachable.

    `exclude` drops host SPECIES by name -- for re-staging a seed that produced nothing on its last
    host, where reusing that host would just repeat the result.

    HELD COMES FROM `coeff_store`, NOT `export_palette.by_seed()`. `by_seed` reads only the SHIPPED
    coefficient table, so every seed the user has actually harvested was invisible here and the
    planner re-staged it pass after pass. Measured 2026-08-07: `by_seed` reported 110 seeds against
    coeff_store's 124, and of the 14 seeds it wanted to stage across 0..63 only TWO (0 and 59) were
    genuinely missing.
    """
    lo, hi = seed_range
    if not 0 <= lo <= hi <= 255:
        raise ValueError("seed range must lie within 0-255, got %r" % (seed_range,))
    held = held_seeds()
    wanted = sorted(set(range(lo, hi + 1)) - held)
    # the template species itself must not be a host, or we would overwrite our own template
    # source -- and exclusions come BEFORE the capacity count, or it counts hosts it then drops
    hosts = [h for h in enumerate_hosts(host_realms)
             if h[0] not in set(exclude) and h[0] != TEMPLATE_SPECIES]
    # one seed per SPECIES: two sexes of one species would put two seeds on one species' material
    seen, unique = set(), []
    for h in hosts:
        if h[0] not in seen:
            seen.add(h[0])
            unique.append(h)
    with open(FINGERPRINTS, encoding="utf-8") as fh:
        fps = json.load(fh)
    capacity = min(len(unique), len(fps))
    size = capacity if batch is None else max(0, min(int(batch), capacity))
    if wanted and size == 0:
        raise RuntimeError("no host capacity: %d host species and %d fingerprints after exclusions"
                           % (len(unique), len(fps)))
    seeds = wanted[:size]
    return {"seeds": seeds, "hosts": unique[:len(seeds)], "fingerprints": fps[:len(seeds)],
            "wanted": wanted, "remaining": len(wanted) - len(seeds), "capacity": capacity}


def plan(exclude=(), host_realms=HOST_REALMS, seed_range=(SEED_LO, SEED_HI), batch=None):
    """(seeds, hosts, fingerprints) for the next batch -- see `plan_batch`."""
    b = plan_batch(exclude, host_realms, seed_range, batch)
    return b["seeds"], b["hosts"], b["fingerprints"]


def build_targets(seeds, hosts, fps, with_females=False):
    """Install targets for `sweep_install`: one per host OVL, plus optional Female companions.

    WHY FEMALES. For some species the MALE renders the FEMALE's shared variant FGM (Dilophosaurus),
    so editing only the Male OVL has no visible effect. `--with-females` stages the Female OVL of
    each Male host with the SAME seed and fingerprint in the same run, so both resolve to one
    consistent material instead of being staged by a second, separately-restored pass.
    """
    targets = []
    keys = set()
    for seed, (sp, sex, realm, _sz), fp in zip(seeds, hosts, fps):
        meta = {"species": sp, "sex": sex, "realm": realm, "seed": int(seed),
                "fingerprint": [float(x) for x in fp]}
        targets.append({"key": f"{sp}_{sex}", "ovl": species_ovl(sp, sex, realm), "meta": meta})
        keys.add(f"{sp}_{sex}")
    if with_females:
        for t in list(targets):
            m = t["meta"]
            fem = species_ovl(m["species"], "Female", m["realm"])
            key = f"{m['species']}_Female"
            if m["sex"] != "Female" and key not in keys and os.path.isfile(fem):
                targets.append({"key": key, "ovl": fem, "meta": dict(m, sex="Female")})
                keys.add(key)
    return targets


def seed_row(ovl_name, meta, template):
    """One row of `seedsweep_seeds.json` -- the capture-identification table for a staged host.

    A DICT per host, not a bare seed number: `harvest_blocks` identifies a captured block by these
    f16 fingerprint fields, and `harvest_state` reads the seeds back out of `u_globalPaletteSeed`.
    """
    fp = meta["fingerprint"]
    return {
        "ovl": ovl_name, "fgm": f"{meta['species'].lower()}_variant_01_00.fgm",
        "u_globalColourBrightnessBase": fp[0],
        "u_globalColourBrightnessPalette": fp[1],
        "u_globalColourSaturationBase": fp[2],
        "u_globalColourSaturationPalette": fp[3],
        "u_globalColourRotationOffsetBase": float(template["u_globalColourRotationOffsetBase"][0]),
        "u_globalColourRotationOffsetPalette": float(template["u_globalColourRotationOffsetPalette"][0]),
        "u_globalPaletteSeed": meta["seed"],
        "u_globalPaletteMaximumComplexity": int(round(template["u_globalPaletteMaximumComplexity"][0])),
        "u_instancePaletteOffset": float(template["u_instancePaletteOffset"][0]),
        "u_instancePaletteScale": float(template["u_instancePaletteScale"][0]),
        "u_instancePaletteStrength": float(template["u_instancePaletteStrength"][0]),
        "u_globalKeyType": 0,
    }


def _cobra_identity():
    head = None
    try:
        import subprocess
        head = subprocess.run(["git", "-C", REPO, "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except Exception:
        pass
    return {"cobra_tools": REPO, "cobra_head": head, "game_dir": jwe3_config.get("game_dir"),
            "dino_dir": DINODIR}


def _game_running():
    import harvest_state
    return harvest_state.game_is_running()


def journal_path():
    return os.environ.get("JWE3_SWEEP_JOURNAL") or sweep_install.default_journal()


def main(exclude=(), with_females=False, host_realms=HOST_REALMS, plan_only=False,
         seed_range=(SEED_LO, SEED_HI), batch=None):
    """Plan, stage, verify and deploy one sweep batch through `sweep_install`."""
    b = plan_batch(exclude, host_realms, seed_range, batch)
    seeds, hosts, fps = b["seeds"], b["hosts"], b["fingerprints"]
    if not seeds:
        print("nothing to stage: every seed in %d..%d is already held" % seed_range)
        return 0
    targets = build_targets(seeds, hosts, fps, with_females)
    families = sweep_install.plan_families(targets)
    print(f"plan: {len(seeds)} seeds {seeds[0]}..{seeds[-1]} onto {len(targets)} OVL families "
          f"(range {seed_range[0]}-{seed_range[1]}: {len(b['wanted'])} unheld, "
          f"{b['remaining']} left for later batches; one batch holds up to {b['capacity']})")
    for fam in families:
        m = fam["meta"]
        print("  seed %3d -> %-28s %d files (%s)" % (
            m["seed"], fam["key"], len(fam["pristine"]),
            ", ".join(sorted(os.path.splitext(n)[1] or n for n in fam["pristine"]))))
    if plan_only:
        print(json.dumps({"targets": targets, "families": families}, indent=1))
        return 0

    Config, OvlFile = _cobra()
    tovl = open_ovl(species_ovl(TEMPLATE_SPECIES, "Female", TEMPLATE_REALM), Config, OvlFile)
    tl = [l for n, l in variant_loaders(tovl) if n.endswith(TEMPLATE_VARIANT)]
    if not tl:
        sys.exit("template variant not found")
    template = param_dict(tl[0])
    print(f"template: {TEMPLATE_SPECIES} {TEMPLATE_VARIANT}, {len(template)} params")

    def edit(staged_ovl, meta):
        ovl = open_ovl(staged_ovl, Config, OvlFile)
        vls = variant_loaders(ovl)
        # Most species have 12 variant FGMs; a few (Velociraptor, Coelophysis, ...) have 24 across
        # two cosmetic sets. Apply the seed to ALL of them -- whichever one the game surfaces then
        # carries it. Fewer than 12 means the variants live elsewhere (a Female whose Male owns
        # them), so the family is skipped rather than failing the whole run.
        if len(vls) < 12:
            raise sweep_install.SkipFamily(f"only {len(vls)} variant FGMs")
        meta["variant_count"] = len(vls)
        for _n, l in vls:
            apply(l, meta["seed"], template, meta["fingerprint"])
        ovl.save(staged_ovl, commands={"update_aux": True})

    def verify(staged_ovl, meta):
        """Reopen the SAVED staged copy and check every variant carries exactly what was written."""
        vls = variant_loaders(open_ovl(staged_ovl, Config, OvlFile))
        if len(vls) != meta.get("variant_count"):
            print(f"  VERIFY {meta['species']} {meta['sex']}: {len(vls)} variants after save, "
                  f"{meta.get('variant_count')} before")
            return False
        want = dict(zip(FINGERPRINT_FIELDS, meta["fingerprint"]))
        for name, l in vls:
            p = param_dict(l)
            if int(round(p["u_globalPaletteSeed"][0])) != meta["seed"]:
                print(f"  VERIFY {name}: seed {p['u_globalPaletteSeed'][0]} != {meta['seed']}")
                return False
            for field, value in want.items():
                if struct.pack("<f", p[field][0]) != struct.pack("<f", value):
                    print(f"  VERIFY {name}: {field} {p[field][0]} != {value}")
                    return False
        return True

    # The GUI cancels an install by creating this file; the backend only looks at it between
    # families and before deployment (see sweep_install.run_install).
    cancel_file = os.environ.get("JWE3_SWEEP_CANCEL_FILE")
    try:
        journal = sweep_install.run_install(
            targets, edit, verify, journal_path=journal_path(), work_root=KIT,
            game_running=_game_running, identity=_cobra_identity(), log=print,
            should_cancel=(lambda: os.path.exists(cancel_file)) if cancel_file else None)
    except sweep_install.Cancelled as e:
        print(f"CANCELLED: {e}")
        return 6
    except sweep_install.UnsafeState as e:
        print(f"REFUSED (nothing was changed): {e}")
        return 3
    except sweep_install.InstallError as e:
        print(f"INSTALL FAILED: {e}")
        return 4

    deployed = [f for f in journal["families"] if f["state"] == "deployed"]
    manifest = {"template": [TEMPLATE_SPECIES, TEMPLATE_VARIANT], "journal": journal_path(),
                "run_id": journal["run_id"], "backup": journal["backup_dir"], "hosts": []}
    seed_rows = []
    for fam in deployed:
        m = fam["meta"]
        manifest["hosts"].append({"species": m["species"], "sex": m["sex"], "realm": m["realm"],
                                  "seed": m["seed"], "fingerprint": m["fingerprint"],
                                  "ovl": os.path.join(fam["dir"], fam["ovl"]),
                                  "backup": os.path.join(journal["backup_dir"], fam["key"])})
        seed_rows.append(seed_row(fam["ovl"], m, template))
    import harvest_integrity
    harvest_integrity.atomic_json(MANIFEST, manifest)
    # Preserve this run's identity when a later run reuses the same fingerprints.
    snapshot = os.path.join(os.path.dirname(journal["backup_dir"]), "seedsweep_seeds.json")
    harvest_integrity.atomic_json(snapshot, seed_rows)
    harvest_integrity.atomic_json(SEED_TABLE, seed_rows)
    print(f"\ncapture association table -> {snapshot}")
    print(f"manifest   -> {MANIFEST}")
    print(f"seed table -> {SEED_TABLE}  ({len(seed_rows)} rows)")
    print(f"journal    -> {journal_path()}")
    print(f"\n{len(deployed)} families deployed. Spawn ONE animal of each host species, then capture.")
    print("Restore afterwards with: python gen_seedsweep_v2.py --restore")
    return 0


def restore(force=False):
    """Restore the journaled run. Files changed after the sweep are reported, not overwritten."""
    try:
        report = sweep_install.restore(journal_path=journal_path(), game_running=_game_running,
                                       force=force)
    except sweep_install.UnsafeState as e:
        print(f"REFUSED: {e}")
        return 3
    if report["state"] is None:
        print("no journaled sweep run. For backups made before the journal existed, use "
              "restore_seedsweep_all.py (legacy, .ovl-only).")
        return 0
    print(f"restored {len(report['restored'])} files, removed {len(report['removed'])} created "
          f"files, {len(report['clean'])} already original; run state: {report['state']}")
    for path, why in report["unresolved"]:
        print(f"  UNRESOLVED {path}: {why}")
    return 0 if not report["unresolved"] else 5


def stage_females(only_missing=True):
    """Superseded: Female companions are now staged inside the install run (`--with-females`).

    Staging them as a second pass is what left 29 modified Female OVLs unrecorded in the manifest,
    and it cannot pass the journal's guard anyway: the first run is still deployed.
    """
    sys.exit("--females is superseded. Restore the current sweep, then re-install with "
             "`python gen_seedsweep_v2.py --with-females` so Male and Female targets are "
             "planned, backed up and restored as one run.")


def selftest():
    """Validate a plan against the real install and held table. Touches no game file."""
    held = held_seeds()
    for rng in ((SEED_LO, SEED_HI), (0, 255)):
        b = plan_batch(seed_range=rng)
        seeds, hosts, fps = b["seeds"], b["hosts"], b["fingerprints"]
        assert seeds == sorted(seeds), "seeds must be sorted"
        assert not set(seeds) & held, "a held seed was staged"
        assert all(rng[0] <= s <= rng[1] for s in seeds), (rng, seeds)
        assert seeds == b["wanted"][:len(seeds)], "a batch must take the LOWEST unheld seeds"
        assert len(seeds) + b["remaining"] == len(b["wanted"])
        assert len(seeds) <= b["capacity"]
        assert len(hosts) == len(seeds) == len(fps), (len(hosts), len(seeds), len(fps))
        assert len({h[0] for h in hosts}) == len(hosts), "two seeds on one host species"
        assert all(h[0] != TEMPLATE_SPECIES for h in hosts), "template species used as host"

        def key(fp):
            f16 = lambda x: struct.unpack("<H", struct.pack("<e", x))[0]
            return (f16(fp[0]) | (f16(fp[1]) << 16), f16(fp[2]) | (f16(fp[3]) << 16))
        assert len({key(f) for f in fps}) == len(fps), "duplicate fingerprint"
    small = plan_batch(seed_range=(0, 255), batch=3)
    assert len(small["seeds"]) == min(3, len(small["wanted"]))
    for bad in ("300-310", "9-3", "x"):
        try:
            parse_seed_range(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("accepted seed range %r" % bad)
    assert parse_seed_range("64-127") == (64, 127) and parse_seed_range("5") == (5, 5)
    full = plan_batch(seed_range=(0, 255))
    print(f"selftest ok - next batch {len(full['seeds'])} seeds "
          f"{full['seeds'][:1]}..{full['seeds'][-1:]}, {full['remaining']} more in 0-255, "
          f"capacity {full['capacity']}, {len(held)}/256 held")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Plan, stage and install (or restore) a seed sweep.")
    ap.add_argument("--selftest", action="store_true", help="validate the plan; touch no game file")
    ap.add_argument("--plan-only", action="store_true",
                    help="print the inspectable plan (targets + family inventories) and exit")
    ap.add_argument("--restore", action="store_true", help="restore the journaled run")
    ap.add_argument("--force", action="store_true",
                    help="with --restore: also overwrite files changed AFTER the sweep")
    ap.add_argument("--females", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--with-females", action="store_true",
                    help="also stage the Female OVL of each Male host, in the same run")
    ap.add_argument("--realms", default=",".join(HOST_REALMS),
                    help="host realm folders, comma separated (default %(default)s)")
    # --exclude Minmi,Lystrosaurus  -- re-stage a seed onto a DIFFERENT host. A seed that produced
    # no usable block on its last host tells you nothing new from the same host, and host order is
    # by OVL size, so without this the planner hands it straight back.
    ap.add_argument("--exclude", default="", help="host species to skip, comma separated")
    ap.add_argument("--seeds", default="%d-%d" % (SEED_LO, SEED_HI),
                    help="seed range to work through, e.g. 64-127 (default %(default)s)")
    ap.add_argument("--batch", type=int, default=None,
                    help="stage at most this many seeds (default: as many as hosts allow)")
    args = ap.parse_args()
    if args.selftest:
        selftest()
    elif args.restore:
        sys.exit(restore(force=args.force))
    elif args.females:
        stage_females()
    else:
        ex = tuple(x.strip() for x in args.exclude.split(",") if x.strip())
        if ex:
            print("excluding hosts: %s" % ", ".join(ex))
        sys.exit(main(ex, with_females=args.with_females,
                      host_realms=tuple(r.strip() for r in args.realms.split(",") if r.strip()),
                      plan_only=args.plan_only, seed_range=parse_seed_range(args.seeds),
                      batch=args.batch))
