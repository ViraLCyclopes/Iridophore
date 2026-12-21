"""Review quarantined coefficient conflicts and record a deliberate decision.

Harvesting and importing never settle a contradiction by themselves -- not by which value was seen
more often, and not by which arrived first. A quarantined seed stays DISPUTED in the preview until
someone looks at the evidence and decides. This is where that happens.

    python coeff_review.py                      list quarantined seeds
    python coeff_review.py --audit              also check the tables for contradictions that were
                                                never quarantined (writes nothing)
    python coeff_review.py --show 157           every recorded row for one seed, numbered, with
                                                where each came from
    python coeff_review.py --quarantine-audit   quarantine what --audit found, so the preview shows
                                                those seeds as disputed until they are reviewed
    python coeff_review.py --resolve 157 --accept 1 --reason "re-captured twice from Archaeornithomimus"
    python coeff_review.py --resolve 30 --accept 0,1,2 --reason "30_5 is the chasmosaurus misattribution"

`--accept` takes the entry numbers from --show; the accepted rows must agree with each other, and
every other row recorded for the seed is rejected (masked in the shipped table too). `--accept ""`
rejects all of them. A reason is required. The decision is kept in the report's `resolutions` and
appended to the evidence log.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import coeff_store  # noqa: E402
import coeff_table  # noqa: E402


def entries_text(seed, entries):
    lines = ["seed %s: %d recorded row(s)" % (seed, len(entries))]
    for i, e in enumerate(entries):
        r = e["row"]
        lines.append("  [%d] %-8s %-6s off%s amp%s freq%s pha%s  from %s  %s" % (
            i, e["source"], e["key"], r["gradOffset"], r["gradAmplitude"], r["gradFreq"],
            r["gradPhase"], "/".join(r.get("from") or ["?"]), r.get("capture") or ""))
    return "\n".join(lines)


def audit(table_path=None, bundled_path=None):
    """{seed: entries} for contradictions present in the tables but NOT quarantined. Reads only.

    `reconcile` only examines seeds that receive a new observation, so a contradiction that was
    already in the tables before the quarantine existed is invisible until something re-observes it.
    """
    table_path = table_path or coeff_store.user_table()
    user = coeff_table.read_table(table_path)
    bundled = coeff_table.read_table(bundled_path or coeff_store.BUNDLED)
    rejected = coeff_table.rejected_rows(table_path)
    found = coeff_table.contradictions([
        ("bundled", coeff_table._without_rejected(bundled, rejected)),
        ("existing", coeff_table._without_rejected(user, rejected))])
    quarantined = coeff_table.conflict_seeds(table_path)
    return {seed: entries for seed, entries in found.items() if int(seed) not in quarantined}


def quarantine_audit(table_path=None, bundled_path=None):
    """Put the contradictions `audit` found into the quarantine, changing no coefficient row."""
    table_path = table_path or coeff_store.user_table()
    found = audit(table_path, bundled_path)
    if not found:
        return {}
    with coeff_table.locked(table_path):
        report = coeff_table.read_report(table_path)
        report.setdefault("conflicts", {}).update(found)
        coeff_table.append_evidence(table_path, {"kind": "audit-quarantine",
                                                 "seeds": sorted(found, key=int), "entries": found})
        coeff_table.atomic_json(coeff_table.report_path(table_path), report)
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--show", type=int)
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--quarantine-audit", action="store_true")
    ap.add_argument("--resolve", type=int)
    ap.add_argument("--accept", default=None)
    ap.add_argument("--reason", default="")
    ap.add_argument("--table", default=None, help="coefficient table (default: your user table)")
    args = ap.parse_args(argv)
    table = args.table or coeff_store.user_table()
    report = coeff_table.read_report(table)
    conflicts = report.get("conflicts", {})

    if args.resolve is not None:
        if args.accept is None:
            ap.error("--resolve needs --accept (entry numbers from --show, or \"\" to reject all)")
        accept = [int(x) for x in args.accept.replace(" ", "").split(",") if x != ""]
        record = coeff_table.resolve_conflict(
            table, coeff_table.read_table(coeff_store.BUNDLED), args.resolve, accept, args.reason)
        print("resolved seed %d: accepted %d row(s), rejected %d. Recorded in %s"
              % (record["seed"], len(record["accepted"]), len(record["rejected"]),
                 coeff_table.evidence_path(table)))
        return 0
    if args.show is not None:
        entries = conflicts.get(str(args.show))
        if not entries:
            print("seed %d is not quarantined" % args.show)
            return 1
        print(entries_text(args.show, entries))
        return 0
    if args.quarantine_audit:
        found = quarantine_audit(table)
        print("quarantined %d seed(s): %s" % (len(found), sorted(int(s) for s in found)))
        return 0
    if not conflicts:
        print("no quarantined seeds")
    for seed in sorted(conflicts, key=int):
        print(entries_text(seed, conflicts[seed]))
    for res in report.get("resolutions", []):
        print("resolved: seed %s -- %s (%d accepted, %d rejected)"
              % (res["seed"], res["reason"], len(res["accepted"]), len(res["rejected"])))
    if args.audit:
        found = audit(table)
        if found:
            print("\nNOT QUARANTINED but contradictory (run --quarantine-audit to flag them):")
            for seed in sorted(found, key=int):
                print(entries_text(seed, found[seed]))
        else:
            print("\naudit: no unquarantined contradictions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
