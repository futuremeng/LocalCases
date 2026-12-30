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
MONEY_KEY_RE = re.compile(r"(金额|损失|补助金|工资|收入)$")
WAN_RE = re.compile(r"\d+(?:\.\d+)?\s*万")

# ----------------------------------------------------------- schema v2 ----
# 2026-12-30 主人拍板落地（设计稿：工亡语料元数据v2与同案合并设计）。
# 每字段四件套：类型（enum/number/date/text）＋定义＋来源＋分级挂钩；
# 可算字段缺值一律 None（JSON null），禁空串；推定字段必带依据；
# 派生规则住本脚本（确定性可重放），语料只存抽取事实与推定依据。

V2_ENUMS = {
    "审级": ["仲裁", "一审", "二审", "再审", "执行", "复核", "unknown"],
    "裁判结果类型": ["判决", "调解书", "撤诉", "撤销协议", "不予撤销",
                        "发回重审", "维持", "unknown"],
    "撤销标记": ["判撤", "判不撤", "调解和解", "未涉协议", "unknown"],
    "单位性质": ["企业", "机关事业单位", "个体工商户", "自然人", "unknown"],
    "行业": ["建筑施工", "交通运输", "制造业", "矿山", "电力能源",
              "农林牧渔", "批零住餐", "居民服务", "其他", "unknown"],
    "法院层级": ["基层", "中级", "高级", "最高", "专门", "unknown"],
    "案由层级": ["一级", "二级", "三级", "四级"],
}

V2_INDUSTRY_RULES = [
    ("建筑施工", r"建筑|施工|工程|建设|市政"),
    ("交通运输", r"运输|物流|货运|客运|汽车运输|交通"),
    ("矿山", r"煤|矿|采石|非煤矿"),
    ("电力能源", r"电力|能源|电业|供电|风电|光伏"),
    ("农林牧渔", r"农业|农林|牧|渔|种植|养殖|农场的"),
    ("制造", r"制造|机械|加工|厂(?!矿)|制品|五金|铸造"),
    ("批零住餐", r"商贸|超市|批发|零售|酒店|餐饮|饭店"),
    ("居民服务", r"物业|家政|清洁|保安服务|居民服务"),
]

V2_COURT_LEVEL = [
    ("最高", r"最高人民法院"),
    ("高级", r"高级人民法院"),
    ("中级", r"中级人民法院"),
    ("专门", r"知识产权法院|海事法院|金融法院|铁路运输法院"),
    ("基层", r"人民法院"),
]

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
        for field, value in layers[layer].items():
            key = "%s.%s" % (layer, field)
            if value == UNKNOWN:
                if key in ev:
                    fail("%s: %s 是 unknown 却带了分级 %s" % (rid, key, ev[key]))
                continue
            grade = ev.get(key)
            if isinstance(grade, dict):  # 批 5 田野管道：S3 口述对象化证据 {分级,…}
                grade = grade.get("分级")
            if grade not in GRADES:
                fail("%s: 字段 %s 采到了值却没有 S1–S4 分级" % (rid, key))
            if MONEY_KEY_RE.search(field) and value != UNKNOWN \
                    and not field.endswith("备注") \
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


# ------------------------------------------------------------- schema v2 ----

def _money_yuan(num_str, unit):
    n = float(num_str.replace(",", "").replace("，", ""))
    if unit == "万":
        n *= 10000
    return int(round(n))


def _find_item_amount(full, label):
    """赔偿分项：标签紧邻金额。返回整数元或 None。"""
    label = "(?:" + label + ")"
    for m in re.finditer(
            label + r"[^。\n]{0,40}?(\d[\d,，]*(?:\.\d+)?)\s*(万元|元)", full):
        y = _money_yuan(m.group(1), m.group(2))
        if 0 < y <= 5000000:
            return y
    for m in re.finditer(
            r"(\d[\d,，]*(?:\.\d+)?)\s*(万元|元)[^。\n]{0,20}?" + label, full):
        y = _money_yuan(m.group(1), m.group(2))
        if 0 < y <= 5000000:
            return y
    return None


def compute_v2(rec, full_text, parties, case_number, court, cause, procedure,
               judgment_date, layers, source_text=None):
    """schema v2 元数据层：程序明细/当事人结构/赔偿分项/行业推定/增值派生＋案组键。
    每字段带类型声明；可算字段缺值 None；推定必带依据；派生规则住本函数可重放。
    source_text：原始文书全文（raw 档案 全文 字段，2026-12-30 从 100 机 hits 回接
    998 件）——程序/分项抽取优先用它，抽不到再退渲染全文。"""
    src_text = source_text or full_text
    v2 = {"schema": "v2-draft", "字段类型": {}}

    def put(group, field, value, ftype, grade=None, extra=None):
        entry = {"值": value, "类型": ftype}
        if grade:
            entry["分级"] = grade
        if extra:
            entry.update(extra)
        v2.setdefault(group, {})[field] = entry
        v2["字段类型"]["%s.%s" % (group, field)] = ftype

    # ---- 程序明细 ----
    # 审级：案号审级代号确定性判（S2 文书原生）
    shenji = "unknown"
    cn = case_number or ""
    if re.search(r"民终|刑终|行终|知民终|民辖终", cn):
        shenji = "二审"
    elif re.search(r"民初|刑初|行初", cn):
        shenji = "一审"
    elif re.search(r"民申|刑申|行申|民再|刑再|行再|重字|民监|刑监|行监", cn):
        shenji = "再审"
    elif re.search(r"执", cn):
        shenji = "执行"
    elif re.search(r"仲裁", (procedure or "") + (cause or "")):
        shenji = "仲裁"
    put("程序明细", "审级", shenji, "enum", "S2" if shenji != "unknown" else None)

    # 立案日：文书首段立案叙述（S2）；文书网镜像语料多无此叙述，留 None
    lian = None
    m = re.search(r"((?:19|20)\d{2})年(\d{1,2})月(\d{1,2})日[^。\n]{0,20}?"
                  r"(?:立案|受理)", src_text)
    if m:
        lian = "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)),
                                   int(m.group(3)))
    put("程序明细", "立案日", lian, "date", "S2" if lian else None)

    # 裁判日：现有 judgment_date 字段（文书网原生，已结构化）
    jd = judgment_date if judgment_date else None
    put("程序明细", "裁判日", jd, "date", "S2" if jd else None)

    # 裁判结果类型：文末判决/调解/裁定段动词（S2，原始全文优先）
    result = "unknown"
    tail = src_text[-1500:] if len(src_text) > 1500 else src_text
    if re.search(r"准许撤诉|按撤诉处理|准予撤诉", tail):
        result = "撤诉"
    elif re.search(r"发回重审|撤销原判.*发回", tail):
        result = "发回重审"
    elif re.search(r"判决如下|裁定如下|判决如下", tail):
        if re.search(r"撤销[^。\n]{0,12}(协议|合同)|协议[^。\n]{0,8}撤销",
                     src_text):
            result = "撤销协议"
        elif re.search(r"维持原判|维持[^。\n]{0,8}(判决|协议|原判)", tail):
            result = "维持"
        else:
            result = "判决"
    elif re.search(r"调解如下|达成[^。\n]{0,10}调解协议|司法确认|调解书",
                   src_text):
        result = "调解书"
    elif re.search(r"不予撤销|驳回[^。\n]{0,12}撤销|协议[^。\n]{0,8}有效",
                   tail):
        result = "不予撤销"
    put("程序明细", "裁判结果类型", result, "enum",
        "S2" if result != "unknown" else None)

    # 撤销标记：裁判结果类型×协议层共现（派生规则住此，可重放）
    xieyi_qian = bool(layers.get("协议层", {}).get("协议签订日")) or \
        bool(layers.get("协议层", {}).get("协议金额元"))
    if result == "撤销协议":
        mark = "判撤"
    elif result == "不予撤销":
        mark = "判不撤"
    elif result == "调解书":
        mark = "调解和解"
    elif xieyi_qian:
        mark = "未涉协议"
    else:
        mark = "unknown"
    put("程序明细", "撤销标记", mark, "enum",
        "S2" if mark != "unknown" else None,
        extra={"规则": "裁判结果类型×协议层共现（派生，住生成器可重放）"})

    # ---- 当事人结构 ----
    # 角色化：parties 字段分号切段、冒号分角色（S2 文书原生）
    yuan_gao, bei_gao = [], []
    for seg in re.split(r"[；;]", parties or ""):
        seg = seg.strip()
        if not seg:
            continue
        m = re.match(r"^(申请人|原告|死者|雇主|赔偿方|家属|被申请人|被告|"
                     r"调解机构|房东)[:：]?(.*)", seg)
        if not m:
            continue
        role, body = m.group(1), m.group(2)
        names = [n for n in re.split(r"[，,、/\s]+", body)
                 if 2 <= len(n) <= 12]
        if role in ("申请人", "原告", "死者", "家属"):
            for n in names:
                yuan_gao.append({"姓名": n, "角色": role})
        elif role in ("被申请人", "被告", "雇主", "赔偿方", "房东"):
            for n in names:
                bei_gao.append({"姓名": n, "角色": role})
    put("当事人结构", "原告", yuan_gao or None, "text",
        "S2" if yuan_gao else None)
    put("当事人结构", "被告", bei_gao or None, "text",
        "S2" if bei_gao else None)

    # 单位性质：被告名称后缀确定性推（S4 推定，带依据）
    nature = "unknown"
    basis = None
    joined = " ".join(b["姓名"] for b in bei_gao)
    if re.search(r"公司|厂|中心|合作社|集团|企业|公司", joined):
        nature, basis = "企业", "被告名含公司/厂/中心类后缀"
    elif re.search(r"事业|机关|政府|镇|街道|村委", joined):
        nature, basis = "机关事业单位", "被告名含机关事业单位后缀"
    elif re.search(r"经营户|个体", joined):
        nature, basis = "个体工商户", "被告名含经营户后缀"
    elif bei_gao and nature == "unknown" and all(
            len(b["姓名"]) <= 4 and not re.search(r"公司|厂|中心", b["姓名"])
            for b in bei_gao):
        nature, basis = "自然人", "被告名为自然人姓名形态"
    put("当事人结构", "单位性质", nature, "enum",
        "S4" if nature != "unknown" else None,
        extra={"依据": basis} if basis else None)

    # 供养亲属：文书「被扶养人/供养亲属」段计数（S2）
    dep = None
    m = re.search(r"(?:被扶养人|供养亲属)[^。\n]{0,60}?"
                  r"(\d+)\s*人", src_text)
    if m:
        dep = int(m.group(1))
    put("当事人结构", "供养亲属人数", dep, "number", "S2" if dep else None)

    # ---- 赔偿分项（整数元；分项抽不到而总额可抽时 None＋备注）----
    fenxiang = {
        "丧葬补助金元": _find_item_amount(src_text, r"丧葬补助金|丧葬费"),
        "一次性工亡补助金元": _find_item_amount(
            src_text, r"一次性工亡补助金|工亡补助金"),
        "抚恤金元": _find_item_amount(src_text, r"抚恤金"),
        "精神损害抚慰金元": _find_item_amount(
            src_text, r"精神损害抚慰金|精神抚慰金"),
    }
    for fname, val in fenxiang.items():
        put("赔偿分项", fname, val, "number", "S2" if val else None)
    # 抚恤金按月支付口径（S4 推定须标注）
    if fenxiang["抚恤金元"] and re.search(r"按月|每月|逐月", src_text):
        v2["赔偿分项"]["抚恤金元"]["备注"] = "文书含按月支付语境，换算口径待核"

    # ---- 行业推定（S4 推定必带依据）----
    ind, ind_basis = "unknown", None
    corpus = joined + " " + (cause or "") + " " + (court or "")
    for label, rx in V2_INDUSTRY_RULES:
        m = re.search(rx, corpus)
        if m:
            ind = {"制造": "制造业"}.get(label, label)
            ind_basis = "命中规则词「%s」（%s 段）" % (m.group(0),
                                                      "被告/案由/法院")
            break
    fact_ind = layers.get("事实层", {}).get("行业")
    if fact_ind and fact_ind != UNKNOWN:
        ind, ind_basis = fact_ind, "事实层行业字段原生（S2 优先于推定）"
    put("行业推定", "行业", ind, "enum",
        "S2" if (fact_ind and fact_ind != UNKNOWN) else
        ("S4" if ind != "unknown" else None),
        extra={"依据": ind_basis} if ind_basis else None)

    # ---- 增值派生（selectdataset 借鉴；规则住此可重放）----
    level = "unknown"
    for label, rx in V2_COURT_LEVEL:
        if re.search(rx, court or ""):
            level = label
            break
    put("增值派生", "法院层级", level, "enum",
        "S4" if level != "unknown" else None,
        extra={"规则": "法院名后缀确定性匹配"})

    std_cause = None
    if cause:
        std_cause = re.split(r"[·・,，(（]", cause)[0].strip() or None
    put("增值派生", "标准化案由", std_cause, "text",
        "S2" if std_cause else None,
        extra={"规则": "案由首段归一"})

    depth = len(re.split(r"[·・]", cause or "")) if cause else 0
    cengji = {1: "一级", 2: "二级", 3: "三级"}.get(min(depth, 3)) if depth else None
    if cengji:
        put("增值派生", "案由层级", cengji, "enum", "S4",
            extra={"规则": "案由分隔层数（·计数）"})

    # ---- 案组键（精确档：当事人集合×案由族系；试算 1017 件 37 组 >1）----
    names = sorted({p["姓名"] for p in yuan_gao} | {b["姓名"] for b in bei_gao})
    if len(names) >= 2 and cause:
        import hashlib as _hl
        key = "|".join(names) + "|" + (cause or "")[:6]
        gid = "cg-" + _hl.sha256(key.encode("utf-8")).hexdigest()[:12]
        put("案组", "case_group_id", gid, "text", "S4",
            extra={"规则": "精确档：当事人集合（≥2 有效名）×案由前 6 字"})
    return v2


# ------------------------------------------------------------- rendering ----

def render_layer(layer, fields, evidence):
    lines = []
    for field, value in fields.items():
        key = "%s.%s" % (layer, field)
        grade = evidence.get(key)
        suffix = "（%s）" % grade if grade else ""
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

    # 去重前置（2026-12-30 主人拍板）：同案号＝同一文书（中文案号一案一号），
    # 多件＝同文重复入库（docId 异体/公开日异体）。raw 档案不删，生成器层销项：
    # 规范件＝公开日/裁判日最早者（平手取 record_id 字典序小），冗余件剔出 cases
    # 但留在 raw，登记册标 去重 状态留痕可回放。
    by_cn = {}
    for rec in records:
        cn = (rec.get("case_number") or "").strip()
        if cn:
            by_cn.setdefault(cn, []).append(rec)
    deduped = []
    drop_ids = set()
    for cn, group in by_cn.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda r: ((r.get("public_date") or r.get("judgment_date")
                                   or "9999-99-99"), r["record_id"]))
        for rec in group[1:]:
            deduped.append((rec["record_id"], cn, group[0]["record_id"]))
            drop_ids.add(rec["record_id"])
    if deduped:
        records = [r for r in records if r["record_id"] not in drop_ids]
        print("dedup: %d 冗余件剔出（raw 档案保留，登记册标 去重）" % len(deduped))
        for rid, cn, keeper in deduped[:5]:
            print("  %s → 规范件 %s（%s）" % (rid, keeper, cn))
        if len(deduped) > 5:
            print("  …共 %d 件，全量见 manifest 去重块" % len(deduped))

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
        duped = [i["case_id"] for i in items if i.get("状态") == "去重"]
        have = set(by_batch.get(name, []))
        missing = [c for c in done if c not in have]
        unlogged = sorted(have - set(done) - set(pending))
        dup_kept = [c for c in duped if c in have]
        if missing:
            fail("ledger %s: 销项却无档案 %s" % (name, missing))
        if unlogged:
            fail("ledger %s: 有档案却未登记 %s" % (name, unlogged))
        if dup_kept:
            fail("ledger %s: 标 去重 却仍有档案 %s" % (name, dup_kept))
        if len(done) + len(duped) > batch.get("目标件数", 0):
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
            "v2": compute_v2(rec, full_text, rec.get("parties", ""),
                             rec.get("case_number", ""), rec.get("court", ""),
                             rec.get("cause", ""), rec.get("procedure", ""),
                             rec.get("judgment_date", ""), rec["layers"],
                             source_text=rec.get("全文")),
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
        "去重": {
            "规则": "同案号＝同一文书；规范件＝公开日/裁判日最早者（平手取 record_id 字典序小）；"
                    "raw 档案不删，登记册标 去重 状态留痕可回放（2026-12-30 主人拍板）",
            "剔除件数": len(deduped),
            "剔除清单": [{"去重件": rid, "案号": cn, "规范件": keeper}
                          for rid, cn, keeper in sorted(deduped)],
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
    for r in out_records:
        for g in r["evidence"].values():
            if isinstance(g, dict):  # 批 5 田野管道：对象化证据取 分级
                g = g.get("分级")
            grades[g] = grades.get(g, 0) + 1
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
    print("  unknown 比例: %s" % json.dumps(
        {n: "%d/%d" % (unknown[n], fields[n]) for n in SECTION_ORDER[:4]},
        ensure_ascii=False))

    # ---- schema v2 覆盖与可计算性自检（7 条验收标淮前 5 条；案组/全文段级另计）----
    v2_cov, v2_bad, v2_grades = {}, [], {}
    V2_TYPES = {"enum", "number", "date", "text"}
    for r in out_records:
        v2 = r.get("v2") or {}
        for group, fields_ in v2.items():
            if group in ("schema", "字段类型"):
                continue
            for fname, entry in fields_.items():
                key = "%s.%s" % (group, fname)
                c = v2_cov.setdefault(key, {"n": 0, "有值": 0})
                c["n"] += 1
                val = entry.get("值")
                if val is not None and val != "unknown" and val != []:
                    c["有值"] += 1
                # 自检 1：四类分明
                if entry.get("类型") not in V2_TYPES:
                    v2_bad.append("%s: %s 类型非法 %r"
                                  % (r["record_id"], key, entry.get("类型")))
                # 自检 2：金额整数元
                if fname.endswith("元") and val is not None and \
                        not isinstance(val, int):
                    v2_bad.append("%s: %s 金额非整数 %r" % (r["record_id"], key, val))
                # 自检 3：推定不裸奔（S4 必带依据/规则）
                if entry.get("分级") == "S4" and \
                        not entry.get("依据") and not entry.get("规则"):
                    v2_bad.append("%s: %s S4 推定无依据" % (r["record_id"], key))
                # 自检 4：缺值显式（enum unknown 合法，number/date 缺值须 None）
                if entry.get("类型") in ("number", "date") and \
                        val is not None and not isinstance(val, (int, str)):
                    v2_bad.append("%s: %s 类型混写 %r" % (r["record_id"], key, val))
                g = entry.get("分级")
                if g:
                    v2_grades[g] = v2_grades.get(g, 0) + 1
    print("  v2 覆盖（有值/总数）: %s" % json.dumps(
        {k: "%d/%d" % (c["有值"], c["n"])
         for k, c in sorted(v2_cov.items()) if c["有值"]},
        ensure_ascii=False))
    print("  v2 分级: %s" % json.dumps(v2_grades, ensure_ascii=False,
                                         sort_keys=True))
    if v2_bad:
        print("  v2 自检 FAIL %d 条（前 10）:" % len(v2_bad))
        for b in v2_bad[:10]:
            print("    %s" % b)
    else:
        ok("v2 可计算性自检通过（四类分明/金额整数元/推定带依据/缺值显式）")
    return 0


if __name__ == "__main__":
    sys.exit(main())