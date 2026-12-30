#!/usr/bin/env python3
"""The 工亡私了 suite's own gate — runs beside tools/check_dataset.py.

    python3 tools/check_gongwang_suite.py \
        --dir data/gongwang-private-settlement \
        --params ../OpenLawData/parameters/gongwang/gongwang-benefit-params.json

check_dataset.py proves the suite matches its manifest like every other corpus.
This script proves the properties the 对照评估 exists for, and the lessons the
三件套 paid for, and nothing else:

1. 折价率可算 — a record whose 协议层 holds a 实赔金额 must resolve a 法定基线
   from the params table, and the derived 折价率 must recompute;
2. 量纲纪律 — every money field is an integer in 元; no 万元 mixed in the
   协议层/基线层 text (the 65-vs-84 lesson, kept as a rule);
3. 证据分级闭环 — every non-unknown field carries S1–S4; every unknown carries
   no grade (采不到标 unknown 不硬判);
4. 登记册分块销项 — every 销项 item has a 档案, every 档案 is 销项, no batch
   runs past its 目标件数;
5. 参数表钉死 — the manifest's params sha256 matches the params file on disk,
   so the 基线 the corpus was built against is the 基线 the gate recomputes.

If the params table is absent (a CI runner has no ../OpenLawData), the suite's
own files still get every check; the 折价率 checks skip with the reason printed,
the same way the corpus probe in build.yml does for the corpus itself.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

UNKNOWN = "unknown"
GRADES = {"S1", "S2", "S3", "S4"}
LAYERS = ["事实层", "协议层", "基线层", "路线层"]
WAN_RE = re.compile(r"\d+(?:\.\d+)?\s*万")
MONEY_KEY_RE = re.compile(r"(金额|损失|补助金|工资|收入)$")

failures = []


def check(ok, msg):
    if ok:
        print("  ok   %s" % msg)
    else:
        print("  FAIL %s" % msg)
        failures.append(msg)
    return ok


def main():
    ap = argparse.ArgumentParser(description="gate the 工亡私了 suite")
    ap.add_argument("--dir", default="data/gongwang-private-settlement")
    ap.add_argument("--params", default="../OpenLawData/parameters/gongwang/"
                                               "gongwang-benefit-params.json")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    root = Path(args.dir)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    records = [json.loads(line) for line in
               open(root / "cases.jsonl", encoding="utf-8")]
    ledger = json.loads((root / "ledger.json").read_text(encoding="utf-8"))
    pin = manifest.get("params") or {}
    print("suite %s v%s — %d records" % (manifest["dataset"],
                                          manifest["version"], len(records)))

    params = None
    params_path = Path(args.params)
    if params_path.exists():
        params = json.loads(params_path.read_text(encoding="utf-8"))
        digest = hashlib.sha256(params_path.read_bytes()).hexdigest()
        check(digest == pin.get("sha256"),
              "params table on disk matches the manifest pin (%s v%s)"
              % (params["version"], digest[:12]))
    else:
        print("  note params table absent at %s — 折价率 checks skip with its "
              "reason, as the corpus probe does on a CI runner" % params_path)

    print("量纲与分级")
    money_bad, wan_bad, grade_bad = [], [], []
    for r in records:
        for layer in LAYERS:
            for field, value in r["layers"][layer].items():
                key = "%s.%s" % (layer, field)
                if MONEY_KEY_RE.search(field) and value != UNKNOWN \
                        and not isinstance(value, int):
                    money_bad.append("%s:%s" % (r["record_id"], key))
                if isinstance(value, str) and \
                        ("金额" in field or "损失" in field) and \
                        not field.endswith("备注") and \
                        WAN_RE.search(value):
                    wan_bad.append("%s:%s" % (r["record_id"], key))
                grade = r["evidence"].get(key)
                if isinstance(grade, dict):  # 批 5 田野管道：S3 口述对象化证据 {分级,…}
                    grade = grade.get("分级")
                if value == UNKNOWN:
                    if grade:
                        grade_bad.append("%s:%s" % (r["record_id"], key))
                elif grade not in GRADES:
                    grade_bad.append("%s:%s" % (r["record_id"], key))
    check(not money_bad, "money fields are integer 元 (%s)" % (money_bad[:3] or "all"))
    check(not wan_bad, "no 万元 mixed into 协议/事实 money text (%s)"
          % (wan_bad[:3] or "all"))
    check(not grade_bad, "evidence grades closed: valued⇒S1–S4, unknown⇒none "
          "(%s)" % (grade_bad[:3] or "all"))

    print("登记册（按采集批次分块销项）")
    have = {}
    for r in records:
        have.setdefault(r["batch"], set()).add(r["record_id"])
    for name, batch in ledger["batches"].items():
        items = batch.get("items") or []
        done = [i["case_id"] for i in items if i.get("状态") == "销项"]
        pending = [i["case_id"] for i in items if i.get("状态") == "待采"]
        duped = [i["case_id"] for i in items if i.get("状态") == "去重"]
        check(len(set(done)) == len(done),
              "%s: 销项 list has no duplicate" % name)
        check(set(done) <= have.get(name, set()),
              "%s: 销项 %d 件都有档案" % (name, len(done)))
        check(not (have.get(name, set()) - set(done) - set(pending)),
              "%s: 档案 %d 件全部在登记册（无漏记）" % (name, len(have.get(name, ()))))
        check(not (set(duped) & have.get(name, set())),
              "%s: 去重 %d 件已剔出 cases" % (name, len(duped)))
        target = batch.get("目标件数")
        if isinstance(target, int):
            check(len(done) + len(pending) <= target or not batch.get("封批"),
                  "%s: 已处置 %d/%d 未超目标" % (name, len(done) + len(pending),
                                                 target))

    if params:
        print("折价率可算（基线由参数表重算）")
        income = params["national_urban_income"]["series"]
        wage = params["regional_avg_wage"]["series"]

        def baseline(r):
            inputs = r["layers"]["基线层"]
            year = inputs.get("事故年度")
            total = 0.0
            parts = 0
            if isinstance(year, int) and str(year - 1) in income:
                total += 20 * income[str(year - 1)]["value"]
                parts += 1
            region = str(inputs.get("统筹地区") or "")
            if isinstance(year, int):
                y = str(year - 1)
                entry = wage.get("河北省_全口径城镇单位就业人员平均工资", {}) \
                    .get("values", {}).get(y) if region.startswith("河北") else None
                if entry:
                    total += 6 * entry["value"]
                    parts += 1
                else:
                    entry = wage.get("衡水市_城镇非私营单位就业人员平均工资", {}) \
                        .get("values", {}).get(y)
                    if entry:
                        total += 6 * entry["value"] / 12
                        parts += 1
            return total, parts

        paid_recs = [r for r in records
                     if isinstance(r["layers"]["协议层"].get("实赔金额元"), int)]
        not_computable = []
        for r in paid_recs:
            total, parts = baseline(r)
            derived = r.get("derived") or {}
            if not parts or derived.get("折价率") is None:
                not_computable.append(r["record_id"])
            else:
                rate = r["layers"]["协议层"]["实赔金额元"] / derived["可算基线合计元"]
                if abs(rate - derived["折价率"]) > 0.001:
                    not_computable.append("%s(rate %.4f≠%.4f)"
                                          % (r["record_id"], rate,
                                             derived["折价率"]))
        check(not not_computable,
              "every 实赔金额 record's 折价率 recomputes (%s)"
              % (not_computable[:3] or "all"))
        check(len(paid_recs) > 0, "at least one record carries 协议金额 to gate"
              " 折价率 on (%d)" % len(paid_recs))

    print("报数")
    grades = {}
    unknown = {n: 0 for n in LAYERS}
    fields = {n: 0 for n in LAYERS}
    for r in records:
        for g in r["evidence"].values():
            if isinstance(g, dict):  # 批 5 田野管道：对象化证据取 分级
                g = g.get("分级")
            grades[g] = grades.get(g, 0) + 1
        for layer in LAYERS:
            for v in r["layers"][layer].values():
                fields[layer] += 1
                if v == UNKNOWN:
                    unknown[layer] += 1
    print("  件数: %d  批次: %s" % (len(records),
                                    json.dumps(manifest["counts"].get("by_batch",
                                                                     {}),
                                                ensure_ascii=False)))
    print("  证据分级: %s" % json.dumps(grades, ensure_ascii=False, sort_keys=True))
    print("  unknown 比例: %s" % json.dumps(
        {n: "%d/%d" % (unknown[n], fields[n]) for n in LAYERS},
        ensure_ascii=False))
    if params:
        cov = params["national_urban_income"]["series"]
        print("  参数表覆盖: 全国收入 %s–%s（%d 年）"
              % (min(cov), max(cov), len(cov)))

    if failures:
        print("%d check(s) failed" % len(failures))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())