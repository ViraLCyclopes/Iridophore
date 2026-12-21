"""The palette-coefficient table, layered and self-updating.

WHY THIS EXISTS. `gradient_coefficients.json` is not a model -- it is measured data, one row per
(seed, complexity) recovered from a GPU capture. Only 48 of 256 seeds are harvested so far, and the
seed is hashed (a fit against nine standard PRNG/hash families over ~10k combinations found nothing
above chance), so the missing ones can only be MEASURED, never derived. That makes the table
something that grows forever -- which the software has to handle gracefully.

Two layers:

    bundled   the table shipped beside the code (the project's own harvest)
    user      the modder's own captures, in a writable folder, taking precedence

A user's harvest therefore survives reinstalling or updating the tool, and contributing back is just
sending a small JSON. `harvest_blocks.py` already merges a capture into a table; point it at the
user file (or run `python coeff_store.py --merge <file.json>`) and the running editor picks the new
rows up on its next lookup -- the loader re-reads whenever either file's mtime changes, so no
restart is needed.

Every write goes through `coeff_table.commit` (validation, reconciliation, writer lock), the same
path harvesting uses. Every read validates rows and reports what it skipped, and `lookup` says
whether a gradient is measured, reconstructed, missing, invalid or disputed.

Run:  python coeff_store.py            -> selftest ok
      python coeff_store.py --status   -> coverage summary
      python coeff_store.py --merge X  -> merge rows from X into the user table
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.join(HERE, "vendor")           # vendored research modules, inside the package
for _p in (HERE, PARENT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import coeff_table  # noqa: E402  (the one validator / reconciler / locked writer)
import export_palette as ep  # noqa: E402  (FREQ_LOW / freq_high: the complexity->frequency rule)

ENV_COEFFS = "JWE3_COEFFS"
TOTAL_SEEDS = 256                       # the seed field is capped at 256 (seed census)

#: shipped alongside the code -- the project's own harvest
BUNDLED = os.path.join(HERE, "data", "gradient_coefficients.json")

# Lookup statuses. What the preview may claim depends on which one it got -- see `lookup`.
MEASURED = "measured"            # a validated row at exactly this (seed, complexity)
RECONSTRUCTED = "reconstructed"  # seed-only coefficients measured at another complexity
MISSING = "missing"              # nothing known for this seed: the preview gradient is flat
INVALID = "invalid"              # rows exist for this seed but fail validation, so none is used
CONFLICT = "conflict"            # quarantined: contradictory evidence exists for this seed

_cache = {"rows": None, "stamp": None, "invalid": {}, "errors": [], "conflicts": set()}


def user_table():
    """Writable table for the user's own captures. Never inside the install."""
    p = os.environ.get(ENV_COEFFS)
    if p:
        return p
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        base = os.path.join(base, "JWE3VariantTools")
    else:
        base = os.path.join(os.path.expanduser("~"), ".jwe3_variant_tools")
    return os.path.join(base, "gradient_coefficients.json")


def _read(path):
    """(table, error) -- lenient: a missing file is ({}, None), a damaged one ({}, reason)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return {}, None
    except Exception as e:
        return {}, "%s: %s" % (os.path.basename(path), e)
    if not isinstance(d, dict):
        return {}, "%s: not a JSON object" % os.path.basename(path)
    return d, None


def _stamp():
    """(mtime, size) of both tables and the user's quarantine report, so the cache can expire."""
    out = []
    user = user_table()
    for p in (BUNDLED, user, coeff_table.report_path(user)):
        try:
            st = os.stat(p)
            out.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((p, None, None))
    return tuple(out)


def _load():
    stamp = _stamp()
    if _cache["rows"] is not None and _cache["stamp"] == stamp:
        return
    merged, invalid, errors = {}, {}, []
    for label, path in (("bundled", BUNDLED), ("user", user_table())):
        table, err = _read(path)
        if err:
            errors.append(err)
        valid, bad = coeff_table.split_valid(table)
        merged.update(valid)                       # user wins
        invalid.update({"%s:%s" % (label, k): reason for k, reason in bad.items()})
    try:
        disputed = coeff_table.conflict_seeds(user_table())
        # A resolution REJECTED these exact rows; that includes shipped ones, which the user table
        # cannot delete, so they are masked here rather than rendered as if nothing was decided.
        rejected = coeff_table.rejected_rows(user_table())
        merged = {k: r for k, r in merged.items() if (k, coeff_table.signature(r)) not in rejected}
    except Exception as e:
        disputed = set()
        errors.append("quarantine report: %s" % e)
    _cache.update(rows=merged, stamp=stamp, invalid=invalid, errors=errors, conflicts=disputed)


def rows(force=False):
    """All VALID rows, keyed `"<seed>_<complexity>"`. User rows override bundled ones.

    Rows failing `coeff_table.validate` are left out (see `problems`), so one malformed row cannot
    break every lookup. Re-reads automatically when either table or the quarantine report changes,
    so harvesting while the editor is open takes effect without a restart.
    """
    if force:
        _cache["rows"] = None
    _load()
    return _cache["rows"]


def problems():
    """{'invalid': {"<layer>:<key>": reason}, 'errors': [file-level errors]} from the last load."""
    _load()
    return {"invalid": dict(_cache["invalid"]), "errors": list(_cache["errors"])}


def conflicts():
    """Seeds quarantined in the user table's harvest report."""
    _load()
    return set(_cache["conflicts"])


def _seed_rows(seed):
    return [r for r in rows().values() if r["seed"] == seed]


def _informative(row):
    """True if this row reveals which channels are FAST. At complexity 0 the fast level equals the
    slow one, so every channel reads FREQ_LOW and the channel choice is invisible."""
    return ep.freq_high(row["complexity"]) != ep.FREQ_LOW


def _fast_mask(row):
    return tuple(f != ep.FREQ_LOW for f in row["gradFreq"])


def _best_row(seed, complexity=None):
    """(row, uncertainty) -- the most informative validated row for rebuilding `complexity`.

    Informative rows (complexity >= 1) are preferred; among them the complexity nearest the one
    asked for, higher on a tie. Seed 196 is why: its complexity-0 row reads [51, 51, 51] while its
    complexity-1 row reads [51, 102, 102], and rebuilding complexity 2 from the first row lost two
    fast channels. Selection used to be whichever row came first in the JSON.
    """
    cands = _seed_rows(seed)
    if not cands:
        return None, None
    info = [r for r in cands if _informative(r)]
    target = complexity if complexity is not None else 10 ** 6
    if info:
        best = min(info, key=lambda r: (abs(r["complexity"] - target), -r["complexity"]))
        note = None
        if len({_fast_mask(r) for r in info}) > 1:
            note = ("measured complexities disagree on which frequency channels are fast (%s)"
                    % ", ".join("cx%d %s" % (r["complexity"], r["gradFreq"])
                                for r in sorted(info, key=lambda r: r["complexity"])))
        return best, note
    best = max(cands, key=lambda r: r["complexity"])
    note = None
    if complexity is not None and ep.freq_high(complexity) != ep.FREQ_LOW:
        note = ("only complexity %d is measured, which cannot show which frequency channels "
                "become fast at complexity %d" % (best["complexity"], complexity))
    return best, note


def _by_seed():
    return {seed: _best_row(seed)[0] for seed in sorted({r["seed"] for r in rows().values()})}


def lookup(seed, complexity):
    """What the preview can honestly say about a seed's gradient at a complexity.

    Returns a dict:
        status             MEASURED / RECONSTRUCTED / MISSING / INVALID / CONFLICT
        row                coefficients to render with (gradFreq rebuilt when reconstructed), or None
        source_complexity  complexity the row was measured at, or None
        uncertain          None, or why the answer may be wrong
        conflict           True when the seed is quarantined -- the row is the retained incumbent,
                           which is DISPUTED evidence, never reported as measured

    A measured gradient says only that these coefficients came from a capture; masks, lighting and
    unmeasured shader terms can still make the preview differ from the game.
    """
    seed, complexity = int(seed), int(complexity)
    disputed = seed in conflicts()
    exact = rows().get("%d_%d" % (seed, complexity))
    if exact is not None:
        return dict(status=CONFLICT if disputed else MEASURED, row=exact,
                    source_complexity=complexity, uncertain=None, conflict=disputed)
    best, note = _best_row(seed, complexity)
    if best is None:
        bad = sorted(k for k in problems()["invalid"]
                     if k.split(":", 1)[1].split("_", 1)[0] == str(seed))
        status = CONFLICT if disputed else (INVALID if bad else MISSING)
        return dict(status=status, row=None, source_complexity=None,
                    uncertain=("invalid rows: %s" % ", ".join(bad)) if bad else None,
                    conflict=disputed)
    hi = ep.freq_high(complexity)
    row = dict(best)
    row["gradFreq"] = [f if f == ep.FREQ_LOW else hi for f in row["gradFreq"]]
    return dict(status=CONFLICT if disputed else RECONSTRUCTED, row=row,
                source_complexity=best["complexity"], uncertain=note, conflict=disputed)


def coefficients_for(seed, complexity):
    """(row, exact) for a seed at a complexity, or (None, False) when nothing usable is known.

    Same contract as `export_palette.coefficients_for`, reading the layered table. `exact` is True
    only for an undisputed measurement at this complexity; use `lookup` for the full status.
    `gradFreq` is rebuilt because the harvested row's channel selection comes from the seed while
    the fast level follows the complexity asked for (verified on seed 18: cx1 -> 102, cx2 -> 153 on
    one channel only).
    """
    found = lookup(seed, complexity)
    return found["row"], found["status"] == MEASURED


def coverage():
    """(harvested_seeds, TOTAL_SEEDS, n_rows, n_user_rows) -- what the UI reports."""
    user, _err = _read(user_table())
    return len(_by_seed()), TOTAL_SEEDS, len(rows()), len(coeff_table.split_valid(user)[0])


def missing_seeds():
    """Seeds with no coefficients yet -- i.e. what is still worth capturing."""
    have = set(_by_seed())
    return [s for s in range(TOTAL_SEEDS) if s not in have]


def harvested_seeds(complexity=None, exact_only=False):
    """Sorted seeds that `coefficients_for` can answer -- i.e. that render a real gradient.

    `complexity` alone changes nothing, since a seed harvested at ANY complexity answers at every
    complexity with `gradFreq` rebuilt. Pass `exact_only=True` with a complexity to narrow it to
    seeds MEASURED at that complexity; quarantined seeds are never exact.

    Written for seed substitution: when a shipped FGM names an unharvested seed the preview falls
    back to a flat gradient, and swapping in a seed from this list -- ideally an exact one at the
    same complexity -- is what makes the palette visible.
    """
    if exact_only:
        if complexity is None:
            raise ValueError("exact_only needs a complexity; exactness is per (seed, complexity)")
        disputed = conflicts()
        return sorted({r["seed"] for r in rows().values()
                       if r["complexity"] == int(complexity) and r["seed"] not in disputed})
    return sorted(_by_seed())


class MergeResult(tuple):
    """(added, updated, total, rejected) -- unpacks like the old 4-tuple, with details attached.

    `updated` is always 0: a differing row for an existing key is contradictory evidence, so it is
    quarantined (`conflicts`) rather than overwriting the measurement already held. `rejected`
    counts malformed rows; `rejected_rows` maps each one's key to the reason it was refused.
    """

    def __new__(cls, added, total, rejected_rows, disputed, dest):
        self = tuple.__new__(cls, (added, 0, total, len(rejected_rows)))
        self.added, self.total, self.dest = added, total, dest
        self.rejected = len(rejected_rows)
        self.rejected_rows, self.conflicts = rejected_rows, disputed
        return self


def merge(source, dest=None):
    """Merge rows from `source` (a path to a JSON table, or a dict) into the user table.

    Same rules as harvesting (`coeff_table.commit`): every row is validated -- a malformed triple,
    a missing complexity or a key that disagrees with its row is REJECTED with a reason -- and new
    rows are reconciled against the bundled and existing tables, so an import that contradicts a
    held measurement is quarantined instead of silently replacing it. The write happens under the
    table's writer lock. A source that is not a readable JSON object raises ValueError.
    """
    if isinstance(source, str):
        if not os.path.isfile(source):
            raise ValueError("cannot import %s: file not found" % source)
        incoming, err = _read(source)
        if err:
            raise ValueError("cannot import %s" % err)
        label = os.path.abspath(source)
    elif isinstance(source, dict):
        incoming, label = dict(source), "<in-memory>"
    else:
        raise ValueError("import source must be a path or a table object")
    dest = dest or user_table()
    rejected, observations = {}, {}
    for key, row in incoming.items():
        try:
            coeff_table.validate(row, key)
        except ValueError as e:
            rejected[key] = str(e)
        else:
            observations[key] = [row]
    bundled = coeff_table.read_table(BUNDLED)
    found, disputed, before = coeff_table.commit(
        dest, bundled, observations,
        {"operation": "import", "source": label, "incoming_rows": len(incoming), "rejected": rejected})
    rows(force=True)                       # the running process sees them immediately
    return MergeResult(len(found) - before, len(found), rejected,
                       sorted(int(s) for s in disputed), dest)


def export(dest, mine_only=True):
    """Write a shareable table. `mine_only` exports just the rows you harvested.

    This is the whole contribution format: send the file, the other side runs `--merge` on it.
    Rows are self-describing (seed, complexity, the four coefficient triples, plus which capture and
    variant they came from), so merging never needs any other context. Only valid rows are exported.
    """
    table = coeff_table.split_valid(_read(user_table())[0])[0] if mine_only else rows()
    coeff_table.atomic_json(dest, table)
    return len(table)


def status_text():
    have, total, n_rows, n_user = coverage()
    text = ("palette coverage: %d/%d seeds harvested (%d rows, %d of them yours)\n"
            "  bundled: %s\n  yours:   %s\n  missing: %d seeds -- capture them and merge with "
            "`python coeff_store.py --merge <table.json>`"
            % (have, total, n_rows, n_user, BUNDLED, user_table(), total - have))
    found = problems()
    if found["invalid"] or found["errors"]:
        text += "\n  NOT USED: %d invalid row(s)%s" % (
            len(found["invalid"]), "; " + "; ".join(found["errors"]) if found["errors"] else "")
    disputed = conflicts()
    if disputed:
        text += "\n  DISPUTED: seeds %s are quarantined -- see %s" % (
            sorted(disputed), coeff_table.report_path(user_table()))
    return text


def selftest():
    """Hermetic: the user table is pointed at a scratch file for the whole run."""
    import shutil
    import tempfile

    scratch = tempfile.mkdtemp(prefix="coeff_store_")
    old = os.environ.get(ENV_COEFFS)
    os.environ[ENV_COEFFS] = os.path.join(scratch, "user.json")
    try:
        r = rows(force=True)
        assert r, "no coefficient rows found at all"
        have, total, n_rows, n_user = coverage()
        assert total == TOTAL_SEEDS and 0 < have <= total and n_user == 0, (have, total, n_user)
        assert n_rows >= have

        # a harvested seed resolves; an absent one does not
        known = next(int(v["seed"]) for v in r.values())
        assert coefficients_for(known, 1)[0] is not None
        assert coefficients_for(9999, 1) == (None, False)
        assert lookup(9999, 1)["status"] == MISSING
        assert all(0 <= s < TOTAL_SEEDS for s in missing_seeds())
        assert len(missing_seeds()) == total - have
        hs = harvested_seeds()
        assert len(hs) == have and hs == sorted(hs) and not set(hs) & set(missing_seeds())
        assert all(coefficients_for(s, 1)[0] is not None for s in hs)
        ex = harvested_seeds(1, exact_only=True)
        assert set(ex) <= set(hs)
        assert all(coefficients_for(s, 1)[1] is True for s in ex)
        try:
            harvested_seeds(exact_only=True)
        except ValueError:
            pass
        else:
            raise AssertionError("exact_only without a complexity was accepted")

        # merge: valid rows added, junk rejected WITH A REASON, lookup picks it up immediately
        def row(seed, cx=1, off=200, freq=(51, 102, 51)):
            return {"seed": seed, "complexity": cx, "gradOffset": [off] * 3,
                    "gradAmplitude": [150] * 3, "gradFreq": list(freq), "gradPhase": [100] * 3}
        free = next(s for s in range(TOTAL_SEEDS) if s not in hs)
        res = merge({"%d_1" % free: row(free), "junk_1": {"seed": 1}}, dest=user_table())
        assert (res.added, res.rejected) == (1, 1) and "junk_1" in res.rejected_rows, tuple(res)
        assert lookup(free, 1)["status"] == MEASURED
        again = merge({"%d_1" % free: row(free)}, dest=user_table())
        assert again.added == 0 and not again.conflicts, tuple(again)        # idempotent

        # export -> merge is the contribution round trip
        shared = os.path.join(scratch, "shared.json")
        assert export(shared) == 1
        other = os.path.join(scratch, "other.json")
        got = merge(shared, dest=other)
        assert (got.added, got.rejected) == (1, 0), tuple(got)

        # the layered result still agrees with export_palette for a bundled measured row
        mine = coefficients_for(known, r["%d_%d" % (known, next(
            v["complexity"] for v in r.values() if v["seed"] == known))]["complexity"])[0]
        theirs = [v for v in ep.available().values() if v["seed"] == known]
        assert theirs and mine["gradOffset"] == theirs[0]["gradOffset"], (mine, theirs)
    finally:
        if old is None:
            os.environ.pop(ENV_COEFFS, None)
        else:
            os.environ[ENV_COEFFS] = old
        rows(force=True)
        shutil.rmtree(scratch, ignore_errors=True)
    print("selftest ok")


if __name__ == "__main__":
    if "--status" in sys.argv:
        print(status_text())
    elif "--export" in sys.argv:
        dst = sys.argv[sys.argv.index("--export") + 1]
        n = export(dst, mine_only="--all" not in sys.argv)
        print("exported %d rows -> %s" % (n, dst))
    elif "--merge" in sys.argv:
        src = sys.argv[sys.argv.index("--merge") + 1]
        res = merge(src)
        print("merged %s -> %s\n  %d added, %d rows total" % (src, res.dest, res.added, res.total))
        for key, why in sorted(res.rejected_rows.items()):
            print("  REJECTED %s: %s" % (key, why))
        if res.conflicts:
            print("  QUARANTINED seeds %s: they contradict rows already held; nothing was "
                  "overwritten. Evidence: %s" % (res.conflicts, coeff_table.report_path(res.dest)))
        print(status_text())
    else:
        selftest()
