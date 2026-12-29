#!/usr/bin/env python3
"""Batch-6 continuation over 1985-2012 via the LocalCases search API (:5003).

Same subset as collect.py (工亡×协议×(撤销|显失公平|重大误解|无效|差额)) but no
zip is unzipped: candidates come from keyword search over the full corpus, and
全文 comes back from the API per hit (the keyspace holds it verbatim).

Two candidate queries, unioned and de-duplicated by id:
  工亡            — jieba token 工亡, covers 工亡 and 工亡补助金
  因工 死亡       — 因工 AND 死亡, a superset of 因工死亡

Each candidate passes through the original regex filter on 全文, exactly like
collect.py, so output rows match batch 6's format (dict of the raw columns plus
_member). Writes one JSONL per year zip: hits-<year>年裁判文书数据.zip.jsonl.
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:5003"
YEAR_FROM = sys.argv[2] if len(sys.argv) > 2 else "1985"
YEAR_TO = sys.argv[3] if len(sys.argv) > 3 else "2012"
PAGE = 2000  # per request; export limit is 10000

PAT_WANG = re.compile("工亡|因工死亡|工亡补助金")
PAT_REV = re.compile("撤销|显失公平|重大误解|确认.*无效|无效")
PAT_XIEYI = re.compile("协议|和解|私了")
PAT_GAP = re.compile("差额|补足|赔偿标准")

# 工亡/因工死亡 as substrings; jieba fuses neighbouring chars into one token
# (其工亡, 工亡待遇, 死亡的 …) so plain 工亡 / 因工 死亡 miss them — the 2013
# spot-check against batch 6 caught that. Compound + plain forms together are
# what makes the candidate set a superset of collect.py's regex on 全文.
QUERIES = [
    "工亡", "其工亡", "亡",
    "因工 死亡", "非因工 死亡", "因工死亡", "非因工死亡",
    "工亡待遇", "工亡补助金", "工亡赔偿", "工亡事故", "工亡费", "工亡者", "工亡后",
    # fused forms jieba produces around names and suffixes (亡补助金, 因工死亡后 …)
    "亡补助金", "亡后", "亡待遇", "亡事故", "亡赔偿", "亡者", "亡费",
    "因工死亡的", "因工死亡后", "因工死亡补助金", "因工死亡待遇", "因工死亡职工",
]

# raw CSV column order as collect.py saw it (header from the zip CSVs)
COLS = ["案号", "案件名称", "案件类型", "文书类型", "裁判日期", "公开日期",
        "法院", "所属地区", "案件类型编码", "案由", "程序", "审理法官",
        "当事人", "法律依据", "原始链接", "全文"]


def api(params):
    qs = urllib.parse.urlencode(params)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(f"{BASE}/api/search?{qs}", timeout=120) as r:
                return json.load(r)
        except Exception as e:
            print(f"retry {attempt}: {e}", flush=True)
            time.sleep(5 * (attempt + 1))
    raise SystemExit(f"api failed: {params}")


OFFSET_CAP = 40000  # offset is clamped to max_results (50000) server-side


def fetch_range(kw, y0, y1, out):
    """Export every candidate of one query over [y0, y1]; split ranges that
    would overflow the server-side offset cap."""
    params = {
        "search": kw,
        "search_type": "keyword",
        "export": "true",
        "year_from": str(y0),
        "year_to": str(y1),
        "offset": 0,
        "limit": PAGE,
    }
    first = api(params)
    total = first["search_meta"]["total"]
    print(f"query {kw!r} {y0}-{y1}: total {total}", flush=True)
    if total == 0:
        return
    if total > OFFSET_CAP and y0 < y1:
        mid = (y0 + y1) // 2
        fetch_range(kw, y0, mid, out)
        fetch_range(kw, mid + 1, y1, out)
        return
    offset = 0
    while True:
        data = first if offset == 0 else api({**params, "offset": offset})
        for c in data["cases"]:
            out.setdefault(c["id"], c)
        offset += PAGE
        if offset >= total or not data["cases"]:
            break
        time.sleep(0.2)


def candidates():
    """id -> case dict, union over both queries."""
    out = {}
    for kw in QUERIES:
        fetch_range(kw, int(YEAR_FROM), int(YEAR_TO), out)
        print(f"query {kw!r}: fetched {len(out)} unique so far", flush=True)
    return out


def main():
    t0 = time.time()
    cands = candidates()
    print(f"candidates: {len(cands)} in {time.time()-t0:.0f}s", flush=True)

    per_year = {}
    rows = 0
    for cid, c in cands.items():
        full = c.get("full_text") or ""
        rows += 1
        if PAT_WANG.search(full) and PAT_XIEYI.search(full) and \
           (PAT_REV.search(full) or PAT_GAP.search(full)):
            # year from case_id/case_name text or judgment_date, like batch 6 used the zip
            y = None
            for src in (c.get("judgment_date") or "", c.get("case_id") or "",
                        c.get("case_name") or ""):
                m = re.search(r"(19[89]\d|20\d{2})", src)
                if m and 1985 <= int(m.group(1)) <= 2021:
                    y = int(m.group(1))
                    break
            if y is None:
                y = 0  # undated: keep in a separate file
            rec = {
                "案号": c.get("case_id") or "",
                "案件名称": c.get("case_name") or "",
                "案件类型": c.get("case_type") or "",
                "文书类型": c.get("procedure") or "",
                "裁判日期": c.get("judgment_date") or "",
                "公开日期": c.get("public_date") or "",
                "法院": c.get("court") or "",
                "案由": c.get("cause") or "",
                "程序": c.get("procedure") or "",
                "当事人": c.get("parties") or "",
                "法律依据": c.get("legal_basis") or "",
                "全文": full,
                "_member": f"api:{cid}",
                "_doc_id": c.get("doc_id") or "",
                "_id": cid,
            }
            per_year.setdefault(y, []).append(rec)

    outdir = sys.argv[1] if len(sys.argv) > 1 else "/mnt/data/gw_work"
    summary = {}
    for y, recs in sorted(per_year.items()):
        name = f"{y}年裁判文书数据.zip.jsonl" if y else "undated.jsonl"
        path = f"{outdir}/v2-{name}"
        with open(path, "w", encoding="utf-8") as fh:
            for rec in recs:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        summary[path] = {"hits": len(recs)}
        print(json.dumps({"out": path, "hits": len(recs)}), flush=True)

    print(json.dumps({
        "candidates": len(cands), "filtered_rows": rows,
        "total_hits": sum(v["hits"] for v in summary.values()),
        "seconds": round(time.time() - t0),
        "per_file": summary,
    }, ensure_ascii=False), flush=True)


main()