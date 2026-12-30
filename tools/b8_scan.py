#!/usr/bin/env python3
"""Batch-8 line A (mainland stock): 1985-2006 direct CSV scan over the 95G 底账 zips.

Why CSV scan for this segment: the 1985-2006 底账 is tiny (zip < 6MB, a few
hundred docs/year) and the API path (collect_v2) returned 0 工亡×协议 hits for
the whole 1985-2006 span — this scan is the authoritative cross-check that 0 is
real (or finds what the index missed, e.g. docs whose 全文 never made it into
fjall). 2007-2012 stays on the collect_v2 API path (csv field-limit lesson).

Same filter as collect_v2.py: 工亡/因工死亡 × 协议/和解/私了 × (撤销|显失公平|
重大误解|无效|差额|补足|赔偿标准) on 全文. One JSONL per year zip + a progress
line per zip. No network, no retry needed; unzip failures are reported and the
zip is retried up to 3 times (2015/2017 precedent).
"""
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

ZIPDIR = "/mnt/data/github/cases/裁判文书全量数据（已完成）"
OUTDIR = "/mnt/data/gw_work/b8"
YEARS = range(1985, 2007)

PAT_WANG = re.compile("工亡|因工死亡|工亡补助金")
PAT_REV = re.compile("撤销|显失公平|重大误解|确认.*无效|无效")
PAT_XIEYI = re.compile("协议|和解|私了")
PAT_GAP = re.compile("差额|补足|赔偿标准")

# collect_v2 rec shape (dict of raw 15 columns + provenance keys)
COLS = ["原始链接", "案号", "案件名称", "法院", "所属地区", "案件类型",
        "案件类型编码", "来源", "审理程序", "裁判日期", "公开日期", "当事人",
        "案由", "法律依据", "全文"]


def scan_zip(year):
    zpath = os.path.join(ZIPDIR, f"{year}年裁判文书数据.zip")
    tmp = f"/tmp/b8scan_{year}"
    for attempt in range(3):
        shutil.rmtree(tmp, ignore_errors=True)
        r = subprocess.run(["unzip", "-o", "-q", zpath, "-d", tmp])
        if r.returncode == 0:
            break
        print(f"{year}: unzip attempt {attempt} rc={r.returncode}", flush=True)
        time.sleep(2 * (attempt + 1))
    else:
        return {"year": year, "error": "unzip failed x3"}

    rows = wang = kept = dup = 0
    seen = set()
    recs = []
    members = sorted(
        os.path.join(dp, fn)
        for dp, _, fns in os.walk(tmp) for fn in fns if fn.endswith(".csv")
    )
    for m in members:
        with open(m, encoding="utf-8-sig", newline="") as fh:
            rdr = csv.reader(fh)
            header = next(rdr, None)
            if header is None:
                continue
            colmap = {c: i for i, c in enumerate(header)}
            for r in rdr:
                if not r or len(r) < len(header):
                    continue
                rows += 1
                g = lambda c: r[colmap[c]] if c in colmap and colmap[c] < len(r) else ""
                full = g("全文")
                if not (PAT_WANG.search(full) and PAT_XIEYI.search(full)
                        and (PAT_REV.search(full) or PAT_GAP.search(full))):
                    continue
                wang += 1
                key = (g("案号"), g("案件名称"), g("裁判日期"))
                if key in seen:
                    dup += 1
                    continue
                seen.add(key)
                rec = {c: g(c) for c in COLS}
                rec["_member"] = f"csv:{year}zip/{os.path.relpath(m, tmp)}"
                rec["_id"] = hashlib.sha256(
                    json.dumps(rec, ensure_ascii=False, sort_keys=True).encode()
                ).hexdigest()[:16]
                recs.append(rec)
    kept = len(recs)
    drop = rows - wang
    shutil.rmtree(tmp, ignore_errors=True)
    return {"year": year, "rows": rows, "wang_candidates": wang,
            "kept": kept, "dup": dup, "drop": drop,
            "members": len(members), "recs": recs}


def main():
    os.makedirs(f"{OUTDIR}/hits", exist_ok=True)
    ledger = {}
    for y in YEARS:
        t0 = time.time()
        r = scan_zip(y)
        recs = r.pop("recs", [])
        if "error" in r:
            ledger[y] = r
            print(json.dumps({"year": y, **r}), flush=True)
            continue
        path = f"{OUTDIR}/hits/b8-{y}年裁判文书数据.zip.jsonl"
        with open(path, "w", encoding="utf-8") as fh:
            for rec in recs:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        sha = hashlib.sha256(open(path, "rb").read()).hexdigest() if recs else ""
        r["out"] = path
        r["out_sha256"] = sha
        r["seconds"] = round(time.time() - t0, 1)
        ledger[y] = r
        print(json.dumps({"year": y, **r}, ensure_ascii=False), flush=True)
    with open(f"{OUTDIR}/b8_scan_ledger.json", "w", encoding="utf-8") as fh:
        json.dump(ledger, fh, ensure_ascii=False, indent=1)
    tot = {k: sum(v.get(k, 0) for v in ledger.values())
           for k in ("rows", "wang_candidates", "kept", "dup")}
    print(json.dumps({"TOTAL": tot}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
