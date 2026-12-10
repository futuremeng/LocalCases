#!/usr/bin/env python3
"""Build the liang-jiecai-incident dataset — a fourth bundled dataset, and the
first one that is not a domestic judicial document.

    python3 tools/build_liang_jiecai_incident.py
    python3 tools/check_dataset.py --dir data/liang-jiecai-incident
    python3 tools/check_dataset.py --dir local_data/liang-jiecai-incident

The case: 梁杰财 (Jie Cai Liang), 42, Brooklyn, 2026-11-25 subway assault, died
2026-12-04. No Chinese court ever filed it and no US opinion is published in
Chinese, so unlike the three official corpora there is no 文书 to cite — every
fact here was assembled from six Chinese media reports, cross-checked against
each other on 2026-12-10 (ledger: the bot-3 fact file). The dataset records
what the sources say, per fact, and where two sources disagree it keeps both
claims side by side instead of picking one.

Two halves, one ledger. `data/liang-jiecai-incident` ships the case as the
prosecution and the hearing see it — timeline, four suspects, charges, three
documented conflict points, the family's statement. `local_data/liang-jiecai-incident`
is a superset: the same 17 records plus four background records whose material
is public at its source but lies outside the case facts (the victim's family
situation, the family's lawyer, two social-media reactions). What holds a
record back from publication is stated in its manifest notes, per record.

The five fact states (OpenCourt's idea, this project's own format):

* 多源一致 — at least two sources, no disagreement;
* 单源确认 — one source, nothing to corroborate it;
* 多源冲突 — two or more claims coexist; the dataset records the conflict and
  does not resolve it (`resolved: false`);
* 转述待核 — a claim the source itself flags as 据/称, hearsay not yet verified;
* 缺失 — the sources say nothing, and the column or section stays absent.

Every byte written here is LF: the manifest hashes bytes, `.gitattributes`
pins the tree to eol=lf, and a CRLF generator once broke both official corpora.
"""

import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

# The 15 stored columns, in convert.rs' COLUMNS order. check_dataset.py reads
# this same list out of convert.rs; the generator must write it exactly.
CSV_COLUMNS = [
    "原始链接", "案号", "案件名称", "法院", "所属地区", "案件类型",
    "案件类型编码", "来源", "审理程序", "裁判日期", "公开日期", "当事人",
    "案由", "法律依据", "全文",
]

COLLECTED_AT = "2026-12-10"
INCIDENT_ID = "liang-jiecai-brooklyn-2026"

# The six source articles, titles and timestamps fetched and verified on
# 2026-12-10 (a seventh source, the 百度百科 entries 「梁杰财」「梁杰财被殴杀案」
# created 2026-12, was cross-checked for corroboration but archives no URL of
# its own, so it backs no record and is listed in the manifest instead).
SOURCES = {
    "qq": {
        "outlet": "腾讯新闻/红星新闻",
        "published": "2026-12-05 08:40:53 +0800",
        "publish_date": "2026-12-05",
        "url": "https://news.qq.com/rain/a/20261205A05BWC00",
        "title": "华人厨师梁杰财纽约地铁被殴打并踩气管，已宣告身亡；中国家中有一名幼子；"
                 "两黑人少年将被控谋杀，检察官称犯罪“悲惨、卑劣且骇人听闻”",
    },
    "ifeng-news": {
        "outlet": "凤凰网",
        "published": "2026-12-09 12:36:43 +0800",
        "publish_date": "2026-12-09",
        "url": "https://news.ifeng.com/c/8yiGbtDGzni",
        "title": "梁杰财遇害案开庭，涉案3人案发当晚均通宵不归，15岁女子系17岁男子女朋友",
    },
    "ifeng-original": {
        "outlet": "凤凰网原创",
        "published": "2026-12-09 20:46:41 +0800",
        "publish_date": "2026-12-09",
        "url": "https://original.ifeng.com/c/8yisWN02Ruk",
        "title": "中国厨师梁杰财纽约地铁遇袭身亡：返乡前9天倒在站台，三名未成年人被控",
    },
    "sina": {
        "outlet": "新浪财经",
        "published": "2026-12-09 09:46:05 +0800",
        "publish_date": "2026-12-09",
        "url": "https://finance.sina.com.cn/wm/2026-12-09/doc-inkcnwnu5651575.shtml",
        "title": "梁杰财遇袭身亡案非裔未成年嫌犯出庭，15岁女嫌疑人进入法庭时面带微笑"
                 "毫无悔意，并向旁听席上的家人挥手",
    },
    "jiemian": {
        "outlet": "界面新闻",
        "published": "2026-12-08 09:59 +0800",
        "publish_date": "2026-12-08",
        "url": "https://www.jiemian.com/article/15418918.html",
        "title": "被控谋杀罪，涉嫌杀害梁杰财的未成年人是谁",
    },
    "163": {
        "outlet": "网易新闻",
        "published": "2026-12-09 10:39:33 +0800",
        "publish_date": "2026-12-09",
        "url": "https://www.163.com/news/article/LDMV3LE40001899O.html",
        "title": "梁杰财案两未成年嫌犯出庭画面曝光：一人微笑挥手，一人仍在玩手机",
    },
}

# The fixed columns every record shares; per-record fields go in the ledger.
# 案号, 裁判日期 and 法律依据 are empty on every record, by design: no 文书案号
# is published for a New York juvenile case, no verdict has been handed down
# as of 2026-12-10, and no source quotes a statute. 所属地区 holds one value
# for every record and is kept anyway: it is what marks this overseas case when
# it is imported beside the three domestic corpora.
FIXED = {
    "case_number": "",
    "judgment_date": "",
    "legal_basis": "",
    "case_group": "刑事事件",
    "case_type_code": "4",
    "region": "美国纽约州布鲁克林",
}

# The ledger. `primary` is the source whose article backs the record and owns
# its 原始链接; `corroborate` lists further sources for the 事实记录 section.
# `claims` is non-empty only for 冲突点 records, where the disagreement is the
# fact being recorded. Sections absent from a record are 缺失 by design.
RECORDS = [
    # ---- 时间线 -------------------------------------------------------------
    {
        "record_id": "lji-tl-01",
        "record_kind": "时间线",
        "record_date": "2026-11-25",
        "title": "梁杰财案·2026-11-25 约21:30 下班途中遭挑衅、帽子被挑落",
        "primary": "ifeng-original",
        "corroborate": [],
        "court": "",
        "procedure": "",
        "parties": "梁杰财",
        "cause": "",
        "sections": {
            "事实记录": "2026-11-25 约 21:30，梁杰财结束厨师工作，前往表亲住处途中，"
                        "被一群少年挑衅、帽子被挑落；他简单抵挡，试图脱身。",
        },
        "fact_states": {"事实记录": "单源确认"},
    },
    {
        "record_id": "lji-tl-02",
        "record_kind": "时间线",
        "record_date": "2026-11-25",
        "title": "梁杰财案·2026-11-25 尾随进入地铁，Fort Hamilton Parkway 站站台围殴",
        "primary": "qq",
        "corroborate": ["ifeng-original"],
        "court": "",
        "procedure": "",
        "parties": "梁杰财",
        "cause": "",
        "sections": {
            "事实记录": "少年们尾随梁杰财进入地铁，至 Fort Hamilton Parkway 站（D 线）"
                        "站台将其围殴：拳打脚踢，打倒在地的水泥地面，重击头部；"
                        "失去意识后施暴未停。",
            "冲突与存疑": "嫌疑人人数表述有前后两说：腾讯/红星早期报道以「两黑人少年」"
                          "为主嫌叙事，后续梳理为 4 人涉案（12、13、15、17 岁），"
                          "见冲突记录 lji-cf-02。",
        },
        "fact_states": {"事实记录": "多源一致", "冲突与存疑": "多源冲突"},
    },
    {
        "record_id": "lji-tl-03",
        "record_kind": "时间线",
        "record_date": "2026-11-25",
        "title": "梁杰财案·2026-11-25 送医 Maimonides Medical Center，9 天未恢复意识",
        "primary": "qq",
        "corroborate": ["ifeng-original"],
        "court": "",
        "procedure": "",
        "parties": "梁杰财",
        "cause": "",
        "sections": {
            "事实记录": "梁杰财送医 Maimonides Medical Center：颅骨骨折、颅内出血、"
                        "全身瘫痪、呼吸机维持，9 天未恢复意识。",
        },
        "fact_states": {"事实记录": "多源一致"},
    },
    {
        "record_id": "lji-tl-04",
        "record_kind": "时间线",
        "record_date": "2026-12-04",
        "title": "梁杰财案·2026-12-04 12:29 宣告不治；法医裁定他杀",
        "primary": "qq",
        "corroborate": ["ifeng-original", "sina"],
        "court": "",
        "procedure": "",
        "parties": "梁杰财",
        "cause": "",
        "sections": {
            "事实记录": "2026-12-04 12:29 宣告不治。法医办公室裁定：死于头部钝力伤"
                        "并发症，性质为他杀。该死因裁定与「致命一击」的两说并存"
                        "（见 lji-cf-01）均相容。",
        },
        "fact_states": {"事实记录": "多源一致"},
    },
    {
        "record_id": "lji-tl-05",
        "record_kind": "时间线",
        "record_date": "2026-12-04",
        "title": "梁杰财案·2026-12-04 布鲁克林地检华文记者会",
        "primary": "qq",
        "corroborate": [],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "事实记录": "2026-12-04，布鲁克林地区检察官 Eric Gonzalez 出席华文媒体"
                        "记者会，称犯罪「悲惨、卑劣且骇人听闻」。",
        },
        "fact_states": {"事实记录": "单源确认"},
    },
    {
        "record_id": "lji-tl-06",
        "record_kind": "时间线",
        "record_date": "2026-12-06",
        "title": "梁杰财案·2026-12-06 中国驻纽约总领事馆表态",
        "primary": "ifeng-original",
        "corroborate": [],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "事实记录": "2026-12-06，中国驻纽约总领事馆表态：谴责此次袭击，向家属"
                        "慰问，望依法公正处理。",
        },
        "fact_states": {"事实记录": "单源确认"},
    },
    {
        "record_id": "lji-tl-07",
        "record_kind": "时间线",
        "record_date": "2026-12-07",
        "title": "梁杰财案·2026-12-07 两名未成年嫌疑人指控升级为谋杀罪；外交部表态",
        "primary": "sina",
        "corroborate": ["163", "jiemian"],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "谋杀（指控升级）",
        "sections": {
            "事实记录": "2026-12-07，两名未成年嫌疑人（13 岁男、15 岁女）的指控由轻罪"
                        "升级为谋杀罪。同日外交部发言人毛宁在例行记者会表态：望依法"
                        "公正处理，防止歧视性暴力。",
            "程序与指控": "升级后罪名：谋杀罪（13 岁男嫌疑人、15 岁女嫌疑人）。",
        },
        "fact_states": {"事实记录": "多源一致", "程序与指控": "多源一致"},
    },
    {
        "record_id": "lji-tl-08",
        "record_kind": "时间线",
        "record_date": "2026-12-07",
        "title": "梁杰财案·2026-12-07 晚 国王县家庭法院听证",
        "primary": "ifeng-news",
        "corroborate": ["sina", "163"],
        "court": "纽约州国王县家庭法院",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "事实记录": "2026-12-07 晚，布鲁克林国王县家庭法院就 13 岁男嫌疑人与 15 岁"
                        "女嫌疑人（Gaddist 女友，报道未具名）举行听证，旁听席满员。"
                        "15 岁女嫌疑人进入法庭时面带微笑，向旁听席上的家人挥手；"
                        "13 岁男嫌疑人家属未到场，其兄电话连线；另一未成年人仍在"
                        "玩手机。",
        },
        "fact_states": {"事实记录": "多源一致"},
    },
    {
        "record_id": "lji-tl-09",
        "record_kind": "时间线",
        "record_date": "2026-12-07",
        "title": "梁杰财案·2026-12-07 法官 Craig S. Walker「只是指控」表态引发请愿",
        "primary": "163",
        "corroborate": [],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "事实记录": "庭审后，非裔法官 Craig S. Walker 在庭上宽慰 17 岁嫌犯、称"
                        "「这些只是指控」，引发华社请愿，要求调查该法官。报道未指明"
                        "该表态发生的法庭；17 岁嫌犯的案由在州高等法院青少年法庭审理，"
                        "故本记录 法院 留空。",
        },
        "fact_states": {"事实记录": "单源确认"},
    },
    # ---- 嫌疑人 -------------------------------------------------------------
    {
        "record_id": "lji-sus-01",
        "record_kind": "嫌疑人",
        "record_date": "2026-11-25",
        "title": "梁杰财案·嫌疑人 Naizaya Gaddist（17 岁，主嫌）",
        "primary": "jiemian",
        "corroborate": ["sina", "ifeng-news"],
        "court": "纽约州高等法院青少年法庭（国王县）",
        "procedure": "刑事起诉",
        "parties": "Naizaya Gaddist",
        "cause": "谋杀未遂；持械意图致重伤攻击",
        "sections": {
            "事实记录": "Naizaya Gaddist，17 岁，主嫌：被正式起诉谋杀未遂、持械意图"
                        "致重伤攻击等重罪。2026-12-02 首次出庭拒不认罪，还押少年拘留"
                        "设施。受害人亡故后检方 seek 升级二级谋杀。案由在州高等"
                        "法院青少年法庭审理，检方反对移交家庭法院。",
            "程序与指控": "谋杀未遂、持械意图致重伤攻击（正式起诉罪名）；二级谋杀"
                          "（检方于身亡后 seek 升级，截至 2026-12-10 待法院裁定）。",
            "冲突与存疑": "罪名是否升级为二级谋杀尚未裁定（转述待核）；其与 15 岁女"
                          "嫌疑人的关系及案发当晚行踪，各家报道一致。",
        },
        "fact_states": {"事实记录": "多源一致", "程序与指控": "多源一致",
                        "冲突与存疑": "转述待核"},
    },
    {
        "record_id": "lji-sus-02",
        "record_kind": "嫌疑人",
        "record_date": "2026-11-25",
        "title": "梁杰财案·嫌疑人 Christopher Rodriguez（12 岁）",
        "primary": "jiemian",
        "corroborate": ["qq"],
        "court": "纽约州国王县家庭法院",
        "procedure": "刑事起诉",
        "parties": "Christopher Rodriguez",
        "cause": "攻击致死（归属两说）",
        "sections": {
            "事实记录": "Christopher Rodriguez，12 岁：被指踩头与气管、下「致命一击」"
                        "（归属存两说，见下）；2026 年内已因重罪级攻击被捕约 6 次。"
                        "法律不允许其以成人身份受审，归家庭法院；拘禁上限或仅 18 个月"
                        "（代理律师语）。",
            "程序与指控": "归国王县家庭法院；拘禁上限或仅 18 个月（代理律师吴女士的"
                          "说法，转述待核）。",
            "冲突与存疑": "「致命一击」归属两说并存（见 lji-cf-01）：腾讯新闻转引纽约"
                          "邮报指 12 岁 Rodriguez 踩气管；界面新闻指 13 岁嫌疑人踩踏"
                          "面部与头部造成致命伤。",
        },
        "fact_states": {"事实记录": "多源冲突", "程序与指控": "转述待核",
                        "冲突与存疑": "多源冲突"},
    },
    {
        "record_id": "lji-sus-03",
        "record_kind": "嫌疑人",
        "record_date": "2026-11-25",
        "title": "梁杰财案·嫌疑人：13 岁男（未具名）",
        "primary": "jiemian",
        "corroborate": ["sina", "ifeng-news"],
        "court": "纽约州国王县家庭法院",
        "procedure": "刑事起诉",
        "parties": "",
        "cause": "谋杀",
        "sections": {
            "事实记录": "13 岁男嫌疑人：报道未具名。2026-12-07 指控升级为谋杀罪；"
                        "归家庭法院；拘禁上限或仅 18 个月（代理律师语）。听证时家属"
                        "未到场，其兄电话连线。",
            "程序与指控": "谋杀罪（2026-12-07 升级）；归国王县家庭法院。",
            "冲突与存疑": "界面新闻称其踩踏面部与头部造成致命伤，与腾讯转引纽约邮报"
                          "的 12 岁踩气管说并存（见 lji-cf-01）。",
        },
        "fact_states": {"事实记录": "多源一致", "程序与指控": "多源一致",
                        "冲突与存疑": "多源冲突"},
    },
    {
        "record_id": "lji-sus-04",
        "record_kind": "嫌疑人",
        "record_date": "2026-11-25",
        "title": "梁杰财案·嫌疑人：15 岁女（未具名，Gaddist 女友）",
        "primary": "jiemian",
        "corroborate": ["ifeng-news", "sina"],
        "court": "纽约州国王县家庭法院",
        "procedure": "刑事起诉",
        "parties": "",
        "cause": "谋杀",
        "sections": {
            "事实记录": "15 岁女嫌疑人：报道未具名；Gaddist 的女友。2026-12-07 指控"
                        "升级为谋杀罪；归家庭法院/法律局处理。听证时进入法庭面带微笑，"
                        "向旁听席家人挥手。",
            "程序与指控": "谋杀罪（2026-12-07 升级）；归家庭法院/法律局处理。",
        },
        "fact_states": {"事实记录": "多源一致", "程序与指控": "多源一致"},
    },
    # ---- 冲突点 -------------------------------------------------------------
    {
        "record_id": "lji-cf-01",
        "record_kind": "冲突点",
        "record_date": COLLECTED_AT,
        "title": "梁杰财案·冲突点：谁下「致命一击」——12 岁踩气管 vs 13 岁踩踏头面部",
        "primary": "qq",
        "corroborate": ["jiemian"],
        "court": "",
        "procedure": "",
        "parties": "Christopher Rodriguez,13岁男嫌疑人（未具名）",
        "cause": "",
        "claims": [
            {"claim": "12 岁 Christopher Rodriguez 踩头与气管，下「致命一击」",
             "attributed_to": "纽约邮报（经腾讯新闻/红星新闻转引）",
             "source": "qq", "state": "多源冲突"},
            {"claim": "13 岁嫌疑人踩踏面部与头部，造成致命伤",
             "attributed_to": "界面新闻",
             "source": "jiemian", "state": "多源冲突"},
        ],
        "resolved": False,
        "sections": {
            "事实记录": "「致命一击」归属存在两说：腾讯新闻/红星新闻（转引纽约邮报）"
                        "说 12 岁 Rodriguez 踩气管；界面新闻说 13 岁嫌疑人踩踏面部与"
                        "头部造成致命伤。两说并存，语料记录而不消解——法医裁定仅"
                        "「头部钝力伤并发症」，与两说均相容。原始链接为前说来源；"
                        "后说的文章地址见 claims 一节。",
        },
        "fact_states": {"事实记录": "多源冲突"},
    },
    {
        "record_id": "lji-cf-02",
        "record_kind": "冲突点",
        "record_date": COLLECTED_AT,
        "title": "梁杰财案·冲突点：嫌疑人人数——早期「两黑人少年」叙事 vs 实际 4 人",
        "primary": "qq",
        "corroborate": ["jiemian"],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "claims": [
            {"claim": "以「两黑人少年」为主嫌叙事（Gaddist 与 Rodriguez）",
             "attributed_to": "红星新闻/腾讯新闻早期报道（转引纽约邮报）",
             "source": "qq", "state": "多源冲突"},
            {"claim": "涉案共 4 人：12、13、15、17 岁各一",
             "attributed_to": "界面新闻身份梳理，凤凰网、新浪后续报道",
             "source": "jiemian", "state": "多源冲突"},
        ],
        "resolved": False,
        "sections": {
            "事实记录": "嫌疑人人数的表述有前后两说：早期报道以「两黑人少年」为主嫌"
                        "叙事，后续梳理为 4 人涉案（12、13、15、17 岁）。两说并存："
                        "早期报道并非错误，而是聚焦主嫌；4 人涉案是有据可依的完整"
                        "口径。语料两说并录。原始链接为前说来源；后说的文章地址见 "
                        "claims 一节。",
        },
        "fact_states": {"事实记录": "多源冲突"},
    },
    {
        "record_id": "lji-cf-03",
        "record_kind": "冲突点",
        "record_date": COLLECTED_AT,
        "title": "梁杰财案·冲突点：仇恨犯罪——「无依据」而非「不存在」",
        "primary": "jiemian",
        "corroborate": ["qq"],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "claims": [
            {"claim": "案发录音未见反华/种族侮辱言语，首次起诉未提仇恨犯罪控罪，"
                      "但搜证仍在进行",
             "attributed_to": "界面新闻、腾讯新闻（检方表述）",
             "source": "jiemian", "state": "多源一致"},
        ],
        "resolved": False,
        "sections": {
            "事实记录": "仇恨犯罪指控悬而未决：检方称案发录音未见反华/种族侮辱言语，"
                        "首次起诉未提仇恨犯罪控罪，但搜证仍在进行——「无依据」而非"
                        "「不存在」。各家报道就检方这一表述并无冲突，冲突的是结论："
                        "是否还会追加控罪。语料记录检方表述与搜证状态，不预判结论。",
        },
        "fact_states": {"事实记录": "多源一致"},
    },
    # ---- 表态 ---------------------------------------------------------------
    {
        "record_id": "lji-st-01",
        "record_kind": "表态",
        "record_date": COLLECTED_AT,
        "title": "梁杰财案·家属声明：签证安排赴美团聚、器官捐献、网络筹款超 500 万美元",
        "primary": "163",
        "corroborate": ["qq"],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "事实记录": "家属发表声明：感谢市长马姆达尼与总统特朗普促成签证安排，使"
                        "家人得以赴美团聚；家属宣布器官捐献；网络筹款超 500 万美元。"
                        "声明的确切日期报道未给出，本记录 record_date 记采集核对日。"
                        "家属构成等隐私细节见本地记录 lji-fam-01，不随本数据集发布。",
        },
        "fact_states": {"事实记录": "多源一致"},
    },
    # ---- 仅本地（背景，源上公开而案件事实之外） ------------------------------
    {
        "record_id": "lji-fam-01",
        "record_kind": "背景",
        "record_date": COLLECTED_AT,
        "local_only": True,
        "title": "梁杰财案·背景：受害人家庭情况（本地留存，不发布）",
        "primary": "ifeng-original",
        "corroborate": ["qq"],
        "court": "",
        "procedure": "",
        "parties": "梁杰财",
        "cause": "",
        "sections": {
            "背景": "梁杰财，42 岁，中国籍厨师，广东恩平人，在布鲁克林一家粤菜馆工作；"
                    "已婚，妻子患慢性病需长期照护，家有年迈母亲与一名 11–12 岁的儿子。"
                    "返乡计划：原定 2026-12-13 前后返乡，倒在站台距返乡 9 天。",
            "事实记录": "同上（背景记录以 背景 一节承载事实）。",
        },
        "fact_states": {"背景": "多源一致", "事实记录": "多源一致"},
    },
    {
        "record_id": "lji-ag-01",
        "record_kind": "背景",
        "record_date": COLLECTED_AT,
        "local_only": True,
        "title": "梁杰财案·背景：代理律师吴女士呼吁修法（本地留存，不发布）",
        "primary": "sina",
        "corroborate": ["ifeng-news"],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "背景": "受害方代理律师吴女士：13 岁男孩或仅判 18 个月「骇人听闻」，"
                    "呼吁修法。",
            "事实记录": "同上（背景记录以 背景 一节承载事实）。",
        },
        "fact_states": {"背景": "单源确认", "事实记录": "单源确认"},
    },
    {
        "record_id": "lji-cm-01",
        "record_kind": "背景",
        "record_date": COLLECTED_AT,
        "local_only": True,
        "title": "梁杰财案·背景：罗翔公开评论（本地留存，不发布）",
        "primary": "163",
        "corroborate": [],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "背景": "罗翔公开评论：即使未成年也应给予必要惩罚。",
            "事实记录": "同上（背景记录以 背景 一节承载事实）。",
        },
        "fact_states": {"背景": "单源确认", "事实记录": "单源确认"},
    },
    {
        "record_id": "lji-cm-02",
        "record_kind": "背景",
        "record_date": COLLECTED_AT,
        "local_only": True,
        "title": "梁杰财案·背景：马斯克宣布捐款（本地留存，不发布）",
        "primary": "163",
        "corroborate": [],
        "court": "",
        "procedure": "",
        "parties": "",
        "cause": "",
        "sections": {
            "背景": "马斯克宣布为该案家属捐款。",
            "事实记录": "同上（背景记录以 背景 一节承载事实）。",
        },
        "fact_states": {"背景": "单源确认", "事实记录": "单源确认"},
    },
]

SECTION_ORDER = ["事实记录", "程序与指控", "冲突与存疑", "背景", "来源"]

FIVE_STATES = ["多源一致", "单源确认", "多源冲突", "转述待核", "缺失"]

URL_PATTERN = (
    r"^https://(news\.ifeng\.com/c/8yiGbtDGzni"
    r"|original\.ifeng\.com/c/8yisWN02Ruk"
    r"|finance\.sina\.com\.cn/wm/2026-12-09/doc-inkcnwnu5651575\.shtml"
    r"|news\.qq\.com/rain/a/20261205A05BWC00"
    r"|www\.jiemian\.com/article/15418918\.html"
    r"|www\.163\.com/news/article/LDMV3LE40001899O\.html)"
    r"#lji-[a-z0-9-]+$"
)

CSV_VS_JSONL = {
    "原始链接": "source_url",
    "案号": "case_number",
    "案件名称": "title",
    "法院": "court",
    "所属地区": "region",
    "案件类型": "case_group",
    "案件类型编码": "case_type_code",
    "来源": "source_outlet",
    "审理程序": "procedure",
    "裁判日期": "judgment_date",
    "公开日期": "public_date",
    "当事人": "parties",
    "案由": "cause",
    "法律依据": "legal_basis",
}

FIELD_DEFS = {
    "record_id": {
        "origin": "derived",
        "note": "lji-<类别>-<序号>; stable identity, also the fragment on 原始链接 "
                "so a shared article URL still keys one document per record"},
    "incident_id": {
        "origin": "fixed",
        "note": "liang-jiecai-brooklyn-2026; every record belongs to the one incident"},
    "record_kind": {
        "origin": "derived",
        "note": "时间线 / 嫌疑人 / 冲突点 / 表态 / 背景 — what the record says about, "
                "not where it came from"},
    "record_date": {
        "origin": "derived",
        "note": "the event date for 时间线 and 嫌疑人 records (嫌疑人 records carry "
                "案发日); 2026-12-10 采集核对日 for 冲突点, 表态 and 背景 records whose "
                "fact has no single event date, as each record's text says"},
    "title": {
        "origin": "derived",
        "note": "梁杰财案·<what the record says>; assembled by this dataset, not a "
                "headline any source printed"},
    "case_group": {"origin": "derived", "note": "刑事事件 for every record: a "
                  "homicide prosecution, and 案件类型编码 4 (刑事) is the code "
                  "extract.rs gives it"},
    "case_type_code": {"origin": "derived", "note": "4 = 刑事 per the extract.rs "
                     "code table; uniform because the case is uniform"},
    "court": {
        "origin": "derived",
        "note": "the court a record's proceedings sit in, as the sources name it: "
                "纽约州高等法院青少年法庭（国王县） for the 17-year-old, 纽约州国王县"
                "家庭法院 for the 12/13/15-year-olds and the 12-07 hearing. Empty for "
                "incident, statement, conflict and background records — including "
                "lji-tl-09, where the source does not say which courtroom Judge "
                "Walker's remark came from"},
    "region": {
        "origin": "derived",
        "note": "美国纽约州布鲁克林 for all 17: one value by design, kept because it "
                "marks this overseas case when imported beside the three domestic "
                "corpora — the distinction 公报's empty 所属地区 cannot carry"},
    "source_outlet": {
        "origin": "verbatim",
        "note": "the outlet the record's 原始链接 belongs to; corroborating outlets "
                "are named inside the 事实记录 text"},
    "procedure": {
        "origin": "derived",
        "note": "刑事起诉 for the four 嫌疑人 records; empty elsewhere, because a "
                "hearing, a press conference or a conflict point is not a 审理程序"},
    "judgment_date": {
        "origin": "empty",
        "note": "no verdict as of 2026-12-10: the case is mid-proceedings, so the "
                "column a user filters on verdict date stays honest and empty"},
    "public_date": {
        "origin": "verbatim",
        "note": "the article's publication date, from the page itself; the full "
                "timestamp is kept in 全文's 来源 section and in source_published"},
    "parties": {
        "origin": "verbatim",
        "note": "parties the record's facts name, comma-separated: 梁杰财, the two "
                "named suspects, and the two claims' subjects on lji-cf-01. The "
                "13- and 15-year-olds are unnamed by every source, so no record "
                "invents a name for them"},
    "cause": {
        "origin": "derived",
        "note": "the charge a record's facts carry, as the sources state it: 谋杀 "
                "for the 13/15 after 2026-12-07, 谋杀未遂；持械意图致重伤攻击 for "
                "Gaddist, 攻击致死（归属两说） for Rodriguez, 谋杀（指控升级） for "
                "lji-tl-07; empty where no charge is at issue"},
    "case_number": {
        "origin": "empty",
        "note": "no 文书案号 exists to cite: a New York juvenile case publishes no "
                "Chinese-style 案号, and inventing one would put a fake citation in "
                "a column users sort on"},
    "legal_basis": {
        "origin": "empty",
        "note": "none of the six sources quotes a statute, so the only corpus column "
                "the procuratorate dataset fills stays empty here"},
    "full_text": {
        "origin": "derived",
        "note": "title plus each section under its own label — 事实记录, 程序与指控, "
                "冲突与存疑, 背景, 来源 — plain text, nothing reworded inside a "
                "section; the 来源 section ends with the article URL and 采集核对日"},
    "fact_states": {
        "origin": "derived",
        "note": "the five-state model per section: 多源一致 / 单源确认 / 多源冲突 / "
                "转述待核 / 缺失. 缺失 is expressed by the section being absent; a "
                "conflict is never resolved into a single value"},
    "claims": {
        "origin": "verbatim",
        "note": "non-empty only on 冲突点 records: [{claim, attributed_to, source, "
                "state}] with each side's article named; resolved is false on every "
                "conflict record"},
    "source_url": {
        "origin": "verbatim",
        "note": "the article the record was read from, plus the record_id fragment: "
                "several records share one article URL and the fragment is what "
                "keeps convert from keying them as duplicates"},
    "source_page": {
        "origin": "verbatim",
        "note": "the same article without the fragment — the URL a human opens"},
    "source_published": {
        "origin": "verbatim",
        "note": "the page's own timestamp, as fetched on 2026-12-10"},
    "collected_at": {
        "origin": "fixed",
        "note": "2026-12-10: the day the six articles were fetched and cross-checked "
                "against the bot-3 fact ledger"},
}


def record_sections(rec):
    """The sections a record ships, in order, plus the 来源 line every record
    ends with. 来源 is a section like any other: it is what check_dataset's
    required_sections confirms is on every record."""
    src = SOURCES[rec["primary"]]
    src_line = "%s · %s · %s · 采集核对 %s" % (
        src["outlet"], src["published"], src["url"], COLLECTED_AT)
    sections = dict(rec["sections"])
    sections["来源"] = src_line
    order = [s for s in SECTION_ORDER if s in sections]
    return sections, order, src_line


def full_text(rec):
    sections, order, src_line = record_sections(rec)
    parts = [rec["title"]]
    for name in order:
        parts.append(name)
        parts.append(sections[name])
    claims = rec.get("claims") or []
    if claims:
        parts.append("claims")
        for i, c in enumerate(claims, 1):
            s = SOURCES[c["source"]]
            parts.append("%d. %s —— %s（%s，%s）" % (
                i, c["claim"], c["attributed_to"], s["outlet"], s["url"]))
    return "\n\n".join(parts), order


def to_json_record(rec):
    src = SOURCES[rec["primary"]]
    text, order = full_text(rec)
    sections, order, _ = record_sections(rec)
    out = {
        "record_id": rec["record_id"],
        "incident_id": INCIDENT_ID,
        "record_kind": rec["record_kind"],
        "record_date": rec["record_date"],
        "title": rec["title"],
        "case_number": FIXED["case_number"],
        "court": rec["court"],
        "region": FIXED["region"],
        "case_group": FIXED["case_group"],
        "case_type_code": FIXED["case_type_code"],
        "source_outlet": src["outlet"],
        "procedure": rec["procedure"],
        "judgment_date": FIXED["judgment_date"],
        "public_date": src["publish_date"],
        "parties": rec["parties"],
        "cause": rec["cause"],
        "legal_basis": FIXED["legal_basis"],
        "fact_states": rec["fact_states"],
        "claims": [dict(c, source_page=SOURCES[c["source"]]["url"],
                        source_outlet=SOURCES[c["source"]]["outlet"],
                        source_published=SOURCES[c["source"]]["published"])
                   for c in rec.get("claims") or []],
        "sections": sections,
        "section_order": order,
        "source_url": "%s#%s" % (src["url"], rec["record_id"]),
        "source_page": src["url"],
        "source_published": src["published"],
        "collected_at": COLLECTED_AT,
        "full_text": text,
        "full_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }
    return out


def write_dataset(out_dir, records, *, scope, publish_gate, pii_census, title,
                  local_note):
    out_dir.mkdir(parents=True, exist_ok=True)
    records = sorted(records, key=lambda r: (r["record_date"], r["record_id"]))

    jsonl = "\n".join(json.dumps(to_json_record(r), ensure_ascii=False,
                                 sort_keys=True, separators=(",", ": "))
                      for r in records) + "\n"
    (out_dir / "cases.jsonl").write_text(jsonl, encoding="utf-8", newline="\n")

    csv_rows = []
    for rec in records:
        j = to_json_record(rec)
        csv_rows.append([
            j["source_url"], j["case_number"], j["title"], j["court"],
            j["region"], j["case_group"], j["case_type_code"],
            j["source_outlet"], j["procedure"], j["judgment_date"],
            j["public_date"], j["parties"], j["cause"], j["legal_basis"],
            j["full_text"],
        ])
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(CSV_COLUMNS)
    w.writerows(csv_rows)
    csv_text = buf.getvalue()
    (out_dir / "cases.csv").write_text(csv_text, encoding="utf-8", newline="\n")

    sections = {}
    kinds = {}
    outlets = {}
    for rec in records:
        j = to_json_record(rec)
        for name in j["sections"]:
            sections[name] = sections.get(name, 0) + 1
        kinds[rec["record_kind"]] = kinds.get(rec["record_kind"], 0) + 1
        outlets[SOURCES[rec["primary"]]["outlet"]] = \
            outlets.get(SOURCES[rec["primary"]]["outlet"], 0) + 1
    files = {}
    for name in ("cases.jsonl", "cases.csv"):
        raw = (out_dir / name).read_bytes()
        files[name] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "records": len(records),
        }

    manifest = {
        "dataset": "liang-jiecai-incident",
        "title": title,
        "version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "tools/build_liang_jiecai_incident.py",
        "scope": scope,
        "source": {
            "kind": "media multi-source reporting — 海外真实事件案, the first "
                    "dataset here with no domestic 文书 behind it",
            "case": "纽约布鲁克林地铁围殴致死案（梁杰财，2026-11-25 遇袭，"
                    "2026-12-04 不治；四名嫌疑人 12–17 岁）",
            "articles": [
                {"key": k, "outlet": s["outlet"], "url": s["url"],
                 "published": s["published"], "title": s["title"]}
                for k, s in SOURCES.items()],
            "extra_references": [
                "百度百科词条「梁杰财」「梁杰财被殴杀案」（2026-12 建）——采集时用于"
                "交叉核对，词条本身无留档 URL，故不承载任何记录"],
            "ledger": "bot-3 memory liang-jiecai-facts.md（2026-12-10 多源核对）",
            "collected_at": COLLECTED_AT,
        },
        "counts": {
            "cases": len(records),
            "record_kinds": kinds,
            "by_source": outlets,
            "sections": sections,
            "conflict_records": sum(1 for r in records
                                    if r["record_kind"] == "冲突点"),
            "claims_total": sum(len(r.get("claims") or []) for r in records),
            "full_text_chars_total": sum(len(to_json_record(r)["full_text"])
                                         for r in records),
            "local_only_records": sum(1 for r in records if r.get("local_only")),
        },
        "files": files,
        "fields": FIELD_DEFS,
        "checks": {
            "identity_field": "record_id",
            "sort_key": ["record_date", "record_id"],
            "source_url_pattern": URL_PATTERN,
            "date_field": "public_date",
            "sections_field": "sections",
            "required_sections": ["事实记录", "来源"],
            "text_field": "full_text",
            "publish_gate": publish_gate,
            "csv_vs_jsonl": CSV_VS_JSONL,
            "pii_census": pii_census,
        },
        "fact_states_vocabulary": {
            "多源一致": "at least two sources, no disagreement",
            "单源确认": "one source, nothing to corroborate it",
            "多源冲突": "two or more claims coexist; recorded, not resolved",
            "转述待核": "the source itself flags it as 据/称 hearsay",
            "缺失": "the sources say nothing; section or column absent",
        },
        "notes": [
            "This is the only dataset here with no 国内官方文书 behind it: every "
            "fact is media reporting, cross-checked across the six articles on "
            "2026-12-10. 案号, 裁判日期 and 法律依据 are empty on every record "
            "because no source publishes any of the three — a column users "
            "filters on must not carry an invented value.",
            "Conflicts are the point of the dataset, not a defect in it: "
            "lji-cf-01 (谁下致命一击), lji-cf-02 (人数表述) and lji-cf-03 "
            "(仇恨犯罪) each carry a claims array with both sides, their "
            "articles and a resolved: false.",
            "Several records share one article URL; 原始链接 appends the "
            "record_id fragment so convert keys one document per record instead "
            "of dropping duplicates, the failure mode the procuratorate corpus "
            "once exposed.",
            "所属地区 holds 美国纽约州布鲁克林 for all 17 by design: it is the "
            "column that marks this overseas case when a library imports it "
            "beside the three domestic corpora.",
            local_note,
        ],
        "case_json_fields": sorted(to_json_record(records[0]).keys()),
        "redistribution": {
            "basis": "no 文书 to cite — the facts are short paraphrases and "
                     "quotations from six news articles, each record naming its "
                     "article URL; quotations are kept to the phrases the "
                     "sources themselves put in quotation marks",
            "cite": "cite the record's source_page and 采集核对日 stored with it",
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    return manifest


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]),
                    help="code repo root whose data/local_data symlinks resolve")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    repo = Path(args.repo)
    pub = [r for r in RECORDS if not r.get("local_only")]
    both = RECORDS

    m1 = write_dataset(
        repo / "data" / "liang-jiecai-incident", pub,
        scope="public", publish_gate=True, pii_census=False,
        title="梁杰财案（纽约布鲁克林地铁围殴致死案 2026）· 事件事实语料（媒体多源，"
              "海外事件案）",
        local_note="The 17 shipped records are the case as the prosecution and "
                   "the hearing see it. What is held back into local_data/ is "
                   "the victim's family situation, the family's lawyer and two "
                   "social-media reactions: public at their source, but "
                   "background to the case facts, and the family are the one "
                   "party no source named — held back by editorial judgment, "
                   "not by law.")
    m2 = write_dataset(
        repo / "local_data" / "liang-jiecai-incident", both,
        scope="local", publish_gate=False, pii_census=True,
        title="梁杰财案·完整事实档案（含仅本地背景记录）",
        local_note="This half is a superset: the same 17 published records plus "
                   "four background records (lji-fam-01, lji-ag-01, lji-cm-01, "
                   "lji-cm-02) whose material is public at its source but lies "
                   "outside the case facts — the family's situation, the "
                   "family's lawyer, 罗翔's remark and 马斯克's donation. Test "
                   "against this half; ship the other.")

    for m in (m1, m2):
        print("%s: %s records -> %s" % (
            m["scope"], m["counts"]["cases"],
            "data" if m["scope"] == "public" else "local_data"))
    return 0


if __name__ == "__main__":
    sys.exit(main())