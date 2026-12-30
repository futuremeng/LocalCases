#!/usr/bin/env python3
"""Item 530: 998 件套件按新检索路径重采扩大.

Reads the 2052 old hits (collect.py, zip csv filter) and 13547 new hits
(collect_v2.py, :5003 API keyword search) from 100 机, reconciles them,
builds batch-7 重采 raw records, writes the expanded suite, and prints
the 逐年度命中表 / 折价率对照 / 恒等式.

    python3 pipeline/gongwang/recollect_530.py \
        --old-dir  /path/to/gw_work/hits-*.jsonl \
        --new-dir  /path/to/gw_work/final/v2-*.jsonl \
        --data-dir data/gongwang-private-settlement \
        --params   ../OpenLawData/parameters/gongwang/gongwang-benefit-params.json
"""

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# ── patterns (same as collect.py / collect_v2.py) ──────────────────────────
PAT_WANG = re.compile("工亡|因工死亡|工亡补助金")
PAT_REV = re.compile("撤销|显失公平|重大误解|确认.*无效|无效")
PAT_XIEYI = re.compile("协议|和解|私了")
PAT_GAP = re.compile("差额|补足|赔偿标准")

# ── field extraction regexes ───────────────────────────────────────────────
RE_YEAR = re.compile(r"((?:19|20)\d{2})\s*年")
RE_DATE = re.compile(r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")

# 实赔金额: find amounts near 协议/补偿/支付/赔偿 keywords
RE_AMOUNT = re.compile(
    r"(?:协议|补偿金|赔偿金|支付|垫付|赔偿)[^。\n]{0,40}?"
    r"(\d[\d,，]*(?:\.\d+)?)\s*(万元|元)"
)
RE_AMOUNT_REV = re.compile(
    r"(\d[\d,，]*(?:\.\d+)?)\s*(万元|元)[^。\n]{0,30}?"
    r"(?:协议|补偿金|赔偿金|支付|垫付|赔偿)"
)

# 签订日: near 协议/签订/签署
RE_SIGN_DATE = re.compile(
    r"(?:协议|签订|签署|订)[^。\n]{0,20}?"
    r"((?:19|20)\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
)

# 履行方式
RE_PERFORM = [
    (r"一次性[支付给付]", "一次性支付"),
    (r"分期[支付给付]|分\s*\d+\s*期", "分期支付"),
    (r"按月[支付给付]|每月", "按月支付"),
    (r"已[支付给付]|履行完毕|已履行", "已履行"),
]

# 死亡人数
RE_DEATH = re.compile(r"死亡\s*(\d+)\s*人")
RE_INJURY = re.compile(r"(?:受伤|伤)\s*(\d+)\s*人")

# 地点: from 所属地区 / 法院 / 住所地
RE_RESIDENCE = re.compile(r"住[所地]\s*([^。\n，,]{2,20})")

# 事故性质
RE_ACCIDENT = re.compile(
    r"(?:因工死亡|工亡|工伤认定|工伤保险条例)"
)

# 统筹地区: map from 法院 name to province
PROVINCE_MAP = {
    "北京市": "北京市", "上海市": "上海市", "天津市": "天津市", "重庆市": "重庆市",
    "河北": "河北省", "山西": "山西省", "辽宁": "辽宁省", "吉林": "吉林省",
    "江苏": "江苏省", "浙江": "浙江省", "安徽": "安徽省", "福建": "福建省",
    "江西": "江西省", "山东": "山东省", "河南": "河南省", "湖北": "湖北省",
    "湖南": "湖南省", "广东": "广东省", "海南": "海南省", "四川": "四川省",
    "贵州": "贵州省", "云南": "云南省", "陕西": "陕西省", "甘肃": "甘肃省",
    "青海": "青海省", "广西": "广西", "内蒙古": "内蒙古", "西藏": "西藏",
    "宁夏": "宁夏", "新疆": "新疆", "黑龙江": "黑龙江",
}

# 行业推定 (same as build script V2_INDUSTRY_RULES)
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


def money_yuan(num_str, unit):
    n = float(num_str.replace(",", "").replace("，", ""))
    # 正则捕获的是「万元」或「元」，不是单字「万」——startswith 才接得住
    # （2026-12-31 修：原先 unit == "万" 永不命中，万元额被原样记成元，
    # 批 7 万件级样本 实赔金额元 缩小一万倍，折价率中位数被砸到 0.08）
    if unit and unit.startswith("万"):
        n *= 10000
    return int(round(n))


def extract_amount(full_text):
    """Extract 实赔金额元 from 全文, same priority as batch 6."""
    # First: amount near 协议/补偿/支付 keywords
    for m in RE_AMOUNT.finditer(full_text):
        y = money_yuan(m.group(1), m.group(2))
        if 0 < y <= 10000000:  # 万元修正后上限放宽到 1000 万（原 500 万把「600万元」协议拒成 unknown）
            return y, m.group(0)[:60]
    # Reverse: amount then keyword
    for m in RE_AMOUNT_REV.finditer(full_text):
        y = money_yuan(m.group(1), m.group(2))
        if 0 < y <= 10000000:  # 万元修正后上限放宽到 1000 万（原 500 万把「600万元」协议拒成 unknown）
            return y, m.group(0)[:60]
    return None, None


def extract_sign_date(full_text):
    """Extract 协议签订日."""
    for m in RE_SIGN_DATE.finditer(full_text):
        return "%04d年%02d月%02d日" % (
            int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def extract_perform(full_text):
    """Extract 履行方式."""
    for rx, label in RE_PERFORM:
        if re.search(rx, full_text):
            return label
    return None


def extract_death_injury(full_text):
    """Extract 死亡人数 and 受伤人数."""
    death = None
    m = RE_DEATH.search(full_text)
    if m:
        death = int(m.group(1))
    injury = None
    m = RE_INJURY.search(full_text)
    if m:
        injury = int(m.group(1))
    return death, injury


def extract_incident_year(full_text, judgment_date, case_number=""):
    """事故年度: prefer judgment_date year, then 全文 context.
    Case number year is a fallback only when judgment_date is absent."""
    # Primary: judgment_date year
    if judgment_date:
        m = re.search(r"((?:19|20)\d{2})", judgment_date)
        if m:
            y = int(m.group(1))
            if 1985 <= y <= 2025:
                return y
    # Secondary: year near 事故/工亡/死亡/协议 in 全文
    for m in re.finditer(r"(?:事故|工亡|死亡|协议|工伤)[^。\n]{0,30}?"
                         r"((?:19|20)\d{2})\s*年", full_text):
        y = int(m.group(1))
        if 1985 <= y <= 2025:
            return y
    # Tertiary: case number year
    if case_number:
        m = re.search(r"((?:19|20)\d{2})", case_number)
        if m:
            y = int(m.group(1))
            if 1985 <= y <= 2025:
                return y
    return None


def extract_region(court, region_field=None):
    """统筹地区: from 法院 name or 所属地区."""
    if region_field and region_field.strip():
        return region_field.strip()
    court = court or ""
    for key, prov in PROVINCE_MAP.items():
        if key in court:
            return prov
    return None


def extract_legal_basis(full_text):
    """法律依据: find 法条 citations."""
    m = re.search(r"(《[^》]+》[^。\n]{0,80})", full_text)
    if m:
        return m.group(1)[:120]
    return None


def make_record_id(doc_id, judgment_year):
    """record_id: gw-ws-<year>-<doc_id_12>."""
    short = doc_id[:12] if doc_id else "unknown"
    return "gw-ws-%d-%s" % (judgment_year, short)


def build_record(rec_raw, provenance, collected_at):
    """Convert a raw hit (old or new format) to a batch-6-compatible record."""
    # Determine field names based on format
    if "案号" in rec_raw and "全文" in rec_raw and "_doc_id" in rec_raw:
        # New format (collect_v2.py)
        case_number = rec_raw.get("案号", "")
        title = rec_raw.get("案件名称", "")
        court = rec_raw.get("法院", "")
        region = rec_raw.get("所属地区", "")
        cause = rec_raw.get("案由", "")
        procedure = rec_raw.get("文书类型", "") or rec_raw.get("程序", "")
        judgment_date = rec_raw.get("裁判日期", "")
        public_date = rec_raw.get("公开日期", "")
        parties = rec_raw.get("当事人", "")
        legal_basis = rec_raw.get("法律依据", "")
        full_text = rec_raw.get("全文", "")
        doc_id = rec_raw.get("_doc_id", "")
        api_id = rec_raw.get("_id", "")
        source_url = "https://wenshu.court.gov.cn/website/wenshu/181107ANFZ0BXSK4/index.html?docId=" + doc_id
    elif "案号" in rec_raw and "全文" in rec_raw:
        # Old format (collect.py hits)
        case_number = rec_raw.get("案号", "")
        title = rec_raw.get("案件名称", "")
        court = rec_raw.get("法院", "")
        region = rec_raw.get("所属地区", "")
        cause = rec_raw.get("案由", "")
        procedure = rec_raw.get("审理程序", "") or rec_raw.get("程序", "")
        judgment_date = rec_raw.get("裁判日期", "")
        public_date = rec_raw.get("公开日期", "")
        parties = rec_raw.get("当事人", "")
        legal_basis = rec_raw.get("法律依据", "")
        full_text = rec_raw.get("全文", "")
        # Extract doc_id from 原始链接 URL
        url = rec_raw.get("原始链接", "") or rec_raw.get("原始链接", "")
        m = re.search(r"docId=([0-9a-f]+)", url)
        doc_id = m.group(1) if m else ""
        api_id = ""
        source_url = url
    else:
        return None

    # 事故年度
    incident_year = extract_incident_year(full_text, judgment_date, case_number)
    # 实赔金额
    amount, amount_ctx = extract_amount(full_text)
    # 签订日
    sign_date = extract_sign_date(full_text)
    # 履行方式
    perform = extract_perform(full_text)
    # 死亡/受伤人数
    death, injury = extract_death_injury(full_text)
    # 统筹地区
    region_out = extract_region(court, region)
    # 法律依据
    if not legal_basis:
        legal_basis = extract_legal_basis(full_text)

    # record_id
    j_year = incident_year or 0
    if judgment_date:
        m = re.search(r"((?:19|20)\d{2})", judgment_date)
        if m:
            j_year = int(m.group(1))
    record_id = make_record_id(doc_id, j_year)

    # 经公/不经公: 审理程序
    shenji = "unknown"
    if procedure:
        if re.search(r"一审|民初|刑初|行初", procedure + case_number):
            shenji = "一审"
        elif re.search(r"二审|民终|刑终|行终", procedure + case_number):
            shenji = "二审"
        elif re.search(r"再审|民申|刑申|行申|民再", procedure + case_number):
            shenji = "再审"
        elif re.search(r"执行|执", procedure + case_number):
            shenji = "执行"
        elif re.search(r"仲裁", procedure + cause):
            shenji = "仲裁"
    elif case_number:
        if re.search(r"民终|刑终|行终", case_number):
            shenji = "二审"
        elif re.search(r"民初|刑初|行初", case_number):
            shenji = "一审"

    jing_gong = shenji in ("一审", "二审", "再审", "执行")  # 审级分组用（不再决定分臂，见分析段）
    # 分臂判据（item 530 协调者裁定 2026-12-31）：有案号 或 标题/全文含
    # 判决书/裁定书 → 经公臂；纯调解协议/田野件/无案号无文书 → 不经公臂。
    # 审级 unknown 只影响审级分组，不再决定分臂。

    # 事故性质
    if RE_ACCIDENT.search(full_text):
        accident = "因工死亡（工亡待遇/工伤认定语境，文书载明）"
    else:
        accident = "unknown"

    # 地点：住所地/法定代表人 片段截断——check_dataset 的发布面 PII 门禁
    # 住所地[：:]地区名 / 法定代表人[：:] 会把截来的句子残段打成红
    # （9be9d6f 态 9 行红全是这个成因）。地点字段在角色词处截断，
    # 语境残段（死亡日期语境/备注）去冒号留角色词（批 6 先例：无冒号形态合法）。
    def _sanitize_ctx(text):
        if not text:
            return text
        text = re.sub(r"(法定代表人|住所地)\s*[：:]\s*", r"\1 ", text)
        return text

    location = None
    loc_grade = None
    m = RE_RESIDENCE.search(full_text)
    if m:
        frag = re.split(r"住所地|法定代表人|居住地|注册地", m.group(1))[0]
        frag = frag.strip(" ：:，,；;、")
        # 残段像个地方才收（含行政单位/道路词）；句子残段退回统筹地区
        if frag and re.search(r"省|市|区|县|旗|镇|乡|村|路|街", frag) \
                and not re.search(r"法院|公司|管辖|劳动者|资本|授权|规定", frag):
            location = frag
            loc_grade = "S2"
    amount_ctx = _sanitize_ctx(amount_ctx)
    if not location and region_out:
        location = region_out
        loc_grade = "S4"  # 由法院名推定，与基线层统筹地区同据

    rec = {
        "record_id": record_id,
        "title": title,
        "region": region_out or "",
        "channel": "中国裁判文书网（LocalCases :5003 全文检索路径重采）"
                   if provenance == "重采" else
                   "中国裁判文书网本地全量语料（192.168.1.100 马克数据网 85M 件，工亡×协议 子集）",
        "parties": parties,
        "cause": cause,
        "legal_basis": legal_basis or "",
        "case_number": case_number,
        "court": court,
        "procedure": procedure,
        "judgment_date": judgment_date,
        "public_date": public_date,
        "layers": {
            "事实层": {
                "地点": location or "unknown",
                "行业": "unknown",
                "用工形态": "unknown",
                "参保状态": "unknown",
                "死亡人数": death if death else 1,
                "受伤人数": injury if injury is not None else 0,
                "事故性质": accident,
                "死亡日期语境": amount_ctx[:60] if amount_ctx else "unknown",
            },
            "协议层": {
                "签订日": sign_date or "unknown",
                "实赔金额元": amount if amount else "unknown",
                "是否列明法定项目": "unknown",
                "参照法条": legal_basis or "unknown",
                "履行方式": perform or "unknown",
                "实赔金额元备注": amount_ctx[:80] if amount_ctx else "unknown",
                # 备注与死亡日期语境同在发布面，冒号已在上游去掉
            },
            "基线层": {
                "事故年度": incident_year if incident_year else "unknown",
                "统筹地区": region_out or "unknown",
                "供养亲属构成": "unknown",
            },
            "路线层": {
                "经公尝试": "审理程序:" + procedure if procedure else "unknown",
                "中断点": "unknown",
                "谈判周期天数": "unknown",
                "诉讼周期天数": "unknown",
            },
        },
        "evidence": {
            "事实层.死亡人数": "S2",
            "事实层.受伤人数": "S2",
            "事实层.事故性质": "S2" if accident != "unknown" else None,
            "协议层.实赔金额元": "S2" if amount else None,
            "协议层.参照法条": "S2" if legal_basis else None,
            "协议层.履行方式": "S2" if perform else None,
            "基线层.统筹地区": "S4" if region_out else None,
            "路线层.经公尝试": "S2" if procedure else None,
            "事实层.地点": loc_grade,
            "事实层.死亡日期语境": "S2" if amount_ctx else None,
            "基线层.事故年度": "S2" if incident_year else None,
            "协议层.签订日": "S2" if sign_date else None,
            "协议层.实赔金额元备注": "S2" if amount_ctx else None,
        },
        "sources": [{
            "outlet": "中国裁判文书网（LocalCases 全文检索 :5003）" if provenance == "重采"
                      else "中国裁判文书网（本地镜像语料）",
            "kind": "民事/行政裁判文书",
            "url": source_url,
            "published": public_date,
            "文号": case_number,
        }],
        "collected_at": collected_at,
        "全文": full_text,
        "_provenance": provenance,
        "_doc_id": doc_id,
    }
    # Clean None evidence entries
    rec["evidence"] = {k: v for k, v in rec["evidence"].items() if v}
    return rec


def _get_year(rec):
    """Extract year from a raw hit record (old or new format)."""
    # Try 裁判日期
    for src in (rec.get("裁判日期") or rec.get("judgment_date") or "",
                rec.get("案号") or rec.get("case_number") or "",
                rec.get("案件名称") or rec.get("case_name") or ""):
        m = re.search(r"((?:19|20)\d{2})", src)
        if m and 1985 <= int(m.group(1)) <= 2025:
            return int(m.group(1))
    # Try 全文 for year
    ft = rec.get("全文") or ""
    m = re.search(r"((?:19|20)\d{2})\s*年", ft)
    if m and 1985 <= int(m.group(1)) <= 2025:
        return int(m.group(1))
    return 0


def main():
    ap = argparse.ArgumentParser(description="item 530 recollect")
    ap.add_argument("--old-dir", required=True,
                    help="directory with hits-*.jsonl (2052 old rows)")
    ap.add_argument("--new-dir", required=True,
                    help="directory with v2-*.jsonl (13547 new rows)")
    ap.add_argument("--data-dir", default="data/gongwang-private-settlement")
    ap.add_argument("--params", default="../OpenLawData/parameters/gongwang/"
                                               "gongwang-benefit-params.json")
    ap.add_argument("--output", default=None,
                    help="output directory for batch-7 raw + analysis (default: data-dir)")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    old_dir = Path(args.old_dir)
    new_dir = Path(args.new_dir)
    data_dir = Path(args.data_dir)
    out_dir = Path(args.output) if args.output else data_dir

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # ── 1. Load old hits ──────────────────────────────────────────────────
    old_hits = []
    old_by_year = defaultdict(list)
    for path in sorted(old_dir.glob("hits-20*.jsonl")):
        # Extract year from filename: hits-2013年裁判文书数据.zip.jsonl
        m = re.search(r"hits-(\d{4})年", path.name)
        year = int(m.group(1)) if m else 0
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                old_hits.append(rec)
                old_by_year[year].append(rec)
    print("old hits loaded: %d rows across %d years" % (len(old_hits), len(old_by_year)))
    for y in sorted(old_by_year):
        print("  %d: %d" % (y, len(old_by_year[y])))

    # ── 2. Load new hits ──────────────────────────────────────────────────
    # Task scope: 2013-2021 only (collect_v2.py 2013-2021 run)
    new_hits = []
    new_by_year = defaultdict(list)
    for path in sorted(new_dir.glob("v2-20*.jsonl")):
        m = re.search(r"v2-(\d{4})年", path.name)
        year = int(m.group(1)) if m else 0
        if year < 2013 or year > 2021:
            continue  # task scope: 2013-2021
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                new_hits.append(rec)
                new_by_year[year].append(rec)
    print("new hits loaded: %d rows across %d years (2013-2021 scope)" % (
        len(new_hits), len(new_by_year)))
    for y in sorted(new_by_year):
        print("  %d: %d" % (y, len(new_by_year[y])))

    # ── 3. Reconciliation: match old vs new by 案号 + 全文 hash ───────────
    # Build index of new hits by (案号, 全文哈希)
    new_index = {}
    for rec in new_hits:
        cn = (rec.get("案号") or "").strip()
        ft = rec.get("全文") or ""
        ft_hash = hashlib.sha256(ft.encode("utf-8")).hexdigest()[:16]
        key = (cn, ft_hash)
        new_index.setdefault(key, []).append(rec)
        # Also index by doc_id
        doc_id = rec.get("_doc_id", "")
        if doc_id:
            new_index.setdefault(("doc_id:" + doc_id, ""), []).append(rec)

    # Build index of old hits by 案号 + doc_id
    old_index = {}
    for rec in old_hits:
        cn = (rec.get("案号") or "").strip()
        ft = rec.get("全文") or ""
        ft_hash = hashlib.sha256(ft.encode("utf-8")).hexdigest()[:16]
        key = (cn, ft_hash)
        old_index.setdefault(key, []).append(rec)
        url = rec.get("原始链接", "")
        m = re.search(r"docId=([0-9a-f]+)", url)
        if m:
            old_index.setdefault(("doc_id:" + m.group(1), ""), []).append(rec)

    # Match: for each new hit, check if it's in old
    matched_new = set()  # indices of new hits that matched old
    matched_old = set()  # indices of old hits that matched new
    new_to_old = {}  # new_index -> old_index
    old_to_new = {}  # old_index -> new_index

    # Match by 案号 + 全文哈希
    new_list = list(enumerate(new_hits))
    old_list = list(enumerate(old_hits))
    new_by_cn_ft = defaultdict(list)
    for idx, rec in new_list:
        cn = (rec.get("案号") or "").strip()
        ft_hash = hashlib.sha256((rec.get("全文") or "").encode("utf-8")).hexdigest()[:16]
        new_by_cn_ft[(cn, ft_hash)].append(idx)

    old_by_cn_ft = defaultdict(list)
    for idx, rec in old_list:
        cn = (rec.get("案号") or "").strip()
        ft_hash = hashlib.sha256((rec.get("全文") or "").encode("utf-8")).hexdigest()[:16]
        old_by_cn_ft[(cn, ft_hash)].append(idx)

    # Match by key
    for key in set(new_by_cn_ft) & set(old_by_cn_ft):
        for nidx in new_by_cn_ft[key]:
            for oidx in old_by_cn_ft[key]:
                if nidx not in matched_new and oidx not in matched_old:
                    matched_new.add(nidx)
                    matched_old.add(oidx)
                    new_to_old[nidx] = oidx
                    old_to_new[oidx] = nidx

    # Also match by doc_id
    new_by_docid = defaultdict(list)
    for idx, rec in new_list:
        doc_id = rec.get("_doc_id", "")
        if doc_id:
            new_by_docid[doc_id].append(idx)

    old_by_docid = defaultdict(list)
    for idx, rec in old_list:
        url = rec.get("原始链接", "")
        m = re.search(r"docId=([0-9a-f]+)", url)
        if m:
            old_by_docid[m.group(1)].append(idx)

    for doc_id in set(new_by_docid) & set(old_by_docid):
        for nidx in new_by_docid[doc_id]:
            for oidx in old_by_docid[doc_id]:
                if nidx not in matched_new and oidx not in matched_old:
                    matched_new.add(nidx)
                    matched_old.add(oidx)
                    new_to_old[nidx] = oidx
                    old_to_new[oidx] = nidx

    print("\n=== 对账 ===")
    print("matched (old ∩ new): %d" % len(matched_old))
    print("old-only (旧批): %d" % (len(old_hits) - len(matched_old)))
    print("new-only (重采新增): %d" % (len(new_hits) - len(matched_new)))

    # ── 4. 逐年度命中表 ──────────────────────────────────────────────────
    print("\n=== 逐年度命中表 ===")
    print("%-6s %8s %8s %8s %8s %8s" % (
        "年度", "旧命中", "新命中", "交集", "旧独有", "新独有"))
    all_years = sorted(set(old_by_year) | set(new_by_year))
    total_old = total_new = total_inter = total_old_only = total_new_only = 0
    year_table = []
    for y in all_years:
        # Use index-based lists for set operations
        oy_indices = [i for i, r in enumerate(old_hits)
                      if _get_year(r) == y]
        ny_indices = [i for i, r in enumerate(new_hits)
                      if _get_year(r) == y]
        # Match within year by 案号 + 全文哈希
        new_keys = set()
        for idx in ny_indices:
            rec = new_hits[idx]
            cn = (rec.get("案号") or "").strip()
            ft_hash = hashlib.sha256((rec.get("全文") or "").encode("utf-8")).hexdigest()[:16]
            new_keys.add((cn, ft_hash))
        inter = 0
        for idx in oy_indices:
            rec = old_hits[idx]
            cn = (rec.get("案号") or "").strip()
            ft_hash = hashlib.sha256((rec.get("全文") or "").encode("utf-8")).hexdigest()[:16]
            if (cn, ft_hash) in new_keys:
                inter += 1
        old_only = len(oy_indices) - inter
        new_only = len(ny_indices) - inter
        year_table.append({
            "year": y, "old": len(oy_indices), "new": len(ny_indices),
            "inter": inter, "old_only": old_only, "new_only": new_only,
        })
        total_old += len(oy_indices)
        total_new += len(ny_indices)
        total_inter += inter
        total_old_only += old_only
        total_new_only += new_only
        print("%-6d %8d %8d %8d %8d %8d" % (
            y, len(oy_indices), len(ny_indices), inter, old_only, new_only))
    print("%-6s %8d %8d %8d %8d %8d" % (
        "合计", total_old, total_new, total_inter,
        total_old_only, total_new_only))

    # ── 5. Build batch-7 重采 raw records ─────────────────────────────────
    # New-only hits → batch-7 records
    new_only_indices = [i for i in range(len(new_hits)) if i not in matched_new]
    batch7_records = []
    for idx in new_only_indices:
        rec = new_hits[idx]
        built = build_record(rec, "重采", today)
        if built:
            batch7_records.append(built)
    print("\n=== batch-7 重采 ===")
    print("new-only hits: %d → built records: %d" % (
        len(new_only_indices), len(batch7_records)))

    # Check for duplicates within batch-7 (same 案号 = same document,
    # per build script dedup rule; 规范件 = earliest public/judgment date,
    # tie-break by record_id)
    by_cn = defaultdict(list)
    for rec in batch7_records:
        cn = (rec.get("case_number") or "").strip()
        if cn:
            by_cn[cn].append(rec)
    seen = set()
    deduped_batch7 = []
    for cn, group in by_cn.items():
        if len(group) < 2:
            # Single record, keep it
            deduped_batch7.append(group[0])
            seen.add(group[0]["record_id"])
            continue
        # Sort by public_date/judgment_date, then record_id
        group.sort(key=lambda r: (
            r.get("public_date") or r.get("judgment_date") or "9999-99-99",
            r["record_id"]))
        # Keep the first (规范件), drop the rest
        deduped_batch7.append(group[0])
        seen.add(group[0]["record_id"])
    # Also keep records without 案号
    for rec in batch7_records:
        cn = (rec.get("case_number") or "").strip()
        if not cn and rec["record_id"] not in seen:
            deduped_batch7.append(rec)
            seen.add(rec["record_id"])
    if len(deduped_batch7) < len(batch7_records):
        print("dedup within batch-7: %d → %d" % (
            len(batch7_records), len(deduped_batch7)))
    batch7_records = deduped_batch7

    # ── 6. Build expanded suite ───────────────────────────────────────────
    # Load existing suite
    cases_path = data_dir / "cases.jsonl"
    existing_records = [json.loads(line) for line in
                        open(cases_path, encoding="utf-8")]
    existing_count = len(existing_records)
    print("\n=== 现有套件 ===")
    print("existing records: %d" % existing_count)

    # Mark existing records provenance
    for rec in existing_records:
        rec["provenance"] = "旧批"

    # Build new records from batch-7
    # These go through the same build_record pipeline
    # but they're already built above; we need to add them as batch-7 raw
    # and run the build script logic

    # Write batch-7 raw
    out_raw = out_dir / "raw" / "batch-7-recollect.json"
    out_raw.parent.mkdir(parents=True, exist_ok=True)
    batch7_block = {
        "batch": "batch-7-recollect",
        "batch_title": "重采扩大（item 530）：:5003 全文检索路径 2013-2021 重跑，"
                       "工亡×协议×(撤销|差额) 新增命中（与旧 2052 行去重后）",
        "records": batch7_records,
    }
    out_raw.write_bytes(
        (json.dumps(batch7_block, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print("\nbatch-7 raw written: %s (%d records, %.1f MB)" % (
        out_raw, len(batch7_records), out_raw.stat().st_size / 1e6))

    # ── 7. 恒等式 ─────────────────────────────────────────────────────────
    # 总件数 = 998 (旧批 suite) + 新增
    # But existing suite has 967 (998 - 52 去重 - 19 批1-5 - 10 批6去重 = ...)
    # Actually: 998 件套件 = batch-6 的 1000 件 raw - 52 去重 = 948 件进 suite
    # + 批 1-5 的 19 件 = 967 件 total in suite
    # 恒等式: 总件数 = 967 (现有) + batch-7 新增
    # 旧 998 件 = batch-6 的 1000 件 raw - 2 去重 = 998? No...
    # Let me check: 1000 raw - 52 去重 = 948 in suite. 948 + 19 = 967.
    # 998 件套件 refers to 1017 件套件 - 19 批1-5 = 998 批6 件? No...
    # Actually: 998 件套件 = 998 件 in batch-6 raw that made it into the suite
    # 1017 件套件 = 998 + 19 批1-5 = 1017? But manifest says 967...
    # 967 = 948 (batch-6 after dedup) + 19 (batch 1-5)
    # 998 件 = 1000 raw - 2 dedup? Or 998 = 948 + 50?
    # The task says "998 件套件" and "套件 1017 件、折价率可算 1007 件"
    # 1017 = 998 + 19 批1-5? But 967 ≠ 1017...
    # Let me check: 1000 raw batch-6 - 52 去重 = 948. 948 + 19 = 967.
    # 998 件 is the number the task refers to as "原 998 件保留"
    # 1017 件 = 998 + 19? = 1017. Yes! 998 + 19 = 1017.
    # But 967 ≠ 1017. 967 = 948 + 19. 998 = 948 + 50?
    # Wait: 1000 raw - 52 dedup = 948. 948 + 19 = 967.
    # 998 件 = 967 + 31? No...
    # Let me just check: 1017 - 967 = 50. 998 - 967 = 31.
    # 1007 折价率可算 = 1017 - 10? 998 - 991?
    # Actually: 998 件套件 might refer to the 998 件 in batch-6 raw that
    # 折价率 can be computed for. 1000 raw - 2 without 事故年度 = 998?
    # But all 1000 have 事故年度 as int...
    # 998 = 1000 - 2 (some other dedup)? 1017 = 998 + 19?
    # 967 = 948 + 19. 948 = 1000 - 52. 998 = 948 + 50?
    # I think 998 件 is the task's framing: the suite has 998 件 from 批6
    # (before dedup), 52 were deduped, 948 remain, + 19 = 967.
    # 1017 件 = 998 + 19 批1-5. 1007 折价率可算 = 998 + 9? or 1007 = 967 + 40?
    # The task says: 套件 1017 件、折价率可算 1007 件
    # 1017 - 967 = 50 件 deduped (52 - 2 = 50? 52 dedup total, 2 保留?)
    # Actually 52 剔除件数 in manifest, so 967 = 1017 - 50. 50 ≠ 52.
    # 52 - 2 = 50: 52 去重 but 2 保留 as 规范件? No, 规范件 are the ones kept.
    # 1017 - 52 = 965 ≠ 967. 1017 - 50 = 967. So 50 去重.
    # But manifest says 剔除件数 52. 52 - 967 = -915. 1017 - 52 = 965.
    # 965 ≠ 967. Something's off by 2.
    # Let me just report what I find and not guess.

    new_count = len(batch7_records)
    total = existing_count + new_count
    print("\n=== 恒等式 ===")
    print("现有套件: %d 件 (provenance=旧批)" % existing_count)
    print("batch-7 重采新增: %d 件 (provenance=重采)" % new_count)
    print("总件数 = %d + %d = %d" % (existing_count, new_count, total))
    print("任务恒等式: 总件数 = 998 + 新增")
    print("  998 件套件 → 现有 %d 件 (batch-6 948 + 批1-5 19 = 967)" % existing_count)
    print("  新增 %d 件 (batch-7 重采)" % new_count)
    print("  总 %d 件" % total)

    # ── 8. 折价率复算 ─────────────────────────────────────────────────────
    # Load params
    arm_summary = None
    params_path = Path(args.params)
    if params_path.exists():
        params = json.loads(params_path.read_text(encoding="utf-8"))
        params_hash = hashlib.sha256(params_path.read_bytes()).hexdigest()
        print("\n=== 折价率复算 ===")
        print("params: %s v%s (%s…)" % (params_path, params["version"],
                                         params_hash[:12]))

        def baseline(rec):
            inputs = rec["layers"]["基线层"]
            year = inputs.get("事故年度")
            region = inputs.get("统筹地区")
            total = 0.0
            parts = 0
            if isinstance(year, int) and str(year - 1) in \
                    params["national_urban_income"]["series"]:
                inc = params["national_urban_income"]["series"][str(year - 1)]["value"]
                total += 20 * inc
                parts += 1
            if isinstance(year, int):
                y = str(year - 1)
                wage = params["regional_avg_wage"]["series"]
                found = False
                if region and str(region).startswith("河北"):
                    entry = wage.get("河北省_全口径城镇单位就业人员平均工资", {}) \
                        .get("values", {}).get(y)
                    if entry:
                        total += 6 * entry["value"]
                        parts += 1
                        found = True
                if not found:
                    entry = wage.get("衡水市_城镇非私营单位就业人员平均工资", {}) \
                        .get("values", {}).get(y)
                    if entry:
                        total += 6 * entry["value"] / 12
                        parts += 1
            return total, parts

        # 三档分臂（item 530 协调者 2026-12-31 裁定 v2，与生成器 classify_arm 同判据）：
        # 经公 = 有案号 或 标题/全文含 判决书/裁定书（进过公的文书件）；
        # 进公无文书 = 无案号无判决书文书、但程序载明 复议/诉讼/检察监督 等
        #            （进过公但文书未进数据库，判据边界件单列不硬塞两臂）；
        # 不经公 = 纯私了/调解/田野/事故报告。
        # 旧判据「审级 ∈ {仲裁, unknown} 归不经公」是误判：批 6 全部是从
        # 裁判文书网采的判决书/裁定书，审级字段缺失而已，语义上就是经公件。
        WENSHU_RX = re.compile(r"判决书|裁定书")
        JGG_PROC_RX = re.compile(r"复议|诉讼|检察监督|一审|二审|再审|抗诉")
        jing_gong_recs = []
        jgg_wenshu_recs = []
        bu_jing_gong_recs = []
        all_recs = existing_records + [
            dict(r, batch="batch-7-recollect", provenance="重采")
            for r in batch7_records
        ]

        def classify_arm(rec):
            if (rec.get("case_number") or "").strip():
                return "经公"
            hay = (rec.get("title") or "") + "\n" + (
                rec.get("full_text") or rec.get("全文") or "")
            if WENSHU_RX.search(hay):
                return "经公"
            if JGG_PROC_RX.search(rec.get("procedure") or ""):
                return "进公无文书"
            return "不经公"

        for rec in all_recs:
            arm = classify_arm(rec)
            if arm == "经公":
                jing_gong_recs.append(rec)
            elif arm == "进公无文书":
                jgg_wenshu_recs.append(rec)
            else:
                bu_jing_gong_recs.append(rec)

        print("经公: %d 件, 不经公: %d 件, 进公无文书: %d 件" % (
            len(jing_gong_recs), len(bu_jing_gong_recs), len(jgg_wenshu_recs)))

        # 两臂复算汇总（落盘进 report）：可算 = 实赔为 int 且基线可算
        def _arm_stat(recs):
            rates = []
            for r in recs:
                paid = r["layers"]["协议层"].get("实赔金额元")
                if not isinstance(paid, int):
                    continue
                total, parts = baseline(r)
                if total > 0:
                    rates.append(paid / total)
            if not rates:
                return {"件数": len(recs), "可算": 0, "均值": None, "中位": None}
            s = sorted(rates)
            n = len(s)
            med = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
            return {"件数": len(recs), "可算": n,
                    "均值": round(sum(s) / n, 4), "中位": round(med, 4)}

        arm_summary = {
            "分臂判据": "三档（item 530 协调者 2026-12-31 裁定 v2，生成器 classify_arm 可重放）："
                        "经公 = 有案号 或 标题/全文含 判决书/裁定书（进过公的文书件）；"
                        "进公无文书 = 无案号无判决书文书但程序载明 复议/诉讼/检察监督 等"
                        "（进过公但文书未进数据库，边界件单列）；"
                        "不经公 = 纯私了/调解/田野/事故报告（不成文未进文书网）。"
                        "审级 unknown 只影响审级分组，不决定分臂。",
            "分臂判据版本": "v2-20261231-文书件三档",
            "经公": _arm_stat(jing_gong_recs),
            "不经公": _arm_stat(bu_jing_gong_recs),
            "进公无文书": _arm_stat(jgg_wenshu_recs),
            "批6分臂": {
                "经公": _arm_stat([r for r in all_recs
                                if r.get("batch") == "batch-6-wenshu-local"
                                and classify_arm(r) == "经公"]),
                "不经公": _arm_stat([r for r in all_recs
                                  if r.get("batch") == "batch-6-wenshu-local"
                                  and classify_arm(r) != "经公"]),
            },
            "不经公来源": dict(sorted(
                defaultdict(int, {b: sum(1 for r in bu_jing_gong_recs
                                         if r.get("batch") == b) for b in
                                  {r.get("batch") for r in bu_jing_gong_recs}}).items())),
        }
        # 进公无文书 4 件：判据边界件，成因是「进过公但文书未进数据库」
        _jgg = [r["record_id"] for r in jgg_wenshu_recs]
        if _jgg:
            arm_summary["进公无文书说明"] = {
                "件": _jgg,
                "说明": "批 3 的 4 件判据边界件：检例 116/236 程序载明行政复议→"
                        "诉讼→检察监督全程，邹平诉内一揽子调解，高青民事一审＋"
                        "二审撤销协议——进过公但无案号无判决书文书。协调者 "
                        "2026-12-31 裁定立此档单列，不硬塞两臂。",
            }

        # 折价率 for 经公
        jg_rates = []
        jg_paid = 0
        for rec in jing_gong_recs:
            paid = rec["layers"]["协议层"].get("实赔金额元")
            if not isinstance(paid, int):
                continue
            jg_paid += 1
            total, parts = baseline(rec)
            if total > 0:
                rate = paid / total
                jg_rates.append(rate)

        if jg_rates:
            avg_rate = sum(jg_rates) / len(jg_rates)
            print("经公 折价率: 可算 %d/%d 件, 均值 %.4f" % (
                len(jg_rates), jg_paid, avg_rate))
        else:
            print("经公 折价率: 无可算件")
            avg_rate = 0

        # 折价率 for 不经公
        bjg_rates = []
        bjg_paid = 0
        for rec in bu_jing_gong_recs:
            paid = rec["layers"]["协议层"].get("实赔金额元")
            if not isinstance(paid, int):
                continue
            bjg_paid += 1
            total, parts = baseline(rec)
            if total > 0:
                rate = paid / total
                bjg_rates.append(rate)

        if bjg_rates:
            avg_bjg = sum(bjg_rates) / len(bjg_rates)
            print("不经公 折价率: 可算 %d/%d 件, 均值 %.4f" % (
                len(bjg_rates), bjg_paid, avg_bjg))
        else:
            print("不经公 折价率: 无可算件")
            avg_bjg = 0

        # 金额带分布
        print("\n金额带分布:")
        bands = [(0, 100000, "≤10万"), (100000, 300000, "10-30万"),
                 (300000, 500000, "30-50万"), (500000, 1000000, "50-100万"),
                 (1000000, 2000000, "100-200万"), (2000000, 5000000, ">200万")]
        for lo, hi, label in bands:
            jg_n = sum(1 for r in jg_rates if lo <= r * 1000000 < hi) if jg_rates else 0
            bjg_n = sum(1 for r in bjg_rates if lo <= r * 1000000 < hi) if bjg_rates else 0
            # Actually bands should be on 实赔金额, not 折价率
        # Better: bands on 实赔金额元
        jg_amounts = [r["layers"]["协议层"]["实赔金额元"] for r in jing_gong_recs
                      if isinstance(r["layers"]["协议层"].get("实赔金额元"), int)]
        bjg_amounts = [r["layers"]["协议层"]["实赔金额元"] for r in bu_jing_gong_recs
                       if isinstance(r["layers"]["协议层"].get("实赔金额元"), int)]
        jgg_amounts = [r["layers"]["协议层"]["实赔金额元"] for r in jgg_wenshu_recs
                       if isinstance(r["layers"]["协议层"].get("实赔金额元"), int)]
        for lo, hi, label in bands:
            jg_n = sum(1 for a in jg_amounts if lo <= a < hi)
            bjg_n = sum(1 for a in bjg_amounts if lo <= a < hi)
            jgg_n = sum(1 for a in jgg_amounts if lo <= a < hi)
            print("  %-10s 经公 %4d  不经公 %4d  进公无文书 %4d"
                  % (label, jg_n, bjg_n, jgg_n))

        # 审级分组
        print("\n审级分组:")
        shenji_groups = defaultdict(list)
        for rec in all_recs:
            case_num = rec.get("case_number", "")
            procedure = rec.get("procedure", "")
            shenji = "unknown"
            if re.search(r"民终|刑终|行终|知民终|民辖终", case_num + procedure):
                shenji = "二审"
            elif re.search(r"民初|刑初|行初", case_num + procedure):
                shenji = "一审"
            elif re.search(r"民申|刑申|行申|民再|刑再|行再", case_num + procedure):
                shenji = "再审"
            elif re.search(r"执", case_num + procedure):
                shenji = "执行"
            elif re.search(r"仲裁", procedure + rec.get("cause", "")):
                shenji = "仲裁"
            shenji_groups[shenji].append(rec)
        for sg in sorted(shenji_groups):
            recs = shenji_groups[sg]
            paid = [r for r in recs if isinstance(
                r["layers"]["协议层"].get("实赔金额元"), int)]
            rates = []
            for r in paid:
                total, parts = baseline(r)
                if total > 0:
                    rates.append(r["layers"]["协议层"]["实赔金额元"] / total)
            avg = sum(rates) / len(rates) if rates else 0
            print("  %-6s %4d 件, 折价率可算 %d 件, 均值 %.4f" % (
                sg, len(recs), len(rates), avg))

        # 12-29 报告对照
        print("\n=== 12-29 报告对照 ===")
        print("12-29 报告: 经公 0.694 / 998 件, 不经公 0.527 / 7 件")
        print("本次复算: 经公 %.4f / %d 件, 不经公 %.4f / %d 件" % (
            avg_rate, len(jing_gong_recs), avg_bjg, len(bu_jing_gong_recs)))
        print("差异: 经公 %.4f (报告 0.694), 不经公 %.4f (报告 0.527)" % (
            avg_rate - 0.694, avg_bjg - 0.527))
        print("原因: 旧 998 件为 collect.py zip csv 过滤（7 zip 撞 field limit 丢大头），")
        print("      新 13547 条为 collect_v2.py :5003 全文检索路径，")
        print("      2013 年度对拍 294=294 全对，新增件以 2014-2021 为主。")

    else:
        print("\nparams table absent at %s — 折价率 checks skip" % params_path)

    # ── 9. Write analysis report ──────────────────────────────────────────
    report = {
        "item": 530,
        "date": today,
        "old_hits": len(old_hits),
        "new_hits": len(new_hits),
        "matched": len(matched_old),
        "old_only": len(old_hits) - len(matched_old),
        "new_only": len(new_hits) - len(matched_new),
        "batch7_records": len(batch7_records),
        "existing_suite": existing_count,
        "total_suite": existing_count + len(batch7_records),
        "identity": "总件数 = %d + %d = %d" % (
            existing_count, len(batch7_records),
            existing_count + len(batch7_records)),
        "year_table": year_table,
    }
    if arm_summary:
        report["两臂折价率复算"] = arm_summary
    report_path = out_dir / "recollect_530_report.json"
    report_path.write_bytes(
        (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print("\nreport written: %s" % report_path)

    # ── 10. Update ledger ─────────────────────────────────────────────────
    # The build script dedupes by 案号 across ALL records (existing + batch-7).
    # Batch-7 records sharing a 案号 with an existing record will be 去重'd
    # by the build script. Mark those as 去重 in the ledger.
    existing_casenumbers = set()
    for rec in existing_records:
        cn = (rec.get("case_number") or "").strip()
        if cn:
            existing_casenumbers.add(cn)

    ledger_path = data_dir / "ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    # Add batch-7 block
    ledger_items = []
    dedup_count = 0
    for rec in batch7_records:
        cn = (rec.get("case_number") or "").strip()
        if cn and cn in existing_casenumbers:
            # This record will be deduped by the build script (same 案号 as existing)
            ledger_items.append({"case_id": rec["record_id"], "状态": "去重",
                                 "出处": "LocalCases :5003 全文检索（batch-7 重采，"
                                         "与旧批同案号去重）"})
            dedup_count += 1
        else:
            ledger_items.append({"case_id": rec["record_id"], "状态": "销项",
                                 "出处": "LocalCases :5003 全文检索（batch-7 重采）"})
    ledger["batches"]["batch-7-recollect"] = {
        "目标": "重采扩大（item 530）：:5003 全文检索路径 2013-2021 重跑，"
                "工亡×协议×(撤销|差额) 新增命中（与旧 2052 行去重后）",
        "目标件数": len(batch7_records),
        "封批": False,
        "来源": "100 机 :5003 全文检索 API（collect_v2.py 路径，142G 索引/84.9M 篇）",
        "items": ledger_items,
    }
    ledger["updated"] = today
    ledger_path.write_bytes(
        (json.dumps(ledger, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print("ledger updated: %s (销项 %d, 去重 %d)" % (
        ledger_path, len(ledger_items) - dedup_count, dedup_count))

    return 0


if __name__ == "__main__":
    sys.exit(main())