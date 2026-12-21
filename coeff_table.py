"""The ONE place coefficient rows are validated, reconciled and written.

WHY ONE MODULE. Harvesting and importing both add rows to the user's coefficient table. They used
to do it separately: the harvester validated every row and quarantined contradictions, while
`coeff_store.merge` accepted anything carrying the right key names -- a malformed triple or a
missing complexity went straight in, broke preview lookups, and then made the stricter harvester
refuse the whole table. Both paths now call `commit`.

WHY A LOCK. Each writer reads the table, merges, and replaces it. Atomic replacement stops a
half-written file but not a lost update: two writers that read the same table each write back only
their own additions, and whichever replaces last silently drops the other's rows. `commit` does the
whole read -> reconcile -> write inside `locked`, an OS byte-range lock on `<table>.lock` that the
operating system releases if the holding process dies, so a crash cannot wedge the table.

Nothing here infers or changes the GPU block layout; see Harvesting/ALGORITHM.md.

Run:  python coeff_table.py   -> selftest ok
"""
import contextlib
import json
import os
import tempfile
import time

FIELDS = ("gradOffset", "gradAmplitude", "gradFreq", "gradPhase")
#: seed-only coefficients: must agree across every complexity of one seed
SEED_FIELDS = ("gradOffset", "gradAmplitude", "gradPhase")
MAX_SEED = 255


class TableBusy(RuntimeError):
    """Another process held the coefficient table's lock for longer than the timeout."""


def signature(row, fields=FIELDS):
    return tuple(tuple(row[name]) for name in fields)


def validate(row, key=None):
    """Raise ValueError unless `row` is a structurally valid coefficient row.

    seed 0..255 and complexity >= 0 as real ints (not bools, not floats), a key that agrees with
    them, and four triples of signed 10-bit ints. Extra provenance fields are allowed.
    """
    if not isinstance(row, dict):
        raise ValueError("coefficient row must be an object")
    for name in ("seed", "complexity"):
        if type(row.get(name)) is not int or row[name] < 0:
            raise ValueError("invalid " + name)
    if row["seed"] > MAX_SEED:
        raise ValueError("seed outside 0..%d" % MAX_SEED)
    if key is not None and key != "%d_%d" % (row["seed"], row["complexity"]):
        raise ValueError("key does not match seed/complexity")
    for name in FIELDS:
        v = row.get(name)
        if (not isinstance(v, (list, tuple)) or len(v) != 3 or
                any(type(x) is not int or not -512 <= x <= 511 for x in v)):
            raise ValueError("invalid signed 10-bit triple: " + name)


def read_table(path):
    """The table at `path`, every row validated. {} if the file does not exist; raises otherwise."""
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        table = json.load(fh)
    if not isinstance(table, dict):
        raise ValueError("coefficient table must be an object: %s" % path)
    for key, row in table.items():
        validate(row, key)
    return table


def split_valid(table):
    """(valid, invalid) for a possibly damaged table: {key: row} and {key: reason}."""
    valid, invalid = {}, {}
    for key, row in (table or {}).items():
        try:
            validate(row, key)
        except ValueError as e:
            invalid[key] = str(e)
        else:
            valid[key] = row
    return valid, invalid


def atomic_json(path, value):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".harvest-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, indent=1, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def report_path(table_path):
    """Where the quarantine / scan evidence for a table lives."""
    return str(table_path) + ".harvest-report.json"


def read_report(table_path):
    p = report_path(table_path)
    if not os.path.isfile(p):
        return {}
    with open(p, encoding="utf-8") as fh:
        report = json.load(fh)
    if not isinstance(report, dict):
        raise ValueError("harvest report must be an object: %s" % p)
    return report


def conflict_seeds(table_path):
    """Seeds quarantined for contradictory evidence against this table. Empty if no report."""
    return {int(s) for s in read_report(table_path).get("conflicts", {})}


# -- evidence and decisions ---------------------------------------------------------------------
# Two files, two jobs. `<table>.harvest-report.json` is ACTIVE STATE: the seeds quarantined right
# now and every resolution ever made. `<table>.evidence.jsonl` is APPEND-ONLY HISTORY: one line per
# harvest, import or resolution, never rewritten. The report used to hold the last run's captures
# and observations too, so every run overwrote the evidence behind the previous run's conflicts.

def evidence_path(table_path):
    return str(table_path) + ".evidence.jsonl"


def append_evidence(table_path, record):
    """Append one JSON record (with a timestamp) to the table's evidence log, flushed to disk."""
    record = dict(record, time=time.strftime("%Y-%m-%dT%H:%M:%S"))
    line = json.dumps(record, allow_nan=False, sort_keys=True)
    path = evidence_path(table_path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_evidence(table_path):
    path = evidence_path(table_path)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def rejected_rows(table_path):
    """{(key, signature)} rows a resolution rejected -- masked in every layer, bundled included."""
    out = set()
    for res in read_report(table_path).get("resolutions", []):
        for key, sig in res.get("rejected", []):
            out.add((key, tuple(tuple(x) for x in sig)))
    return out


def _without_rejected(table, rejected):
    return {k: r for k, r in table.items() if (k, signature(r)) not in rejected}


def resolve_conflict(table_path, bundled, seed, accept, reason, timeout=60.0):
    """Settle ONE quarantined seed by an explicit decision. Never automatic.

    `accept` lists indexes into the seed's quarantined entries (as `read_report` shows them). The
    accepted rows must agree with each other -- the same validation that quarantined the seed --
    and every other distinct row recorded for the seed is REJECTED: removed from the user table and
    masked by exact signature in the bundled layer too, so the preview stops showing it. An empty
    `accept` rejects every row of the seed. A `reason` is required; the decision is appended to
    the evidence log and kept in the report's `resolutions`, with the evidence it was made on.

    A later capture that observes a rejected row again is NOT ignored: it conflicts with the
    accepted rows and re-quarantines the seed for another review.

    Returns the resolution record.
    """
    if not str(reason or "").strip():
        raise ValueError("a resolution needs a reason")
    with locked(table_path, timeout=timeout):
        report = read_report(table_path)
        entries = report.get("conflicts", {}).get(str(int(seed)))
        if not entries:
            raise ValueError("seed %s is not quarantined" % seed)
        accept = sorted(set(int(i) for i in accept))
        if any(not 0 <= i < len(entries) for i in accept):
            raise ValueError("entry index out of range 0..%d" % (len(entries) - 1))
        chosen = [entries[i] for i in accept]
        by_key = {}
        for e in chosen:
            validate(e["row"], e["key"])
            by_key.setdefault(e["key"], set()).add(signature(e["row"]))
        if any(len(sigs) > 1 for sigs in by_key.values()) or \
                len({signature(e["row"], SEED_FIELDS) for e in chosen}) > 1:
            raise ValueError("the accepted rows contradict each other; accept a consistent set")
        accepted = {(e["key"], signature(e["row"])) for e in chosen}
        rejected = {(e["key"], signature(e["row"])) for e in entries} - accepted

        table = read_table(table_path)
        for key in [k for k, r in table.items() if r["seed"] == int(seed)]:
            if (key, signature(table[key])) not in accepted:
                del table[key]
        for e in chosen:
            table[e["key"]] = e["row"]

        record = {"kind": "resolution", "seed": int(seed), "reason": str(reason).strip(),
                  "accepted": sorted([k, [list(x) for x in sig]] for k, sig in accepted),
                  "rejected": sorted([k, [list(x) for x in sig]] for k, sig in rejected),
                  "evidence": entries}
        report.setdefault("resolutions", []).append(record)
        del report["conflicts"][str(int(seed))]
        append_evidence(table_path, record)
        atomic_json(report_path(table_path), report)
        atomic_json(table_path, table)
        return record


def is_contradictory(entries):
    """THE conflict rule, for [(source, key, row)] rows of ONE seed.

    Seed-only coefficients must agree across every complexity, and rows for the same key must be
    identical. Frequencies at different complexities are not compared: no inferred formula counts
    as measurement proof.
    """
    pairs = {}
    for _, key, row in entries:
        pairs.setdefault(key, set()).add(signature(row))
    return (len({signature(r, SEED_FIELDS) for _, _, r in entries}) > 1 or
            any(len(sigs) > 1 for sigs in pairs.values()))


def contradictions(tables):
    """{str(seed): entries} for every seed contradictory across [(source, table)]. Reads only.

    Unlike `reconcile`, which only examines seeds receiving a new observation, this checks every
    seed -- including contradictions that were in the tables before any quarantine existed.
    """
    groups = {}
    for source, table in tables:
        for key, row in table.items():
            validate(row, key)
            groups.setdefault(row["seed"], []).append((source, key, row))
    return {str(seed): [dict(source=s, key=k, row=r) for s, k, r in entries]
            for seed, entries in groups.items() if is_contradictory(entries)}


def reconcile(existing, bundled, observations):
    """Reject every new observation of a contradictory seed; never choose by order.

    Incumbents are retained, with disagreements reported for manual investigation.
    Seed-only coefficients must agree across complexities. Frequency is compared only
    at equal complexity; no inferred frequency formula is used as measurement proof.
    """
    groups = {}
    for source, table in (("bundled", bundled), ("existing", existing),
                          ("observed", observations)):
        for key, value in table.items():
            for row in (value if source == "observed" else [value]):
                validate(row, key)
                groups.setdefault(row["seed"], []).append((source, key, row))
    result, rejected = dict(existing), {}
    for seed, entries in groups.items():
        if not any(source == "observed" for source, _, _ in entries):
            continue
        if is_contradictory(entries):
            rejected[str(seed)] = [dict(source=s, key=k, row=r) for s, k, r in entries]
            continue
        for source, key, row in entries:
            if source == "observed" and key not in result:
                result[key] = row
    return result, rejected


# -- locking -----------------------------------------------------------------------------------
def _try_lock(fh):
    if os.name == "nt":
        import msvcrt
        os.lseek(fh.fileno(), 0, os.SEEK_SET)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fh):
    if os.name == "nt":
        import msvcrt
        os.lseek(fh.fileno(), 0, os.SEEK_SET)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def locked(table_path, timeout=60.0, poll=0.05):
    """Hold the exclusive writer lock for `table_path`. Raises TableBusy after `timeout` seconds.

    Separate handles conflict even inside one process, so threads are serialised too. Not
    re-entrant: do not nest two `locked` blocks on the same table.
    """
    lock_path = str(table_path) + ".lock"
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    fh = open(lock_path, "a+b")
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _try_lock(fh)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TableBusy("coefficient table is being written by another process: %s"
                                    % table_path) from None
                time.sleep(poll)
        try:
            yield
        finally:
            _unlock(fh)
    finally:
        fh.close()


def commit(table_path, bundled, observations, report_fields=None, timeout=60.0,
           with_existing=False):
    """Reconcile `observations` into the table at `table_path` under the writer lock.

    `observations` is {key: [row, ...]}; every row is validated. Quarantined contradictions from
    the previous report are re-added, so a later run that happens to see only one of two
    contradictory values cannot settle the dispute by omission. `report_fields` and the full
    observations go to the append-only evidence log; the report keeps only active state (current
    `conflicts`, past `resolutions`).

    Returns (table_after, conflicts, rows_before), plus the table as it was read under the lock
    when `with_existing` -- what per-capture reports need to tell "new" from "already held".
    """
    observations = {k: list(v) for k, v in observations.items()}
    for key, rows in observations.items():
        for row in rows:
            validate(row, key)
    with locked(table_path, timeout=timeout):
        existing = read_table(table_path)
        previous = read_report(table_path)
        rejected = rejected_rows(table_path)
        for entries in previous.get("conflicts", {}).values():
            for entry in entries:
                if entry.get("source") == "observed":
                    values = observations.setdefault(entry["key"], [])
                    if entry["row"] not in values:
                        values.append(entry["row"])
        # Rows a resolution rejected no longer take part from the TABLES; a fresh OBSERVATION of
        # one still does, and re-quarantines the seed rather than being silently discarded.
        found, conflicts = reconcile(_without_rejected(existing, rejected),
                                     _without_rejected(bundled, rejected), observations)
        for key, row in existing.items():
            if (key, signature(row)) in rejected and key not in found:
                found[key] = row             # never delete user rows here; resolution does that
        report = {k: v for k, v in previous.items() if k not in ("captures", "observations", "imports")}
        report["conflicts"] = conflicts
        append_evidence(table_path, dict(report_fields or {}, kind="commit",
                                         observations=observations,
                                         conflicts=sorted(conflicts, key=int),
                                         rows_before=len(existing), rows_after=len(found)))
        atomic_json(report_path(table_path), report)
        atomic_json(table_path, found)
        if with_existing:
            return found, conflicts, len(existing), existing
        return found, conflicts, len(existing)


def selftest():
    import threading
    d = tempfile.mkdtemp()
    table = os.path.join(d, "t.json")

    def row(seed, cx=1, off=200):
        return dict(seed=seed, complexity=cx, gradOffset=[off] * 3, gradAmplitude=[150] * 3,
                    gradFreq=[51, 102, 51], gradPhase=[100] * 3)

    for bad in (dict(row(1), complexity=None), dict(row(1), seed=True),
                dict(row(1), gradFreq=[51, 102]), dict(row(1), gradPhase=[1.5, 2, 3])):
        try:
            validate(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("accepted %r" % bad)

    # two concurrent writers must both land
    real_read = read_table

    def slow_read(path):
        t = real_read(path)
        time.sleep(0.2)
        return t

    globals()["read_table"] = slow_read
    try:
        ts = [threading.Thread(target=commit, args=(table, {}, {"%d_1" % s: [row(s)]}))
              for s in (3, 4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        globals()["read_table"] = real_read
    assert set(read_table(table)) == {"3_1", "4_1"}, read_table(table)
    print("selftest ok")


if __name__ == "__main__":
    selftest()
