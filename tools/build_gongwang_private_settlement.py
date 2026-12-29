#!/usr/bin/env python3
"""Build the gongwang-private-settlement dataset — 工亡私了对照评估语料套件.

    python3 tools/build_gongwang_private_settlement.py
    python3 tools/check_dataset.py --dir data/gongwang-private-settlement
    python3 tools/check_gongwang_suite.py --dir data/gongwang-private-settlement

The question this corpus exists for: 工亡之后「经公」和「不经公」（私了）两条
路线，各自拿到什么。Every record is one 工亡事件档案 with four layers:

* 事实层 — 事故日期/地点/行业/用工形态/参保状态/死伤与损失（事故调查报告等）;
* 协议层 — 私了协议的签订日/实赔金额/是否列明法定项目与参照法条/履行方式;
* 基线层 — 只存计算输入（事故年度、统筹地区、供养亲属构成）。法定基线不手抄：
  由 OpenLawData《工亡待遇参数表》确定性算出，生成器把参数表版本和哈希钉进
  manifest，派生值（一次性工亡补助金、丧葬补助金、折价率）写在 derived 字段，
  不进语料正文;
* 路线层 — 经公尝试与中断点、谈判/诉讼周期天数。

Every field carries an evidence grade S1 协议原件/公文 → S2 官方通报/裁判文书 →
S3 访谈口述 → S4 推断. 采不到的字段标 "unknown" 不硬判——unknown 字段不带
分级（分级是给采到了的字段背书用的）。Every record carries its 出处（URL/文号）
and 采集日期.

田野扩展（batch-5 起，模板见 docs/gongwang-fieldwork/语料模板.md）:

* S3 口述件: evidence 条目是**对象**而非裸字符串——{"分级":"S3",
  "采集日期":"YYYY-MM-DD","采集人角色":"家属|律师|调解员|工友|…",
  "渠道":…,"口述摘要":…}. S1/S2 与历史 S4 允许裸字符串（批 1 遗留）；
  S4 对象化时须带「推断依据」；
* 双记不覆盖: 口述与 S1/S2 字段冲突时不删公文值，另立 `<字段>_口述` 字段
  （同层、同前缀），evidence 对象带「与既有字段」「冲突注记」——冲突必带注记，
  公文值原样保留；
* 金额纪律延伸到口述: `<金额字段>_口述` 一律整数元，口述文本里的万元
  照记前先换算成元（模板规则），校验与批 1 同一条款.

Input is `raw/batch-*.json` under the suite directory — one file per 采集批次,
which is also how 登记册 (ledger.json) is block-checked-off. The generator:

* recomputes every derived 基线 value from the params table and fails if a
  实赔金额 record's 折价率 is not computable (折价率必须可算);
* fails on any money field written as a string or mixed with 万元 (量纲教训);
* writes LF bytes, rebuilds the manifest programmatically (hashes, counts,
  sections), and verifies the ledger agrees with the records;
* prints the 报数 block the batch report quotes: 件数、各批次、S1–S4 分布、
  unknown 比例、参数表覆盖年度、缺口清单.

Nothing here touches the network: raw/batch files are what the collectors
collected; this tool only assembles them.
"""

import argparse
import csv
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

CSV_COLUMNS = [
    "原始链接", "案号", "案件名称", "法院", "所属地区", "案件类型",
    "案件类型编码", "来源", "审理程序", "裁判日期", "公开日期", "当事人",
    "案由", "法律依据", "全文",
]

SECTION_ORDER = ["事实层", "协议层", "基线层", "路线层", "来源"]
GRADES = {"S1", "S2", "S3", "S4"}
UNKNOWN = "unknown"
ORAL_SUFFIX = "_口述"
RELATIONS = {"冲突", "补充", "印证"}
MONEY_KEY_RE = re.compile(r"(金额|损失|补助金|工资|收入)$")
WAN_RE = re.compile(r"\d+(?:\.\d+)?\s*万")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

failures = []


def fail(msg):
    print("  FAIL %s" % msg)
    failures.append(msg)


def ok(msg):
    print("  ok   %s" % msg)


# ---------------------------------------------------------------- params ----

def load_params(path):
    raw = Path(path).read_bytes()
    params = json.loads(raw)
    if params.get("table") != "工亡待遇参数表":
        raise SystemExit("%s is not the 工亡待遇参数表" % path)
    return params, hashlib.sha256(raw).hexdigest()


def national_income(params, year):
    entry = params["national_urban_income"]["series"].get(str(year))
    return entry["value"] if entry else None


def regional_monthly_wage(params, region, incident_year):
    """丧葬补助金的统筹地区月平均工资，取事故年度的上一年度。河北工伤保险
    省级统筹：计发基数为全省全口径平均工资；衡水市序列只作参考（README 口径）。
    缺年度标 None。"""
    wage = params["regional_avg_wage"]["series"]
    year = str(incident_year - 1) if isinstance(incident_year, int) else None
    if year is None:
        return None, None
    if region and str(region).startswith("河北"):
        series = wage.get("河北省_全口径城镇单位就业人员平均工资", {})
        entry = series.get("values", {}).get(year)
        if entry:
            return entry["value"], "河北省_全口径城镇单位就业人员平均工资"
        series = wage.get("河北省_城镇非私营单位就业人员平均工资_全省", {})
        entry = series.get("values", {}).get(year)
        if entry:
            return round(entry["value"] / 12, 2), "河北省_城镇非私营（÷12，参考）"
    series = wage.get("衡水市_城镇非私营单位就业人员平均工资", {})
    entry = series.get("values", {}).get(year)
    if entry:
        return round(entry["value"] / 12, 2), "衡水市_城镇非私营（÷12，参考）"
    return None, None


def compute_derived(rec, params):
    """The deterministic 基线: derived values live here, never in 语料正文."""
    inputs = rec["layers"]["基线层"]
    year = inputs.get("事故年度")
    region = inputs.get("统筹地区")
    out = {"参数表版本": params["version"], "说明": []}
    base_parts = []
    if isinstance(year, int):
        inc = national_income(params, year - 1)
        if inc is not None:
            one_shot = 20 * inc
            out["一次性工亡补助金元"] = one_shot
            base_parts.append(one_shot)
            out["说明"].append(
                "一次性工亡补助金 20×%d（上年度全国城镇居民人均可支配收入）" % inc)
        else:
            out["说明"].append("上年度（%d）全国收入未入参数表，一次性部分不可算"
                              % (year - 1))
    else:
        out["说明"].append("事故年度 unknown，基线不可算")
    wage, wage_src = regional_monthly_wage(params, region, year)
    if wage is not None:
        funeral = round(6 * wage, 2)
        out["丧葬补助金元"] = funeral
        base_parts.append(funeral)
        out["说明"].append("丧葬补助金 6×%.2f 元/月（%s，上年度）" % (wage, wage_src))
    else:
        out["丧葬补助金元"] = None
        out["说明"].append("统筹地区上年度月平均工资未入参数表，丧葬部分不可算")
    dep = inputs.get("供养亲属构成")
    if isinstance(dep, dict):
        rules = params["basis"]["供养亲属抚恤金"]
        ratio = (dep.get("配偶", 0) * rules["配偶_每月_占本人工资"]
                 + dep.get("其他亲属", 0) * rules["其他亲属_每人每月_占本人工资"]
                 + dep.get("孤寡老人或孤儿", 0) * (rules["孤寡老人或孤儿_每人每月_加提"]
                                                   + rules["其他亲属_每人每月_占本人工资"]))
        out["供养亲属抚恤金比例合计"] = round(min(ratio, rules["合计上限_占本人工资"]), 2)
        out["说明"].append("抚恤金比例合计 %.0f%%（本人工资入表后可算月额）" % (ratio * 100))
    else:
        out["供养亲属抚恤金比例合计"] = None
    out["可算基线合计元"] = round(sum(base_parts), 2) if base_parts else None
    paid = rec["layers"]["协议层"].get("实赔金额元")
    if isinstance(paid, int) and out["可算基线合计元"]:
        out["折价率"] = round(paid / out["可算基线合计元"], 4)
    elif isinstance(paid, int):
        out["折价率"] = None
        out["说明"].append("实赔金额已知但基线不可算，折价率不可算")
    return out


# ------------------------------------------------------------ validation ----

def validate_record(rec, params):
    rid = rec["record_id"]
    layers = rec.get("layers") or {}
    if set(layers) != set(SECTION_ORDER[:4]):
        fail("%s: layers must be 事实层/协议层/基线层/路线层" % rid)
        return
    ev = rec.get("evidence") or {}
    for layer in SECTION_ORDER[:4]:
        fields_map = layers[layer]
        for field, value in fields_map.items():
            key = "%s.%s" % (layer, field)
            entry = ev.get(key)
            meta = entry if isinstance(entry, dict) else None
            grade = entry.get("分级") if meta else entry
            if value == UNKNOWN:
                if key in ev:
                    fail("%s: %s 是 unknown 却带了分级 %s" % (rid, key, entry))
                continue
            if grade not in GRADES:
                fail("%s: 字段 %s 采到了值却没有 S1–S4 分级" % (rid, key))
                continue
            # 田野扩展：S3 口述件必须对象化，带采集日期与采集人角色
            if grade == "S3":
                if meta is None:
                    fail("%s: %s 是 S3 口述件，分级必须是对象（采集日期＋"
                         "采集人角色＋口述摘要缺一不可）" % (rid, key))
                else:
                    if not DATE_RE.match(str(meta.get("采集日期") or "")):
                        fail("%s: %s 口述件缺采集日期（YYYY-MM-DD）" % (rid, key))
                    if not str(meta.get("采集人角色") or "").strip():
                        fail("%s: %s 口述件缺采集人角色" % (rid, key))
                    if not str(meta.get("口述摘要") or "").strip():
                        fail("%s: %s 口述件缺口述摘要（原文摘录或转述依据）"
                             % (rid, key))
            if grade == "S4" and meta \
                    and not str(meta.get("推断依据") or "").strip():
                fail("%s: %s 推断（S4 对象化）缺推断依据" % (rid, key))
            # 双记纪律：关系合法；冲突必带注记；_口述 字段须有同层基础字段
            rel = (meta or {}).get("与既有字段")
            if rel is not None and rel not in RELATIONS:
                fail("%s: %s 与既有字段关系 %r 不在 %s" % (rid, key, rel,
                                                           sorted(RELATIONS)))
            if rel == "冲突" and not str((meta or {}).get("冲突注记") or "").strip():
                fail("%s: %s 标了冲突却没有冲突注记（双记不覆盖，注记须写清"
                     "两说各自出处）" % (rid, key))
            if field.endswith(ORAL_SUFFIX):
                base = field[:-len(ORAL_SUFFIX)]
                if base not in fields_map:
                    fail("%s: %s 口述双记字段没有同层基础字段 %s（公文值应在，"
                         "不覆盖才谈得上双记）" % (rid, key, base))
                if grade != "S3":
                    fail("%s: %s 口述双记字段须是 S3（收到 %s）" % (rid, key, grade))
            # 金额纪律：_口述 不豁免整数元；万元照记前换算
            money_base = field[:-len(ORAL_SUFFIX)] \
                if field.endswith(ORAL_SUFFIX) else field
            if MONEY_KEY_RE.search(money_base) and value != UNKNOWN \
                    and not money_base.endswith("备注") \
                    and not isinstance(value, int):
                fail("%s: 金额字段 %s 必须是整数元（收到 %r）" % (rid, key, value))
            if isinstance(value, str) and WAN_RE.search(value) and \
                    ("金额" in field or "损失" in field or "补助金" in field) and \
                    not field.endswith("备注"):
                fail("%s: 金额字段 %s 混写了万元（%r）" % (rid, key, value))
    # 基线层 inputs must be the compute inputs, nothing derived
    derived_leak = {"法定基线", "基线合计", "折价率", "实赔", "一次性工亡补助金",
                    "丧葬补助金"} & set(layers["基线层"])
    if derived_leak:
        fail("%s: 基线层混入派生字段 %s（派生值只住 derived）"
             % (rid, sorted(derived_leak)))
    paid = layers["协议层"].get("实赔金额元")
    if isinstance(paid, int):
        d = compute_derived(rec, params)
        if d.get("折价率") is None:
            fail("%s: 实赔金额 %d 元已知，折价率却不可算（%s）"
                 % (rid, paid, "；".join(d["说明"])))


# ------------------------------------------------------------- rendering ----

def render_layer(layer, fields, evidence):
    lines = []
    for field, value in fields.items():
        key = "%s.%s" % (layer, field)
        entry = evidence.get(key)
        if isinstance(entry, dict):
            bits = [str(entry.get("分级") or "")]
            for k in ("采集日期", "采集人角色", "与既有字段"):
                if entry.get(k):
                    bits.append(str(entry[k]))
            suffix = "（%s）" % " · ".join(b for b in bits if b)
        else:
            suffix = "（%s）" % entry if entry else ""
        if isinstance(value, int):
            text = "%d 元" % value
        elif value == UNKNOWN:
            text = "unknown（未采到）"
            lines.append("%s：%s" % (field, text))
            continue
        else:
            text = str(value)
        lines.append("%s：%s%s" % (field, text, suffix))
    if not lines:
        lines.append("（本层无字段）")
    return "\n".join(lines)


def render_record(rec):
    ev = rec.get("evidence") or {}
    sections = {}
    for layer in SECTION_ORDER[:4]:
        sections[layer] = render_layer(layer, rec["layers"][layer], ev)
    src_lines = []
    for s in rec["sources"]:
        bits = [s.get("outlet", ""), s.get("kind", "")]
        if s.get("published"):
            bits.append(s["published"])
        # URL 不入全文：来源行只留 outlet/文号/采集日，URL 在 原始链接 列与
        # sources[] 里留证——docId 十六进制的 11 位数字串会撞 check_dataset 的
        # 手机号门禁（(?<!\d)1[3-9]\d{9}(?!\d)），全文是发布面，不带它。
        if s.get("文号"):
            bits.append("文号 %s" % s["文号"])
        bits.append("采集于 %s" % rec["collected_at"])
        src_lines.append(" · ".join(b for b in bits if b))
    sections["来源"] = "\n".join(src_lines)
    full_text = "\n\n".join("【%s】\n%s" % (n, sections[n]) for n in SECTION_ORDER)
    return sections, full_text


def csv_row(rec, sections, full_text):
    primary = rec["sources"][0]
    return {
        "原始链接": primary["url"] + ("" if "#" in primary["url"] else "#" + rec["record_id"]),
        "案号": rec.get("case_number") or "",
        "案件名称": rec["title"],
        "法院": rec.get("court") or "",
        "所属地区": rec["region"],
        "案件类型": "工亡事件",
        "案件类型编码": "1",
        "来源": rec.get("channel") or primary.get("outlet", ""),
        "审理程序": rec.get("procedure") or "",
        "裁判日期": rec.get("judgment_date") or "",
        "公开日期": rec.get("public_date") or "",
        "当事人": rec.get("parties") or "",
        "案由": rec.get("cause") or "",
        "法律依据": rec.get("legal_basis") or "",
        "全文": full_text,
    }


# ----------------------------------------------------------------- main -----

def main():
    ap = argparse.ArgumentParser(description="build the 工亡私了 corpus")
    ap.add_argument("--data-dir", default="data/gongwang-private-settlement")
    ap.add_argument("--params", default="../OpenLawData/parameters/gongwang/"
                                               "gongwang-benefit-params.json")
    ap.add_argument("--repo", default=".")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    root = Path(args.data_dir)
    params, params_hash = load_params(args.params)
    raw_files = sorted(root.glob("raw/batch-*.json"))
    if not raw_files:
        raise SystemExit("no raw/batch-*.json under %s" % root)

    print("params %s v%s (%s…)" % (args.params, params["version"],
                                   params_hash[:12]))
    records = []
    seen_ids = set()
    for path in raw_files:
        block = json.loads(path.read_text(encoding="utf-8"))
        batch = block["batch"]
        for rec in block["records"]:
            if rec["record_id"] in seen_ids:
                fail("%s: duplicate record_id" % rec["record_id"])
            seen_ids.add(rec["record_id"])
            rec["batch"] = batch
            records.append(rec)
    records.sort(key=lambda r: (r["batch"], r["record_id"]))

    print("validate")
    for rec in records:
        validate_record(rec, params)
    if failures:
        raise SystemExit("%d validation failure(s)" % len(failures))
    ok("%d records validated" % len(records))

    # 登记册: 按采集批次分块销项——每个销项 item 必须有档案，每份档案必须被销项
    ledger_path = root / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    by_batch = {}
    for rec in records:
        by_batch.setdefault(rec["batch"], []).append(rec["record_id"])
    for name, batch in ledger["batches"].items():
        items = batch.get("items") or []
        done = [i["case_id"] for i in items if i.get("状态") == "销项"]
        pending = [i["case_id"] for i in items if i.get("状态") == "待采"]
        have = set(by_batch.get(name, []))
        missing = [c for c in done if c not in have]
        unlogged = sorted(have - set(done) - set(pending))
        if missing:
            fail("ledger %s: 销项却无档案 %s" % (name, missing))
        if unlogged:
            fail("ledger %s: 有档案却未登记 %s" % (name, unlogged))
        if len(done) > batch.get("目标件数", 0):
            fail("ledger %s: 销项数超过目标件数" % name)
    for name in by_batch:
        if name not in ledger["batches"]:
            fail("records in batch %s but no ledger block" % name)
    if not failures:
        ok("ledger blocks agree with records")

    # build outputs
    out_records = []
    out_rows = []
    for rec in records:
        sections, full_text = render_record(rec)
        row = csv_row(rec, sections, full_text)
        out_rows.append(row)
        out_records.append({
            "record_id": rec["record_id"],
            "batch": rec["batch"],
            "channel": rec.get("channel", ""),
            "title": rec["title"],
            "region": rec["region"],
            "case_number": rec.get("case_number", ""),
            "court": rec.get("court", ""),
            "procedure": rec.get("procedure", ""),
            "judgment_date": rec.get("judgment_date", ""),
            "public_date": rec.get("public_date", ""),
            "parties": rec.get("parties", ""),
            "cause": rec.get("cause", ""),
            "legal_basis": rec.get("legal_basis", ""),
            "layers": rec["layers"],
            "evidence": rec.get("evidence", {}),
            "sources": rec["sources"],
            "collected_at": rec["collected_at"],
            "sections": sections,
            "section_order": SECTION_ORDER,
            "full_text": full_text,
            "full_text_sha256": hashlib.sha256(full_text.encode("utf-8")).hexdigest(),
            "source_url": rec["sources"][0]["url"] + ("" if "#" in rec["sources"][0]["url"] else "#" + rec["record_id"]),
            "derived": compute_derived(rec, params),
        })

    jsonl_bytes = "".join(json.dumps(r, ensure_ascii=False) + "\n"
                          for r in out_records).encode("utf-8")
    (root / "cases.jsonl").write_bytes(jsonl_bytes)

    csv_path = root / "cases.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, lineterminator="\n")
        w.writeheader()
        for row in out_rows:
            w.writerow(row)

    sections_count = {}
    for r in out_records:
        for n in r["section_order"]:
            sections_count[n] = sections_count.get(n, 0) + 1

    manifest = {
        "dataset": "gongwang-private-settlement",
        "title": "工亡私了事件档案——「经公 vs 不经公」对照评估语料（河北武邑 5·30 起）",
        "version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "tools/build_gongwang_private_settlement.py",
        "scope": "public",
        "params": {
            "table": "工亡待遇参数表",
            "path": "OpenLawData/parameters/gongwang/gongwang-benefit-params.json",
            "version": params["version"],
            "sha256": params_hash,
            "覆盖年度": {
                "全国城镇居民人均可支配收入": "2002–2025",
                "河北省_全口径月平均工资": "2019、2022、2023、2024",
                "衡水市_非私营年平均工资": "2019、2023、2024",
            },
        },
        "source": {
            "kind": "事故调查报告（政府公开公文）＋司法行政机关调解典型案例＋"
                    "裁判文书（私了协议反悔之诉）",
            "登记册": "ledger.json（按采集批次分块销项）",
        },
        "files": {
            "cases.jsonl": {"sha256": hashlib.sha256(jsonl_bytes).hexdigest(),
                            "bytes": len(jsonl_bytes), "records": len(out_records)},
            "cases.csv": {"sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                          "bytes": csv_path.stat().st_size, "records": len(out_rows)},
            "ledger.json": {"sha256": hashlib.sha256(
                ledger_path.read_bytes()).hexdigest(),
                "bytes": ledger_path.stat().st_size},
        },
        "counts": {
            "cases": len(out_records),
            "full_text_chars_total": sum(len(r["full_text"]) for r in out_records),
            "sections": sections_count,
            "by_batch": {b: len(v) for b, v in sorted(by_batch.items())},
        },
        "checks": {
            "identity_field": "record_id",
            "sort_key": ["batch", "record_id"],
            "source_url_pattern": r"^https?://[^#]+(?:#[^#]+)*$",
            "date_field": "collected_at",
            "sections_field": "sections",
            "required_sections": SECTION_ORDER,
            "text_field": "full_text",
            "publish_gate": True,
            "csv_vs_jsonl": {
                "原始链接": "source_url",
                "案号": "case_number",
                "案件名称": "title",
                "法院": "court",
                "所属地区": "region",
                "来源": "channel",
                "审理程序": "procedure",
                "裁判日期": "judgment_date",
                "公开日期": "public_date",
                "当事人": "parties",
                "案由": "cause",
                "法律依据": "legal_basis",
            },
            "pii_census": False,
        },
    }
    # 留证原件（事故调查报告 PDF 等）进 manifest 钉哈希；大件阈值内不进 LFS
    for extra in sorted((root / "sources").glob("*")):
        if extra.is_file():
            manifest["files"]["sources/" + extra.name] = {
                "sha256": hashlib.sha256(extra.read_bytes()).hexdigest(),
                "bytes": extra.stat().st_size,
            }
    # 案件类型/编码 every record shares: checker compares through `at`, keep None
    manifest["checks"]["csv_vs_jsonl_shared"] = {
        "案件类型": "工亡事件", "案件类型编码": "1",
    }
    (root / "manifest.json").write_bytes(
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    ok("wrote cases.jsonl (%d records), cases.csv, manifest.json" % len(out_records))

    # 报数 block
    grades = {}
    unknown = {n: 0 for n in SECTION_ORDER[:4]}
    fields = {n: 0 for n in SECTION_ORDER[:4]}
    oral = conflicts = 0
    roles = {}
    for r in out_records:
        for key, e in r["evidence"].items():
            g = e.get("分级") if isinstance(e, dict) else e
            grades[g] = grades.get(g, 0) + 1
            if isinstance(e, dict):
                if g == "S3":
                    oral += 1
                    role = str(e.get("采集人角色") or "").strip()
                    if role:
                        roles[role] = roles.get(role, 0) + 1
                if e.get("与既有字段") == "冲突" and str(e.get("冲突注记") or "").strip():
                    conflicts += 1
        for layer in SECTION_ORDER[:4]:
            for v in r["layers"][layer].values():
                fields[layer] += 1
                if v == UNKNOWN:
                    unknown[layer] += 1
    print("report")
    print("  套件件数: %d" % len(out_records))
    for b, v in sorted(by_batch.items()):
        print("  批次 %s: %d 件" % (b, len(v)))
    print("  证据分级: %s" % json.dumps(grades, ensure_ascii=False, sort_keys=True))
    print("  口述件（S3 对象）: %d  冲突注记: %d" % (oral, conflicts))
    if roles:
        print("  采集人角色分布: %s" % json.dumps(roles, ensure_ascii=False,
                                                  sort_keys=True))
    print("  unknown 比例: %s" % json.dumps(
        {n: "%d/%d" % (unknown[n], fields[n]) for n in SECTION_ORDER[:4]},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())