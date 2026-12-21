"""Per-capture harvest records: which .rdc files are scanned, with what, and what they yielded.

WHY. "Is there anything new to harvest?" used to be ONE timestamp: every capture older than the
last harvest was treated as done. That is wrong three ways, and all three lose captures silently:

  * a capture written WHILE a long scan runs is older than the stamp that scan sets at the end,
    so it is marked harvested without ever being read;
  * a scan that failed or was cancelled halfway still looked like progress to anything that moved
    the stamp, and a capture replaced in place keeps looking done;
  * on first use the baseline was "the newest capture on disk", so a folder of never-scanned
    captures read as already harvested.

Now each capture has a record keyed by its absolute path, identified by (size, mtime_ns):

    pending     no record, a failed or interrupted scan, or the file changed since it was scanned
    completed   scanned, and its results were COMMITTED to the coefficient table
    outdated    completed, but by another scanner version or fingerprint table -- offered as a
                deliberate rescan, never silently re-queued (and never silently trusted as current)

`completed` is written only after `coeff_table.commit` succeeds, so a crash between scanning and
committing leaves the capture pending. Writes go through the same OS lock + atomic replace as the
coefficient table.
"""
import hashlib
import json
import os
import time

import _hpaths  # noqa: F401  (package root on sys.path)
import coeff_table

VERSION = 1
#: Bump whenever `harvest_blocks` changes how blocks are found, identified, filtered or recorded.
#: Every capture completed under another value then reads OUTDATED: its evidence is kept, and a
#: rescan is offered deliberately instead of old results passing as current.
SCANNER_VERSION = "2026-09-13.1"
PENDING, SCANNING, COMPLETED, FAILED, OUTDATED = "pending", "scanning", "completed", "failed", "outdated"


def default_path():
    return os.path.join(_hpaths.work_dir(), "capture_ledger.json")


def key(path):
    return os.path.normcase(os.path.abspath(path))


def identity(path):
    st = os.stat(path)
    return [st.st_size, st.st_mtime_ns]


def file_digest(paths):
    """sha256 over the named files' bytes (missing files contribute their name only)."""
    h = hashlib.sha256()
    for p in paths:
        h.update(os.path.basename(p).encode())
        if p and os.path.isfile(p):
            with open(p, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
    return h.hexdigest()


def scanner_for(capture, work_dir=None):
    """What a scan of `capture` depends on: scanner version, fingerprint table, sweep association.

    The sweep association is per capture (`harvest_integrity.capture_mapping`), so associating a
    sweep table with an already-scanned capture makes it OUTDATED -- the earlier scan could not
    have identified the swept blocks.
    """
    import harvest_integrity
    try:
        seeds = _hpaths.all_seeds()
    except FileNotFoundError:
        seeds = None
    try:
        rows = harvest_integrity.capture_mapping(capture, work_dir or _hpaths.work_dir())
    except (OSError, ValueError):
        rows = []
    sweep = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest() if rows else None
    return {"version": SCANNER_VERSION, "fingerprints": file_digest([seeds]) if seeds else None,
            "sweep": sweep}


def read(path=None):
    path = path or default_path()
    if not os.path.isfile(path):
        return {"version": VERSION, "captures": {}}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError("unrecognised capture ledger: %s" % path)
    return data


def _update(path, fn):
    path = path or default_path()
    with coeff_table.locked(path):
        data = read(path)
        fn(data["captures"])
        coeff_table.atomic_json(path, data)
        return data


def mark_scanning(captures, scanner, path=None):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")

    def fn(records):
        for cap in captures:
            rec = records.setdefault(key(cap), {})
            rec.update(status=SCANNING, identity=identity(cap), scanner=scanner, started=stamp,
                       error=None)
    return _update(path, fn)


def mark_completed(results, scanner, path=None):
    """`results` {capture_path: {...per-capture result...}}. Call only after the commit succeeded."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")

    def fn(records):
        for cap, result in results.items():
            rec = records.setdefault(key(cap), {})
            rec.update(status=COMPLETED, identity=result.get("identity") or identity(cap),
                       scanner=scanner, finished=stamp, result=result, error=None)
    return _update(path, fn)


def mark_failed(captures, error, path=None):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")

    def fn(records):
        for cap in captures:
            rec = records.setdefault(key(cap), {})
            if rec.get("status") != COMPLETED or rec.get("identity") != _safe_identity(cap):
                rec.update(status=FAILED, finished=stamp, error=str(error))
    return _update(path, fn)


def _safe_identity(cap):
    try:
        return identity(cap)
    except OSError:
        return None


def status(capture, scanner, data=None):
    """PENDING / COMPLETED / OUTDATED for one capture file."""
    rec = (data or read())["captures"].get(key(capture))
    if not rec or rec.get("status") != COMPLETED:
        return PENDING                    # includes failed and interrupted (still "scanning")
    if rec.get("identity") != _safe_identity(capture):
        return PENDING                    # replaced or rewritten since it was scanned
    if rec.get("scanner") != scanner:
        return OUTDATED
    return COMPLETED


def classify(captures, scanner_fn=scanner_for, path=None):
    """{PENDING: [...], COMPLETED: [...], OUTDATED: [...]} for a list of capture paths.

    `scanner_fn(capture)` gives the scanner identity to compare against (see `scanner_for`).
    """
    data = read(path)
    out = {PENDING: [], COMPLETED: [], OUTDATED: []}
    for cap in captures:
        rec = data["captures"].get(key(cap))
        if not rec or rec.get("status") != COMPLETED or rec.get("identity") != _safe_identity(cap):
            out[PENDING].append(cap)       # cheap: no scanner identity needed
        else:
            out[status(cap, scanner_fn(cap), data)].append(cap)
    return out


def record(capture, path=None):
    return read(path)["captures"].get(key(capture))


def import_legacy_stamp(captures, stamp, path=None):
    """One-time migration from the old "last harvest" timestamp.

    Captures older than the stamp were probably scanned by an earlier tool version, but nothing
    recorded what it found. They are recorded as completed by a "legacy-timestamp" scanner, which
    reads OUTDATED (a deliberate rescan) -- not COMPLETED, since the stamp is not evidence, and not
    PENDING, which would re-queue a whole folder of captures that were very likely harvested.
    """
    legacy = {"version": "legacy-timestamp", "fingerprints": None, "sweep": None}

    def fn(records):
        for cap in captures:
            k = key(cap)
            if k in records:
                continue
            try:
                if os.path.getmtime(cap) < stamp:
                    records[k] = {"status": COMPLETED, "identity": identity(cap),
                                  "scanner": legacy, "result": None, "migrated": True}
            except OSError:
                pass
    return _update(path, fn)
