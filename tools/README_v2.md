# v2 结构化数据层（进行中）

目标：在不触碰线上 v1（`fjall/` + `search_index/`，:5000）的前提下，给语料加一层
**稳定 ID + 类型化字段 + 精确过滤/分面** 的可查询层（route D：先 fjall + tantivy
结构化，后续再上 Parquet/SQL）。

## 组件

| 二进制 / 模块 | 作用 |
| --- | --- |
| `src/model.rs` (`CaseV2`) | L0：CSV 15 列逐字保留；`doc_key()` 从 `原始链接` 取 `docId=` |
| `src/extract.rs` (`Derived`) | L1：日期→天、案号解析、审理程序拆分、法律名抽取、文本长度/指纹 |
| `src/bin/convert_v2.rs` | CSV(zip) → `fjall_v2`：`cases`/`fields`/`ids`/`progress`/`stats`，按 member 断点续传，docId 去重；按 member 并行读（解压+解析+派生），发号/落盘仍单线程按原顺序 |
| `src/bin/check_v2.rs` | 转换后体检：id 不重复/无空洞、三个分区计数一致、L1 可由 L0 重算、`doc_key` 回指同一 id |
| `src/bin/compare_v2.rs` | 两个 v2 keyspace 逐条对拍（id、L0、L1、检查点、报表计数），有差异非零退出 |
| `src/bin/index_v2.rs` | `fjall_v2` → tantivy **schema v2**（v1 字段原样 + `*_s` raw/fast + 数值 fast）；按 id 区间并行读取，`--workers=N` |
| `src/query.rs` | 过滤参数解析 + `terms` 聚合请求构造 |
| `controller.rs` | `/api/search`（新增过滤/排序/游标/`group_by`）、新端点 `/api/facets` |
| `config_v2.toml` | 样本环境：`sample_data/`、`fjall_v2`、`search_index_v2`、:5001 |
| `config_v1sample.toml` | 同一份样本的 v1 对照索引（:5002），用来证明关键词行为不变 |
| `config_v2_s2.toml` | 第二个样本（2011+2012 两个年份）：`fjall_v2_s2`、:5004，专门测年份/日期区间 |
| `config_v2_full.toml` | 全量：`fjall_v2_full`（146 GB）、`search_index_v2_full`（19 GB）、:5003 |
| `tools/verify_v2.py` | 扫 CSV 得真值（含 v2 去重规则），逐项核对 API 计数/分面/排序/游标/详情页 |
| `tools/spot_v2_api.py` | 纯 API 自洽体检（不扫 CSV），全量上也能跑：游标代数、分面桶=过滤总数、年份桶=日期区间、`has_text` 二分、详情页转义 |
| `tools/parity_v1v2.py` | 同一语料的 v1/v2 关键词对照：总数差必须落在去重额度内，稀有查询逐篇比对命中集合 |
| `tools/report_v2_full.py` | 全量报表：convert 年度计数 + v1/v2 索引文档数一张表，并断言 `kept+dup == rows == v1 文档数` |
| `tools/ui_smoke.py` | 页面级冒烟：抓 HTML，把分面链接/条件 chip/分页/导出/游标链接逐个抓回来跟 `/api/search` 对数（点击分面后的总数 == 桶计数） |
| `tools/cmp_v2.py` | 索引重建对照：先 `--dump` 旧索引的答案指纹，重建后 `--compare` 新索引。总数必须完全相等，`sort=id` 命中列表必须逐个相等；BM25 顺序不比（段布局变了同分文档顺序就会变） |

## 跑一遍（样本）

```bash
ln -sfn ../裁判文书全量数据（已完成）/2013年裁判文书数据.zip sample_data/
cargo build -r --bins
target/release/convert_v2 config_v2.toml     # 37s（旧参数 67s），可重复运行（幂等）
target/release/index_v2  config_v2.toml      # 23s，989,517 docs / 260MB
target/release/check_v2  config_v2.toml      # 体检：8 项 PASS
target/release/main      config_v2.toml      # :5001
python3 tools/verify_v2.py  --base http://127.0.0.1:5001 --raw sample_data   # 43/43
python3 tools/spot_v2_api.py --base http://127.0.0.1:5001                    # 32/32
python3 tools/parity_v1v2.py --v1 http://127.0.0.1:5002 --v2 http://127.0.0.1:5001  # 18/18
```

## 全量（37 个 zip，85M 行）

`config_v2_full.toml`：`fjall_v2_full` + `search_index_v2_full` + :5003，
`index_with_full_text = false`（正文只在 keyspace 里；塞进索引要多 ~145 GB 且无查询收益）。

```bash
setsid nohup target/release/convert_v2 config_v2_full.toml > /tmp/convert_v2_full.log 2>&1 < /dev/null &
target/release/check_v2 config_v2_full.toml          # 转换完先体检，再建索引
setsid nohup target/release/index_v2 config_v2_full.toml > /tmp/index_v2_full.log 2>&1 < /dev/null &
setsid nohup target/release/main config_v2_full.toml > /tmp/serve_v2_full.log 2>&1 < /dev/null &
python3 tools/parity_v1v2.py --v1 http://127.0.0.1:5000 --v2 http://127.0.0.1:5003 --dups <dup 数>
```

**断点续传实测**（2026-10-24，跑到 2014 年 11 月时 `kill -9`）：重启日志
`no stats/next_id checkpoint; resuming at id 5457757`，已完成 member 的
rows/kept/dup/empty_text 与上一轮逐字节一致（不重复计数），未完成 member 从
检查点行继续。发号改成从 `cases` 分区最大 key 推导（`stats/next_id` 只在跑完时写，
单靠它在崩溃后会从 1 重新发号、覆盖已写入文档——这个坑已经填了）。
2026-10-25 又修了一条：**未完成 member** 的计数在重放时会重复计入（见下面
「keyspace 对拍」），修完后续跑与一次跑完的 keyspace 逐字节相同。

## 全量实测结果（2026-10-24，85,057,901 行 / 434 个 CSV member / 75 min）

产物：`fjall_v2_full` **146 GB**（正文在 keyspace 里），`search_index_v2_full`
**19 GB / 16 段 / 84,916,004 篇 / 32 min**（8 线程写，读 keyspace 仍是单线程）。
服务在 :5003；v1 线上 :5000 原样保留。

```
kept 84,916,004   dup 141,897 (0.17%)   csv_errors 0   rows == v1 索引文档数 ✓
no_doc_id 12,409  empty_text 12,597,150 (14.8%)  html 57
bad_judgment_date 0  bad_public_date 711,435 (0.84%)
no_case_year 245,889 (0.29%)  案号年份≠裁判年份 8,423,497 (9.9%)
law_ref 59,851,692 (70.5%)  正文字符 117.41 G
check_v2: 8/8 PASS（id 0 重复、0 空洞，三分区计数一致，抽样 850 篇 L1 可重算、doc_key 回指）
```

按年份的几个明显事实（`python3 tools/report_v2_full.py` 出全表）：

* **重复行集中在 2014–2017**（0.28%–0.40%，2017 年 38,424 行最多），2021 年为 0；
* **空正文集中在 2019–2021**：2020 年 25.6%、2019 年 22.9%、2021 年 21.9%，
  而 2013–2016 只有 2.6%–3.7%（早期 1985–2000 甚至 0%）——做"有正文"过滤时，
  不同年份的命中率差一个数量级；
* **带《法律》引用的比例逐年下降**：2013–2016 约 83%–92%，2020–2021 约 64%；
* 含 HTML 标记的正文全库只有 57 篇（v1 的 `<p>` 是转换时造的，不是源数据里的）。

## 转换报告字段

`DONE members … rows … parsed … csv_errors … kept … dup … no_doc_id … empty_text …
html … bad_jdate … bad_pdate … no_case_year … year_mismatch … law_ref … chars …`
计数**只统计保留下来的文档**，并随 member 检查点持久化（崩溃不会丢报表）。
2013 样本：`bad_pdate 3062`（公开日期不可解析）、`year_mismatch 98527`
（案号年份≠裁判年份，立案与判决跨年，属正常）、`csv_errors 0`。

全量只需把 `raw_data_path` 指向 `裁判文书全量数据（已完成）`（外推：convert ≈ 90 min，
index ≈ 35 min，索引 ≈ 22 GB，keyspace ≈ 200 GB）。

`config_v2_s2.toml`（`sample_data2/` = 2011+2012，:5004）是第二个样本：单年样本上
年份/日期 range 是退化的（所有文档都在范围内），两年样本才能真的把
`year_from/year_to`、`date_from/date_to`、`facet year`、跨年合取测出来 —— 46/46 通过。

## 查询接口

```
/api/search?search=合同&court=慈溪市人民法院,南京市秦淮区人民法院
            &year_from=2013&year_to=2013&date_from=2013-01-01&date_to=2013-12-31
            &has_text=true&min_text_len=500&law=中华人民共和国合同法
            &sort=id&id_gt=500000&export=true
/api/facets?search=医疗事故&group_by=case_type,procedure_group&size=5
```
过滤字段：`court region cause case_type case_type_code procedure procedure_group
procedure_kind source law court_code year_from year_to date_from date_to pub_from
pub_to has_text min_text_len max_text_len id_gt`；同字段逗号=OR，不同字段=AND。

## 已测得的事实（2013 年样本，99.2 万行）

* 重复 docId：**2,170 行**（0.22%），v1 全部当独立文档收录，v2 去重；
* `原始链接` 为空的行：340（v2 用 `row/<member>#<行号>` 兜底，否则会因空 key panic）；
* `全文` 为空：36,623（3.7%）；`全文` 无任何 HTML 标记，也**没有换行符**；
* `裁判日期` 全部可解析；`案号` 无法解析年份的 1.2%；带《法律》引用 89%；
* v1/v2 关键词命中差值恰好等于去重数（`原告 被告` 差 2,170），稀有词命中集合完全一致。

## 检索页 UI（已接上结构化过滤 + 分面）

CSP 是 `script-src 'none'`，所以整页**没有一行 JS**：筛选表单是 GET 表单，
分面是普通链接，所有 href 在 Rust 侧生成（`pct()` 百分号编码 + `overridden()`
保证一个 key 只有一个值）。规则：

* 点分面桶 = 把这个值加进该组（同组多个值之间是“或”，一个参数用逗号拼接，所以
  `court=A,B` 只出现一次）；再点同一个桶（`.on`）= 只去掉这个值；
* 已选条件按值显示 chip（同组两个值 = 两个 chip），✕ 只删这一个值，其余保留；
* 年份桶例外：它是数值字段，点一个桶 = `year_from=year_to=<年份>`，两个端点在
  chip 里合成一条；
* 分页 / 导出 / 游标链接都带当前条件（旧模板只拼 `search`+`offset`，加条件后翻页会丢）；
* `sort=id` 时额外给"游标下一页"（`id_gt=<本页最后 id>`），不受 `max_results` 限制；
* 页面默认只要便宜的分面组 `court,year,case_type,procedure_group`（`law` 全量
  2.5 s，只有显式 `group_by=law` 才算），每页 8 桶；两者都可在配置里改：
  `page_facets = ["court", …]`、`page_facet_size = 8`；侧栏里有“更多/更少”；
* 年份/字数用 `type=number`、裁判日期用 `type=date`（浏览器自带控件，不需要 JS）。
  如果 URL 里日期写的是裸年份，日期框显示为空但条件仍生效 —— chip 上看得到也删得掉。
* 桶计数带误差时显示 `±`，组标题显示 `≈`（hover 有 `doc_count_error_upper_bound`）。

**v1 页面逐字节不变**：`search.html` 里新块全部包在
`{% if search_meta.structured %}` 内，且包装标签贴在行尾以免引入空白行。
用新二进制重启 :5002（v1 样本）后，`/`、`/?search=合同`、`offset=20`、
注入样本四个页面的 HTML 与旧二进制 `cmp` 全同。

## 转换提速（瓶颈在写入侧，不在读取侧）

先把 convert 拆成读/写两段计时（日志最后一行 `writer split`）：

```
writer split of 61.7s: wait_for_reader 14.7  dedup_lookup 1.3  insert 0.1  commit 43.6
```

2013 样本（99.2 万行 / 1.54 GB zip）实测：

| 配置 | 总时长 | 其中 commit | 峰值 RSS |
| --- | --- | --- | --- |
| 旧版（单线程读 + fjall 默认写缓冲） | 67 s | – | – |
| 并行读 8 worker，其余默认 | 64 s | 43.6 s | 1.4 GB |
| 并行读 1 worker（对照） | 64 s | – | 0.7 GB |
| 上面 + `--journal-mb=16000` | 53 s | 33.0 s | – |
| 上面 + `--memtable-mb=512 --wbs-mb=2000 --io-workers=12`（**现为默认**） | **37 s** | 18.1 s | 2.5 GB |
| 再把读线程加到 16 / memtable 1 GB | 34.7 s | 14.2 s | 5.9 GB |

结论：

* **单靠读取并行不省时间**：1 个读线程和 8 个读线程都是 64 s —— 解压+解析完全
  躲在 fjall `commit()` 后面。卡住的是写入：默认 512 MB journal 反复轮转、
  分区 memtable 只有 128 MB、flush/compaction 只有 4 线程。
* 把这三项调开（已设为默认）**64 s → 37 s（1.7×）**；全量按同比例估计
  **75 min → ~45 min**（还没实跑全量确认）。
* 再往上（16 读线程 + memtable 1 GB）只多省 2 s 但 RSS 从 2.5 GB 涨到 5.9 GB，
  不划算，没设成默认。
* 参数：`--workers` 同时解压的 CSV member 数；`--batch` 每个提交批的行数
  （也是崩溃后的重放单位）；`--wbs-mb` 全局写缓冲；`--memtable-mb` 分区
  memtable（会写进 keyspace 元数据，只影响写入侧）；`--journal-mb` journal
  轮转阈值（运行期参数，全量建议 ≥16000）；`--io-workers` flush+compaction 线程。
  小内存机器退回旧行为：`--wbs-mb=512 --memtable-mb=128 --journal-mb=512`。
* `journal-mb` 会占磁盘：跑的时候 keyspace 目录下最多另有 `journal-mb` 的
  journal 文件，全量磁盘要留够。
* 诊断开关 `--no-kv-sep`（cases/fields 不走 KV 分离）只用于定位成本：实测只快
  ~5%，且会改变落盘布局，正式重建别用。

**代价：写入调优会把 LSM 树摊平摊宽**，同样的样本，跑完时 keyspace 是
**7.2 GB**（fjall 自己那套慢参数只有 2.2 GB）。收尾加 `--compact`（对五个分区
做 `major_compact`）就收回来：**7.2 GB → 2.3 GB，只花 3 s**（全量按同比例估计
几分钟到十几分钟，磁盘峰值要按 2× 预留）。`--compact` 单独跑也行：member 检查点
都在，转换部分是空转，只对已建好的 keyspace 做合并。

服务端不退化（同一 keyspace 数据逐字节相同，见下）：

| 查询 | 现有 keyspace（:5001） | 快速参数 + `--compact`（:5017） |
| --- | --- | --- |
| `合同` size=20（预热后 40 次） | mean 7.0 ms / p50 6.3 / p95 11.6 | mean 7.1 ms / p50 6.7 / p95 12.2 |
| `sort=id` 前 100 条 | 相同 | 相同（BM25 相关度排序的并列顺序会因段布局不同而不同，这是已知且可接受的） |

**发号不变**：读线程只做解压 / 解析 / 派生；去重判断、发号、提交仍在同一个
线程里按 `zips.sort()` → `members.sort()` → 文件行序处理，所以并行结果与串行
逐字节相同（下面的 `compare_v2` 就是用来证明这点的）。

### keyspace 对拍（`compare_v2`）

```bash
target/release/compare_v2 fjall_v2 fjall_v2_p16              # 逐条比，有差异非零退出
target/release/compare_v2 A B --ignore-progress-values       # 检查点只比 key
```

| 对照 | 结果 |
| --- | --- |
| 并行读（默认参数） vs 现有样本 keyspace | `cases`/`fields`/`ids` 各 989,517 条逐个相等，`stats` 3/3、`progress` 12/12 相等 |
| 并行读 + 写入调优（新默认） vs 现有样本 keyspace | 同上，逐条相等 |
| 崩溃续跑（30 s 时 `kill -9`）vs 一次跑完 | 逐条相等，含 `progress` 与 `stats` |

顺带修掉一个老 bug：检查点原来只推进到"最后一条被保留的行"，而块级计数在整块
处理之前就先写进检查点，崩溃重放会把同一块里已经看过的行**重复计数**——实测中断
member 的 `rows`/`rows_seen` 多算 79 行，`stats/total`、`stats/year/2013` 跟着偏。
现在检查点按行推进、计数与它严格同步。注意数据一直是正确的（三种场景下
`ids`/`cases`/`fields` 逐字节相同），偏的只是质量报表计数。语义变化：`progress`
里的 `rows_done` 从"最后一条保留行"变成"最后一条已消费行"，所以跨版本比对时用
`--ignore-progress-values`。

## 索引重建（并行读取）

`index_v2` 的瓶颈原来在读取侧：单线程走 `cases`，每篇还要回 `fields` 点查一次
（8,491.6 万次点查）。现在按 id 区间切片并行 —— id 是密集无空洞的
（`check_v2` 断言过），key 是大端 u32，所以按字节切区间就是按 id 切；每个读取
线程把 `cases` 和 `fields` 两个区间**同步走**（同一 key 顺序），不再点查。

```bash
target/release/index_v2 config_v2_full.toml --workers=8
```

实测（8 写线程不变，~1 GiB/线程）：

| 语料 | 1 读取线程 | 8 读取线程 | 文档数 |
| --- | --- | --- | --- |
| 2013 样本 | 32 s | **3.8 s** | 989,517 |
| 全量 | 串行旧版 ≈ 32 min | **6:48** | 84,916,004 |

并行版一次跑完 8,491.6 万篇用 408 s，峰值 RSS 9.3 GB。代价是段更多
（45 段 vs 16 段），索引 22 GB vs 19 GB，`terms` 聚合的每段预算不变所以 top 桶
依旧精确（对照见下）。fjall 没有跨进程锁，**同一个 keyspace 不能同时被两个进程
打开**（各自的后台 compaction 会打架），所以重建对照只能串行做：先给旧索引取
指纹，停服，重建，再用新索引起服比对。

`search_index_v2_full_par/`（22 GB）就是这次并行重建的结果，已按下面的方法验证
过；如果决定换用它，把 `config_v2_full.toml` 的 `index_path` 改过去即可，省掉
一次 32 min 的重建。



## 分面（terms 聚合）精度

tantivy 的 terms 聚合是**按段取前 `segment_size` 个词条再合并**，所以天然近似：
响应里带 `doc_count_error_upper_bound` 与 `sum_other_doc_count`，消费方必须把这两个
字段一起用（过滤器是精确的 term/range 查询，不受影响）。

`query.rs::segment_size()` 因此按字段给预算：`clamp(size*10, 10_000, 50_000)`，
`law_s`（法律名 ~3 万词条）降到 2,000  floor。全量（16 段）实测：

| 字段 | size=5 延迟 | upper_bound |
| --- | --- | --- |
| court | 0.37 s | 4（top 桶精确：朝阳区 243,266 = 过滤总数） |
| cause | 0.59 s | 0 |
| court_code | 0.98 s | 0 |
| procedure_group / year | ~0.5 s | 0 |
| law | 2.5 s | 15（top 桶上亿级，误差 0.00004%） |

调之前（`size*4+100`）朝阳区法院分面少报 141 篇、upper_bound 82,905；调之后 top 桶精确、
延迟没变。**做报表/图表时必须带 error bound，长尾桶的计数只做参考。**

## 验证矩阵（2026-10-24，全量跑完之后）

| 检查 | 范围 | 结果 |
| --- | --- | --- |
| `cargo test -r --lib` | 派生/查询/渲染单测 | 27/27 |
| `check_v2` | 全量 keyspace（8,491.6 万篇） | 8/8（id 0 重复 0 空洞、分区计数一致、L1 可重算、doc_key 回指） |
| `report_v2_full.py` | 全量 | 5/5（`rows == v1 索引文档数 == 85,057,901`；`kept+dup == rows`；`kept == v2 索引文档数`） |
| `spot_v2_api.py` :5003 | 全量 API 自洽 | 52/52 |
| `ui_smoke.py` :5001 / :5003 | 页面级（分面链接、同组多值 OR、chip、分页、导出、游标） | 39/39、39/39：点分面后的总数 == 桶计数（样本精确相等；全量按页面自报的误差上限给容差） |
| `compare_v2` 并行转换 vs 现有样本 keyspace | 2013 样本 98.95 万篇 | `cases`/`fields`/`ids` 各 989,517 条逐个相等；`stats` 3/3、`progress` 12/12 相等（默认参数与写入调优参数各一次） |
| `compare_v2` 快速参数 + `--compact` 重建 vs 现有样本 keyspace | 2013 样本 | 逐条相等；`check_v2` 8/8；服务端 `spot_v2_api` 34/34、`ui_smoke` 全过、延迟同档 |
| `compare_v2` 崩溃续跑 vs 一次跑完 | 30 s 时 `kill -9` 后续跑 | 逐字节相同，含 `progress`/`stats`（修掉重放重复计数之前会偏 79 行） |
| `cmp_v2.py` 并行重建索引 vs 原索引 | 样本 :5007/:5006 ↔ :5001 指纹、全量 :5007 ↔ :5003 指纹 | 各 32/32：15 个总数、3 组 `sort=id` 命中列表逐个相等、2 次游标遍历计数相等、6 组分面桶 key 序列相同且计数差值 **0**（容差给到 200 都没用上） |
| v1 页面回归 | :5002 换用新二进制 | `/`、`?search=合同`、`offset=20`、注入样本四页 HTML 与旧二进制 `cmp` 逐字节一致 |
| `verify_v2.py` :5001 | 2013 样本（扫 CSV 真值） | 43/43 |
| `verify_v2.py` :5004 | 2011+2012 样本 | 46/46 |
| `parity_v1v2.py` :5000↔:5003 | 全量关键词等价 | 26/26（`原告 被告` 差 141,897 = 重复数；稀有查询 256/256、2,877/2,877、2,035/2,035、1/1 集合完全一致） |

v1 线上（:5000）全程未动，`合同` 仍是 37,237,629；v2 是 37,180,421，差 57,208（含 `合同` 的重复行）。

## 待办

* 索引读取侧已并行（见"索引重建"节，全量 32 min → 6:48）。剩下的是 convert：
  ≈ 43 s/GB（95 GB 约 75 min），按 zip 分片可以再快几倍；
* `procedure_group` 里出现了 `民事审判`/`行政非诉`/`特别` 这类桶：来源是
  `审理程序` 用两个 token 的情况（规则是"第一个 token 即组"），要不要归一化
  成四大组，等业务侧确认口径；
* 分面长尾桶计数仍是近似的（`doc_count_error_upper_bound` / `sum_other_doc_count`），
  top 桶已经调准（见上节）；UI 出图时要带 error bound；
* 详情页 v1 分支仍把整行 `Case` 的 Debug 输出原样贴出（历史行为），v2 路径已改为
  转义 + `<br>`；上线 v2 后应把 v1 分支去掉；
* 检索页 UI 已经接上（见上节）：同组多值（逗号 = 或）、原生日期/数字控件、
  默认分面组与桶数已做成配置项。剩下的只有口径决定：`law` 分面要不要进默认组
  （全量每页 +2.5 s）；
* 语料质量待业务确认：2019–2021 有 22%–26% 的文档 `全文` 为空、`公开日期` 有
  71 万条不可解析、9.9% 的案号年份与裁判年份不一致（跨年立案，属正常但要解释清楚）。

## 已修掉的坑（备忘，别再踩）

* 空 `原始链接` 会让 fjall `assertion failed: !k.is_empty()` 直接崩 → 用
  `row/<member>#<行号>` 兜底并计数；
* 去重只看已提交分区会漏掉同一 batch 内的重复（语料里确实有相邻完全相同的行）
  → batch 内再加一个 key 集合；样本上 172 → 2170；
* `next_id` 只在跑完时写 → 崩溃续传会重新发号覆盖数据，改成从 `cases` 最大 key 推导；
* 质量计数原来在去重之前累加，报表口径和索引不一致；
* 案号法院码尾部要剥 `第`（`青羊民初字第`），只剥 `字`/`号` 会留一个 `第`；
* `全文` 里没有换行符：v1 的段落是转换时 `split_whitespace()` + `<p>` 造的，
  v2 存原文、段落交给渲染层；
* 模板里给 `<a title="…">` 写英文引号会把属性提前闭合，渲染出畸形 HTML ——
  提示文案里只能用中文引号或不带引号；
* askama 的 `|e` 只转义 HTML 不编码 URL：旧模板手写的 href 里关键词含 `&`/`%`
  会改写查询条件，翻页/导出还会丢掉所有已选条件 → 所有链接改由 Rust 侧
  `pct()`/`qs()`/`with_value()` 生成；
* 近似桶渲染成 `123<span class="err">±</span>`，页面级测试若按“数字紧跟
  `</span>`”写正则会漏匹配；跨 `<section>` 用 `.*?` 也会匹配到别的分面组，
  先按 `id="facet-xxx">…</section>` 取段再解析；
* fjall 的 `KvPair` 是 `(key, value)`：写反了就会拿整条记录去 `try_into::<[u8;4]>()`，
  当场 `TryFromSliceError`（`convert_v2` 用 `keys().next_back()` 取最大 id 也是这个 key）；
* fjall 没有跨进程锁，同一个 keyspace 被两个进程同时打开时各自的后台 compaction
  会互相覆盖 —— 索引对照只能"取指纹 → 停服 → 重建 → 比对"，不能并排起两个服务；
* 指纹存 JSON 时别用 dict：`{2013: n}` 存进去读出来 key 变成 `"2013"`，年份分面
  立刻假报警（`cmp_v2.py` 因此存 `[key, count]` 列表）。
