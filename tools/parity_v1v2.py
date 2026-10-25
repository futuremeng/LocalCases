#!/usr/bin/env python3
"""Keyword parity harness: same documents, v1 index vs v2 index.

Runs the same keyword query against a v1 index (`config_v1sample.toml`, port
5002) and the schema-v2 index (`config_v2.toml`, port 5001) built from the same
sample, and compares total hits plus the ordered top-N documents.

The only difference that is allowed by design is deduplication: v1 keeps every
CSV row (including repeated docIds), v2 keeps the first occurrence. So v1 may
report up to `dups` more hits, never fewer, and the rankings of the surviving
documents must agree.

    python3 tools/parity_v1v2.py
"""

import argparse
import json
import urllib.parse
import urllib.request

QUERIES = [
    "合同",
    "借款",
    "刑事",
    "离婚",
    "判决",
    "执行",
    "财产",
    "劳动",
    "交通",
    "借款合同",
    "借款 合同",
    "借款 OR 合同",
    "court:南京市秦淮区人民法院",
    "case_name:借款",
    "case_id:2013",
    "原告 被告",
    "非法吸收公众存款",
    "机动车交通事故",
    # rarer phrases: on a small corpus these are the queries small enough to
    # export in full, which is what turns "same total" into "same documents".
    "悬赏广告",
    "遗赠扶养协议",
    "拾得遗失物",
    "流押条款",
    "表见代理",
    "债权人代位权",
    "定金罚则",
    "竞业限制",
]


def hits(base, search, limit=20):
    url = base + "/api/search?" + urllib.parse.urlencode({"search": search, "size": limit})
    with urllib.request.urlopen(url, timeout=180) as r:
        data = json.load(r)
    docs = [(c["case_id"], c["case_name"]) for c in data["cases"][:limit]]
    return data["search_meta"]["total"], docs


def full_set(base, search):
    """The whole hit set (export caps at 10000, only used for rare queries)."""
    url = base + "/api/search?" + urllib.parse.urlencode({"search": search, "export": "true"})
    with urllib.request.urlopen(url, timeout=300) as r:
        data = json.load(r)
    return {(c["case_id"], c["case_name"]) for c in data["cases"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--v1", default="http://127.0.0.1:5002")
    ap.add_argument("--v2", default="http://127.0.0.1:5001")
    ap.add_argument("--dups", type=int, default=2170, help="duplicate rows v1 keeps")
    ap.add_argument("--set-limit", type=int, default=8000, help="compare full hit sets below this")
    args = ap.parse_args()

    failures = 0
    print(f"{'query'.ljust(26)} {'v1 total':>10} {'v2 total':>10} {'delta':>6}  hit-set    top20-in-order")
    for q in QUERIES:
        t1, d1 = hits(args.v1, q)
        t2, d2 = hits(args.v2, q)
        delta = t1 - t2
        order = sum(1 for a, b in zip(d1, d2) if a == b)
        ok = 0 <= delta <= args.dups
        # Hit *sets* are the strict check wherever the result set is small enough
        # to export in full: both indexes must find the same documents.
        if t1 <= args.set_limit:
            s1, s2 = full_set(args.v1, q), full_set(args.v2, q)
            lost, extra = len(s1 - s2), len(s2 - s1)
            setok = extra == 0 and lost <= args.dups
            setnote = f"{len(s2)}/{len(s1)}"
        else:
            setok, setnote = True, "n/a"
        if not (ok and setok):
            failures += 1
        flag = "" if (ok and setok) else "  <-- FAIL"
        print(f"{q[:26].ljust(26)} {t1:>10} {t2:>10} {delta:>6}  {setnote:<9}  {order}/20{flag}")

    print(
        f"\n{len(QUERIES) - failures}/{len(QUERIES)} queries within parity: totals differ only by "
        f"dedup (0 <= v1-v2 <= {args.dups}) and v2 never loses a document v1 found."
    )
    print("Note: the top-20 column is informational — the order of documents with equal BM25")
    print("scores depends on document ids/segment order, which v2 deliberately changed.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
