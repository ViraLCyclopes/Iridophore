"""What gradient a palette seed gives, plus the table of captures that cross-check it.

`lookup` answers EVERY seed from the game's own formula (`vendor/seed_gradient.py`). The captured
table below it is evidence, not the source: a capture that agrees marks the gradient "measured", and
one that disagrees is mentioned but never changes the colours shown.

The table has two layers:

    bundled   the table shipped beside the code (the project's own harvest)
    user      the modder's own captures, in a writable folder, taking precedence

Every write goes through `coeff_table.commit` (validation, reconciliation, writer lock), the same
path harvesting uses. Every read validates rows and reports what it skipped. The loader re-reads
whenever either file's mtime changes, so a merge shows up in the running editor.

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
import seed_gradient  # noqa: E402  (the game's formula)

ENV_COEFFS = "JWE3_COEFFS"
TOTAL_SEEDS = 256                       # the seed field is capped at 256 (seed census)

#: shipped alongside the code -- the project's own harvest
BUNDLED = os.path.join(HERE, "data", "gradient_coefficients.json")

# Lookup statuses. The colours come from the game's formula in every case.
CALCULATED = "calculated"
MEASURED = "measured"            # calculated, and a capture at this (seed, complexity) agrees
OFF = "off"                      # seed 0: the game draws no gradient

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


def _captured_seeds():
    return {r["seed"] for r in rows().values()}


def lookup(seed, complexity):
    """The gradient the game uses for a seed at a complexity.

    Returns a dict:
        status   CALCULATED / MEASURED / OFF
        row      gradOffset, gradAmplitude, gradFreq, gradPhase
        note     None, or that a saved capture disagrees with the formula

    This covers the gradient only; masks, lighting and unmeasured shader terms can still make the
    preview differ from the game.
    """
    seed, complexity = int(seed), int(complexity)
    row = seed_gradient.gradient(seed, complexity)
    if seed == 0:
        return dict(status=OFF, row=row, note=None)
    captured = rows().get("%d_%d" % (seed, complexity))
    if captured is None:
        return dict(status=CALCULATED, row=row, note=None)
    if coeff_table.signature(captured) == coeff_table.signature(row):
        return dict(status=MEASURED, row=row, note=None)
    return dict(status=CALCULATED, row=row,
                note="a saved capture of this seed has other numbers. It was probably misread, or "
                     "a game update changed the formula. The formula is shown.")


def coverage():
    """(harvested_seeds, TOTAL_SEEDS, n_rows, n_user_rows) -- what the UI reports."""
    user, _err = _read(user_table())
    return len(_captured_seeds()), TOTAL_SEEDS, len(rows()), len(coeff_table.split_valid(user)[0])


def missing_seeds():
    """Seeds that no capture has confirmed yet. The formula still answers them."""
    have = _captured_seeds()
    return [s for s in range(TOTAL_SEEDS) if s not in have]


def harvested_seeds(complexity=None, exact_only=False):
    """Sorted seeds that a capture exists for.

    `complexity` alone changes nothing. Pass `exact_only=True` with a complexity to narrow it to
    seeds captured at that complexity; quarantined seeds are never exact.
    """
    if exact_only:
        if complexity is None:
            raise ValueError("exact_only needs a complexity; exactness is per (seed, complexity)")
        disputed = conflicts()
        return sorted({r["seed"] for r in rows().values()
                       if r["complexity"] == int(complexity) and r["seed"] not in disputed})
    return sorted(_captured_seeds())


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
    differ = sorted(k for k, r in rows().items() if coeff_table.signature(r) !=
                    coeff_table.signature(seed_gradient.gradient(r["seed"], r["complexity"])))
    text = ("palette seeds: all %d are calculated with the game's formula, no captures needed\n"
            "captures: %d seeds (%d rows, %d of them yours), %d rows agree with the formula%s\n"
            "  bundled: %s\n  yours:   %s"
            % (total, have, n_rows, n_user, n_rows - len(differ),
               ", these do not: " + ", ".join(differ) if differ else "", BUNDLED, user_table()))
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

        # every seed resolves, captured or not
        assert all(lookup(s, 1)["status"] in (CALCULATED, MEASURED) for s in range(1, total))
        assert lookup(0, 1)["status"] == OFF
        assert all(0 <= s < TOTAL_SEEDS for s in missing_seeds())
        assert len(missing_seeds()) == total - have
        hs = harvested_seeds()
        assert len(hs) == have and hs == sorted(hs) and not set(hs) & set(missing_seeds())
        ex = harvested_seeds(1, exact_only=True)
        assert set(ex) <= set(hs)
        assert all(lookup(s, 1)["status"] == MEASURED for s in ex)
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
        free = next(s for s in range(1, TOTAL_SEEDS) if s not in hs)
        res = merge({"%d_1" % free: row(free), "junk_1": {"seed": 1}}, dest=user_table())
        assert (res.added, res.rejected) == (1, 1) and "junk_1" in res.rejected_rows, tuple(res)
        assert lookup(free, 1)["note"], "a made-up capture must be reported as disagreeing"
        again = merge({"%d_1" % free: row(free)}, dest=user_table())
        assert again.added == 0 and not again.conflicts, tuple(again)        # idempotent

        # export -> merge is the contribution round trip
        shared = os.path.join(scratch, "shared.json")
        assert export(shared) == 1
        other = os.path.join(scratch, "other.json")
        got = merge(shared, dest=other)
        assert (got.added, got.rejected) == (1, 0), tuple(got)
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
