#!/usr/bin/env python3
"""Full-corpus report for the v2 pipeline.

Pulls the per-year conversion report out of the `convert_v2` log, the document
counts out of the keyspace-independent index metadata, and checks the one
invariant that ties the two pipelines together: v1 indexed every CSV row
(85,057,901 for this corpus), v2 keeps one document per docId, so

    kept + duplicates == rows == v1 documents
"""

import argparse
import json
import re
import sys

YEAR_RE = re.compile(
    r"year (?P<year>\d{4}): rows (?P<rows>\d+) kept (?P<kept>\d+) dup (?P<dup>\d+) "
    r"empty_text (?P<empty>\d+) html (?P<html>\d+) no_doc_id (?P<nodoc>\d+) "
    r"no_case_year (?P<nocase>\d+) law_ref (?P<law>\d+) chars (?P<chars>\d+)"
)
DONE_RE = re.compile(
    r"DONE members (?P<members>\d+) rows (?P<rows>\d+) parsed (?P<parsed>\d+) "
    r"csv_errors (?P<csverr>\d+) kept (?P<kept>\d+) dup (?P<dup>\d+) "
    r"no_doc_id (?P<nodoc>\d+) empty_text (?P<empty>\d+) html (?P<html>\d+) "
    r"bad_jdate (?P<badj>\d+) bad_pdate (?P<badp>\d+) no_case_year (?P<nocase>\d+) "
    r"year_mismatch (?P<mismatch>\d+) law_ref (?P<law>\d+) chars (?P<chars>\d+) "
    r"next_id (?P<next>\d+) in (?P<secs>\d+)s"
)


def index_num_docs(path):
    """Document count straight from tantivy's meta.json (read-only)."""
    with open(path + "/meta.json") as fh:
        meta = json.load(fh)
    return sum(s.get("max_doc", 0) for s in meta.get("segments", []))


def pct(part, whole):
    return f"{100.0 * part / whole:5.2f}%" if whole else "   n/a"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default="/tmp/convert_v2_full2.log")
    ap.add_argument("--v1-index", default="search_index")
    ap.add_argument("--v2-index", default="search_index_v2_full")
    args = ap.parse_args()

    text = open(args.log, encoding="utf-8", errors="replace").read()
    years = [m.groupdict() for m in YEAR_RE.finditer(text)]
    done = DONE_RE.search(text)
    if not done:
        print("conversion report not found in", args.log, "(is it still running?)")
        return 1
    total = done.groupdict()

    print(f"{'year':6} {'rows':>10} {'kept':>10} {'dup':>7} {'dup%':>6} "
          f"{'empty%':>7} {'law%':>6} {'noCaseYr':>9} {'chars/G':>8}")
    for y in years:
        rows, kept = int(y["rows"]), int(y["kept"])
        print(
            f"{y['year']:6} {rows:>10,} {kept:>10,} {int(y['dup']):>7,} "
            f"{pct(int(y['dup']), rows)} {pct(int(y['empty']), kept)} "
            f"{pct(int(y['law']), kept)} {int(y['nocase']):>9,} "
            f"{int(y['chars']) / 1e9:>8.2f}"
        )

    t = {k: int(v) for k, v in total.items()}
    print(
        f"\nTOTAL  {t['rows']:>10,} {t['kept']:>10,} {t['dup']:>7,} "
        f"{pct(t['dup'], t['rows'])} {pct(t['empty'], t['kept'])} "
        f"{pct(t['law'], t['kept'])} {t['nocase']:>9,} {t['chars'] / 1e9:>8.2f}"
    )
    print(
        f"members {t['members']}  csv_errors {t['csverr']}  "
        f"bad_judgment_date {t['badj']}  bad_public_date {t['badp']}  "
        f"case-year/date mismatch {t['mismatch']}  no_doc_id {t['nodoc']}  "
        f"html {t['html']}  next_id {t['next']}  {t['secs']}s"
    )

    failures = 0
    print()
    for name, ok, detail in [
        ("every row decoded (rows == parsed)", t["rows"] == t["parsed"],
         f"{t['rows']:,} vs {t['parsed']:,}"),
        ("kept + duplicates == rows", t["kept"] + t["dup"] == t["rows"],
         f"{t['kept'] + t['dup']:,} vs {t['rows']:,}"),
        ("highest id == kept", int(t["next"]) - 1 == t["kept"],
         f"{int(t['next']) - 1:,} vs {t['kept']:,}"),
    ]:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
        failures += 0 if ok else 1

    # v1 indexed every CSV row, so its document count is the corpus row count.
    try:
        v1 = index_num_docs(args.v1_index)
        ok = v1 == t["rows"]
        print(f"{'PASS' if ok else 'FAIL'}  rows == v1 index documents  "
              f"{t['rows']:,} vs {v1:,}")
        failures += 0 if ok else 1
    except OSError as err:
        print(f"SKIP  v1 index count unavailable: {err}")

    try:
        v2 = index_num_docs(args.v2_index)
        ok = v2 == t["kept"]
        print(f"{'PASS' if ok else 'FAIL'}  kept == v2 index documents  "
              f"{t['kept']:,} vs {v2:,}")
        failures += 0 if ok else 1
    except OSError as err:
        print(f"SKIP  v2 index count unavailable: {err}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
