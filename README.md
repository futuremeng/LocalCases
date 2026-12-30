# LocalCases
<!-- repo-class:start -->
> Repo class: A (public main / dev happens here). Gap vs public face: 0 as of 2026-11-29.
> Policy: jiulu-knowledge / Strategy / repo-split-convention.md | Public: https://github.com/futuremeng/LocalCases
<!-- repo-class:end -->

Search your own corpus of Chinese court judgments **offline**. You point it at a
directory of CSV files, it builds a local library plus a full-text index, and you
query that from a desktop window or a local HTTP API. Nothing leaves your machine;
there is no server, no account and no download of anyone else's data.

Two things it is designed around:

* **Your data is the corpus.** Import tolerates missing columns, English headers,
  spreadsheet BOMs and rows without a source link. Duplicates are detected, ids
  are stable, and an interrupted import resumes where it stopped.
* **Answers you can check.** Exact filters (court, region, procedure, statute,
  year, date range, text length) and facet counts are computed over the *same*
  query as the hits, so a bucket count always describes the filtered set.

## Import, index, search

```bash
cargo build --release                     # engine + CLI
cp config_sample.toml config.toml         # db / index_path / raw_data_path / addr
./target/release/convert config.toml --compact   # CSV -> library
./target/release/index   config.toml             # library -> index
./target/release/serve   config.toml             # local API + service
```

Then either open the desktop app (`desktop/`, see below) or query the API:

```bash
curl -s localhost:5010/api/search --get \
  --data-urlencode 'search=房屋买卖合同' \
  --data-urlencode 'court=成都市中级人民法院' \
  --data-urlencode 'year_from=2019' \
  --data-urlencode 'group_by=court,year'
```

Search is a conjunction: `借款 合同` means documents holding both. The stop-word list
is deliberately tiny — function words only — so 原告, 被告 and 判决 stay ordinary
searchable terms instead of noise dropped at index time. An import also keeps its
write journal until the library is opened again: the 1.54 GB sample this project is
verified against sits near 7 GB during a run and settles around 2 GB afterwards, and
`convert --compact` merges the trees the bulk-load settings leave behind.

`check` verifies a built library against itself (every stored id resolves back to
the record it came from, identity keys are unique, counts match the index);
`compare` diffs two libraries entry-for-entry, which is how the import path is
kept honest across changes. A finished build also records a `corpus_digest` — one
SHA-256 over every stored record in id order — which `/api/health` reports, so a
consumer can pin the exact corpus snapshot it measured; re-indexing or re-compacting
the same records does not move it.

## Try it without a corpus of your own

Four corpora ship with the repository. Three are official documents a state
organ publishes for courts and procuratorates to refer to; the fourth is a
media-assembled incident fact file — an overseas case with no 文书 behind it —
whose every record keeps the article URL it was cross-checked against. Each
keeps every published section separate and every derived column labelled in
`manifest.json`:

| corpus | records | what is filled that the other is not |
| --- | --- | --- |
| `data/guiding-cases/` | 279 指导性案例 + 15 发布通知 | 关键词, 裁判要点, 相关法条 |
| `data/gazette-cases/` | 445 公报裁判文书, 2003–2026 | 法院, 案号, 审理程序 — and 裁判摘要 in place of a 要点 |
| `data/procuratorate-cases/` | 250 检察指导性案例, 检例第1–261号 | 法律依据 as the publisher itself lists it — the only corpus here where that column is not empty |
| `data/liang-jiecai-incident/` | 17 事件事实记录（梁杰财案 2026） | 案号, 裁判日期, 法律依据全空——海外少年案无此三样；换来的是 案号 之外独有的 `fact_states` 五态标注与 `claims` 冲突两说并录（`resolved: false`） |
| `data/gongwang-private-settlement/` | 工亡私了对照评估语料（2026 首批 15 件＋田野批 5 试填 1 件） | 四层字段（事实/协议/基线/路线）＋逐字段 S1–S4 证据分级；基线层只存计算输入，法定基线与折价率由 OpenLawData 参数表确定性重算，采不到的字段记 `unknown` 不强判；田野批 5 起 S3 口述件对象化（采集日期＋采集人角色），口述与公文冲突双记不覆盖——模板与规范见 `docs/gongwang-fieldwork/` |

Import either to see the whole pipeline in seconds instead of minutes:

```toml
raw_data_path = "data/gazette-cases"
index_with_full_text = true      # the text lives in 全文; unindexed means unsearchable
```

```bash
./target/release/convert config.toml --compact
./target/release/index   config.toml
./target/release/check   config.toml
python3 tools/check_dataset.py --dir data/gazette-cases   # the dataset against its own manifest
```

Measured: guiding-cases `rows 279 kept 279 dup 0 no_doc_id 0 empty_text 0 chars
780339`, `search=证据保全` 5 hits; gazette-cases `rows 445 kept 445 dup 0
no_doc_id 0 empty_text 0 chars 148636`, `search=专利` 51 hits and
`court=最高人民法院赔偿委员会` 9; procuratorate-cases `rows 250 kept 250 dup 0
no_doc_id 0 empty_text 0 chars 899942`, `search=正当防卫` 5 hits and
`search=再审抗诉` 7; liang-jiecai-incident `rows 17 kept 17 dup 0 no_doc_id 0
empty_text 0 chars 5266`, `search=气管` 3 hits and `search=致命一击` 3. All four
build a library with 0 failures. The tools that built them are
`tools/crawl_guiding_cases.py`, `tools/build_gazette_cases.py`,
`tools/crawl_procuratorate_cases.py` and
`tools/build_liang_jiecai_incident.py`; `data/README.md` says what a bundled
dataset is allowed to be, and what a corpus may therefore not contain.

## Import format

A CSV is anything with a header row. Columns are matched by name and may be
missing; unknown columns are ignored. The names below are all understood, in
Chinese or English spelling (see `COLUMNS` in `src/bin/convert.rs`):

| stored column | accepted headers |
| --- | --- |
| 原始链接 | 原始链接, url, link, doc_url, docid, 链接 |
| 案号 | 案号, case_id, case_number, caseNo |
| 案件名称 | 案件名称, case_name, title, 标题 |
| 法院 | 法院, court, court_name, 审理法院 |
| 所属地区 | 所属地区, region, area, 地区 |
| 案件类型 / 案件类型编码 | 案件类型, case_type, type / 案件类型编码, case_type_code |
| 来源 | 来源, source |
| 审理程序 | 审理程序, procedure, trial_procedure |
| 裁判日期 / 公开日期 | 裁判日期, judgment_date, date / 公开日期, public_date, publish_date |
| 当事人 / 案由 / 法律依据 | 当事人, parties, party / 案由, cause, reason / 法律依据, legal_basis, laws |
| 全文 | 全文, full_text, text, 正文, content |

Values are stored verbatim, markup included — the engine never rewrites your
text, and it never renders it either: `/api/case/{id}` returns the row as JSON and
escaping is the front-end's business.

Identity: a row is the document its `原始链接` names (the `docId=` part), so
re-importing an updated export updates in place instead of duplicating. Rows with
no usable link get a positional key and are counted as `no_doc_id`.

## Desktop

`desktop/` is a Tauri shell around the engine: the service runs inside the app on
a loopback port with a per-run token, so the webview can only talk to your own
library and a page in your browser cannot read it.

```bash
cd desktop
LOCALCASES_CONFIG=../config.toml cargo tauri dev     # run against a built library
LOCALCASES_CONFIG=../config.toml cargo tauri bundle  # .deb / .rpm / .AppImage / .msi / .app
```

On Linux, `bundle` writes the `.deb` and the `.rpm` itself — no `dpkg-deb` or
`rpmbuild` needed — then downloads `linuxdeploy` for the `.AppImage`, so that
last one needs network; `--bundles deb` skips it. A bundle carries `LICENSE`,
`NOTICE` and `LICENSES.third-party.md` under `usr/lib/LocalCases/`, which is what
`dpkg -c` should show before one of these is handed to anyone.

The three manifests that state a version — `tauri.conf.json`, `desktop/Cargo.toml`
and the engine's `Cargo.toml` — are compared by the shell's build script, which stops
the build when they differ, so the number the window shows is the number
`/api/health` reports (see *Integration by upstream apps*).

The shell needs Tauri's system dependencies, which on Debian/Ubuntu are:

```bash
sudo apt install pkg-config libdbus-1-dev libwebkit2gtk-4.1-dev build-essential \
  curl wget file libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev
cargo install tauri-cli --locked
```

Without them `cargo check` in `desktop/` stops in a C build script (first at
`libdbus-sys`, then at the GTK/WebKit crates) rather than in this code, so install
them before reporting a desktop build failure.

Windows needs one file the other two do not: `desktop/icons/icon.ico`, which Tauri
reads while generating the Windows resource file, before it compiles anything. The
platform formats are committed next to the PNG that `tools/make_icon.py` writes, so a
fresh clone builds on all three systems; after changing the artwork, regenerate them
with `cargo tauri icon desktop/icons/icon.png` (its mobile and MSIX output is
gitignored — this app ships desktop bundles only).

The desktop is a separate Cargo workspace, so its dependency tree differs from the
engine's; `tauri.conf.json` ships `LICENSE`, `NOTICE` and a `LICENSES.third-party.md`
inside the bundle. Generate that list from inside `desktop/` before packaging:

```bash
cd desktop && python3 ../tools/licenses.py
```

The UI lives in `ui/` (plain HTML/CSS/JS, no build step): search box, facet
sidebar, result list, full-text panel, CSV export. It renders every field through
`textContent`, so a judgment containing markup cannot inject anything.

## Downloads

A tag publishes what CI built: pushing `v0.3.3` runs the same checks a push runs and
then attaches the three bundles to a release, with a `SHA256SUMS` beside them.

| file | for |
| --- | --- |
| `LocalCases-0.3.3-linux-amd64.deb` | Debian and Ubuntu on x86_64 |
| `LocalCases-0.3.3-macos-arm64.app.zip` | Apple Silicon — unzip and drag onto Applications |
| `LocalCases-0.3.3-windows-x64.msi` | Windows 10 and 11 on x86_64 |

Nothing in them is signed: a Mac will say the app is from an unidentified developer
(right-click → Open, once) and Windows will show SmartScreen. Check what you
downloaded against the release's `SHA256SUMS` before installing it.

**A bundle is not enough to search yet.** It installs the window and the engine that
answers it, but no corpus, and the window has no import: building a library is still
the CLI's job (*Import, index, search*), so a machine that only has the bundle opens
on an empty library. On first run the shell writes its own `config.toml` into the
app-data directory (`~/Library/Application Support/org.localcases.desktop` on macOS,
`%APPDATA%\org.localcases.desktop` on Windows) and opens the empty library it points
at; if the window ever fails to appear, the reason is in a `crash.log` line beside
it. Shipping the CLI inside the bundle and putting an import in the window are the
two things this release does not do.

## A small machine: keep the corpus somewhere else

A library is about 2.2 GB per million judgments plus a 357 MB index, and fjall
compresses what it stores, so a cold copy barely shrinks: measured on the
989,517-row sample, `tar | zstd -6` of library and index produced 2,558,840,430
bytes from 2.55 GB of files. The way to run LocalCases on a machine with no room
for that is to put no data on it.

Serve the library on the machine that has it, on an address the others can reach
(`addr = "0.0.0.0:5010"` in its config), with a token, since it is now reachable
beyond that machine:

```bash
LOCALCASES_TOKEN='a long random string' ./target/release/serve config.toml
```

On the small machine, point `serve` — or the desktop shell — at that service. The
local config only supplies `addr`; no library is opened there. The token the
remote service expects never reaches the front-end: the forwarder attaches it
after its own loopback gate has let the request through.

```bash
# headless: 127.0.0.1:5011 here -> the corpus machine over there
LOCALCASES_REMOTE_API=http://192.168.1.100:5010 \
LOCALCASES_UPSTREAM_TOKEN='what the corpus machine expects' \
LOCALCASES_TOKEN='a different secret, for this loopback port' \
./target/release/serve remote.toml

# the same window, no corpus on this machine
LOCALCASES_REMOTE_API=http://192.168.1.100:5010 \
LOCALCASES_UPSTREAM_TOKEN='...' LOCALCASES_CONFIG=remote.toml cargo tauri dev
```

The webview still only ever talks to `127.0.0.1:<port>`, so the content security
policy does not change and no page can reach the corpus machine directly.
Measured through the forwarder: every endpoint answered byte-identical to the
same request made directly, including a 59,078,168-byte `export.csv`, and zstd
content survives the hop. Run headless on Linux with no library on this machine,
the window renders and the corpus logs the same `search` that direct mode logs —
which is how the one exception to the gate turned up: a browser sends a CORS
preflight before it will ever send the token, so the forwarder passes that one
request through and lets the service answer it from its own CORS layer.

Three limits worth knowing:

* Plain HTTP, no TLS — use it on a network you control. Otherwise tunnel and
  point the forwarder at the tunnel: `ssh -L 5010:corpus-box:5010 corpus-box`.
* A library belongs to one process and is memory-mapped: it cannot live on a
  share two machines mount, and Dropbox / iCloud / OneDrive must not be syncing
  it while a service has it open. To move one, stop the service (a clean close
  truncates the journals — 7.2 GB during an import settles to 2.2 GB), then
  `rsync -a` the library and index to a local or external disk.
* Or keep only part of the corpus on the small machine. The source zips are per
  year, and every 1 GB of source costs about 1.66 GB of library and index.

## Layout

| path | what it is |
| --- | --- |
| `src/model.rs`, `src/extract.rs` | the row, and the facts derived from it (dates as day numbers, 案号 parts, court code, procedure split, statute count, text profile) |
| `src/search.rs` | the tantivy schema and analyzer; the on-disk format |
| `src/query.rs` | filter/sort/facet parsing into tantivy queries and aggregations |
| `src/api.rs`, `src/server.rs` | the JSON API and how it is exposed (token gate, CORS, timeouts) |
| `src/proxy.rs` | the loopback forwarder: the same API surface, the library on another machine |
| `src/bin/convert.rs` | import: CSV/zip → library, checkpointed, parallel readers, single writer |
| `src/bin/index.rs` | library → index |
| `src/bin/check.rs`, `src/bin/compare.rs` | self-verification of a library |
| `tools/` | verification against the source CSVs, API spot checks, fingerprint comparison, dataset crawl and check, third-party license inventory |
| `data/` | the datasets this repository ships (guiding cases, Gazette cases, procuratorate cases, and the liang-jiecai incident fact file), each with a manifest that addresses every file by sha256 — line endings are part of what it hashes, so the generators write LF, which is what `.gitattributes` pins the tree to |

> 语料本体已迁至姊妹数据仓 **LocalCasesData**（同机平级目录，gitea 私有远端
> jiulultd/LocalCasesData）。本仓根下的 `data` 与 `local_data` 不再入库，而是指向
> 它的软链接（`data -> ../LocalCasesData/data`，`local_data ->
> ../LocalCasesData/local_data`），`.gitignore` 两者皆不跟踪；克隆本仓后需在旁边
> 克隆 LocalCasesData，`data/...` 相对路径与工具脚本才可用。收录规则见
> `data/README.md`。语料是用户自有的，CI 不对外提供也不拉取：runner 上没有
> 软链目标，GitHub Actions 探测到语料缺席时把四套数据集检查与 service 检查
> 明确 skip 并在日志写明原因，语料相关校验以本地为门禁。 |
| `ui/`, `desktop/` | the desktop front-end and Tauri shell |

## Data, and what you are agreeing to

This project ships **no corpus of the judgments a user imports**. Judgments
contain names, addresses, phone numbers and company details of real people:
importing, storing, sharing or publishing them is your responsibility, and in
most places that means you need a lawful basis to process them. Keep the library
directory like the data itself — the `.gitignore` here excludes it, and the API
listens on loopback by default.

What `data/` holds is a deliberate exception, and it is shaped by the same
reasoning rather than exempt from it: official documents a state organ publishes
for public use, every record carrying the URL it came from. Where a publisher
prints what identifies a person — the 公报 prints 身份证号 and 住所地, because a
judgment is meant to identify the parties — only the part that is a case citation
ships, with the judgment text left in `local_data/`. Where the publisher anonymises
its own cases, the corpus ships whole; where it names a party in the case title,
that name is the citation and stays. The rule a dataset has to meet to be bundled
here, and the rule that decides what a bundled dataset must leave out, are both in
`data/README.md`.

Nothing in LocalCases redacts anything. A name, an address or an ID number survives
import, search, the detail view and the CSV export exactly as your source file held
it, on purpose: a tool that quietly rewrote a judgment could not be checked against
the judgment. If your use requires masking, do it where you can see it — in the CSV
before importing, or on the way out of an export.

`tools/verify_v2.py` and `tools/spot_v2_api.py` expect a corpus of your own and
read it read-only; they are how a new build is checked against the files it was
fed rather than against a golden file that can drift.

## Integration by upstream apps

LocalCases is distributed on its own (CLI + desktop shell) and is usually installed
alongside the apps that consume it. The rule that keeps that safe: the judgment
corpus has exactly one owner — this project writes it; a consumer connects over
loopback HTTP and never writes, never rebuilds the index, and never starts our
process. A consumer that cannot reach us shows guidance instead of an empty list.

Two things a consumer needs, both provided as of 0.3.0:

- **Token discovery.** The desktop shell calls `server::random_token()` per run and
  never persists it; `config.toml` has no token field; the CLI reads only
  `LOCALCASES_TOKEN`. So an app installed next to the desktop shell would have no
  way to obtain the token. A running service therefore writes
  `<state dir>/localcases.json` (`addr`, `token`, `pid`, `version`, `schema`,
  `indexed_documents`, `mode`; mode 0600) when it starts and removes it on a clean
  exit. The state directory is `LOCALCASES_STATE_DIR`, else `XDG_STATE_HOME`,
  else `~/.local/state`, each plus `localcases/`. A killed process leaves the file
  behind, so a consumer must check `pid` is alive before trusting the token in it.
  The forwarder writes the same file with `mode: "forward"` and a null
  `indexed_documents`; the token there is this hop's.
- **Contract version in `/api/health`.** It returns `version` and the index
  `schema`, so a consumer can refuse a mismatched contract instead of mis-parsing
  fields. The same `schema` number is in the discovery file.

Facet counts from `group_by` are approximate; a consumer may show buckets and
counts, but not percentages or anything that reads like an outcome probability.
Redaction of anything quoted from a judgment is the consumer's job — we serve the
text as imported, on purpose.

## License

Apache-2.0 — see `LICENSE` and `NOTICE`. `LICENSES.third-party.md`
(`python3 tools/licenses.py`) lists every crate linked into the binaries with its
SPDX identifier; ship that file with any desktop bundle.

---

# 8500 万全量检索服务（原 futuremeng/cases，2026-12-30 两仓合一并入）

本节来自 100 机工作区（futuremeng/cases.git localcases 分支，cncases/cases MPL-2.0 血统，
上游溯源见提交历史与 LOCALCASES.md）。语料套件工具链（gongwang 生成器/门禁/CI）与
文档口径仍以本文档上半部分为准；本节只覆盖 8500 万全量服务的编译与导入导出。

## 用法

> [!CAUTION]
> 8500 万份语料需要 320 GB 以上磁盘和几十分钟到数小时；几十万份样本只需几分钟。

### 0. 编译

```bash
cargo build -r        # 产物在 target/release/
```

### 1. 准备语料目录

一个目录，里面放若干 `*.zip`，**不要解压**。每个 zip 内是 UTF-8 CSV，列为：
`原始链接, 案号, 案件名称, 法院, 所属地区, 案件类型, 案件类型编码, 来源, 审理程序,
裁判日期, 公开日期, 当事人, 案由, 法律依据, 全文`。
自己的案件数据（律所/法务内部案件库）按同样的列组织即可直接导入；缺列留空就行，
派生字段由 `convert_v2` 自己算（年份、法院代码、程序分组、案由层级、法条列表…）。

把目录路径写进配置里的 `raw_data_path`。

### 2. 转换：`convert_v2 config.toml`

```bash
target/release/convert_v2 config_v2.toml --workers=8 --compact
```

* 产出 fjall keyspace（`db`）：L0 原始 15 列、L1 派生字段、稳定 id、去重表、检查点、质量报表。
* 可中断可续跑：进度按 CSV 成员检查点，`kill -9` 之后重跑结果与一次跑完逐字节相同
  （`compare_v2` 验证过）。
* `--workers` 并行解压/解码/派生多少个 CSV；`--batch` 每批提交行数（崩溃重放单位）；
  `--wbs-mb` / `--memtable-mb` / `--journal-mb` / `--io-workers` 调 fjall 写入路径；
  `--compact` 在转换结束后合并 LSM 树（2013 样本：7.2 GB → 2.3 GB，约 3 秒）。
* 实测：99 万行样本 37 秒；8500 万行全量约 45–90 分钟（外推，未跑完验证）。

### 3. 建索引：`index_v2 config.toml`

```bash
target/release/index_v2 config_v2.toml --workers=8
```

全文字段（jieba 分词、字段权重）+ raw/fast 结构化字段（精确过滤、分面聚合、游标翻页）。
默认不把正文放进索引（`index_with_full_text = false`）：全量索引约 22 GB，正文仍在
keyspace 里可取。样本 99 万行 5 秒、266 MB。

### 4. 起服务：`main config.toml`

浏览器打开 `addr` 即可搜索；`/api/search`、`/api/facets` 是同一套查询的 JSON 接口，
`/help.txt` 是 API 说明。程序与配置同目录且名为 `config.toml` 时可省略路径参数。

### 5. 自检

| 命令 | 作用 |
| --- | --- |
| `target/release/check_v2 config.toml` | keyspace 自检 8 项（id 连续、L1 可重算、去重键回指一致…） |
| `target/release/compare_v2 A B` | 两个 keyspace 逐条对拍（ids/records/报表计数），差异非零退出 |
| `python3 tools/verify_v2.py --config …` | 拿原始 CSV 当 ground truth 验收结构化查询 |
| `python3 tools/spot_v2_api.py --base http://127.0.0.1:5001` | API 自洽性检查（无需 ground truth） |
| `python3 tools/ui_smoke.py --base … --year-from 2013 --year-to 2013` | 页面层：分面链接、chip、翻页、导出、转义 |
| `python3 tools/cmp_v2.py --base … [--dump F] [--compare F]` | 把一台服务的答复指纹存盘，和另一台逐查询比对 |

## v1（老 keyspace）不在本分支

`v1/`（已 git 忽略）里放着冻结的 `main`/`convert`/`index` 二进制和对应配置，线上 :5000
这类 v1 服务继续用它跑；要改 v1 请回 `main` 分支。v1 摘除之前做过的 v1/v2 关键词命中
对照结论记在 [tools/README_v2.md](./tools/README_v2.md)。

## 语义搜索（可选）

`cargo build -r -F vsearch`，配合上游 [vsearch](https://github.com/cncases/vsearch) 建向量库，
配置里加 `qdrant_grpc` / `embedding_model` / `collection_name`。模型是 BGE 中文系列
（model card 标 MIT），下载与打包都需要保留其许可声明。

## 目录

```
src/bin/convert_v2.rs   CSV → keyspace（并行读、单线程发号、可续跑）
src/bin/index_v2.rs     keyspace → tantivy 索引（按 id 区间并行读）
src/bin/check_v2.rs     keyspace 自检
src/bin/compare_v2.rs   keyspace 逐条对拍
src/bin/main.rs         HTTP 服务（页面 + API）
src/{extract,model,query,tantivy,controller,config}.rs
static/ templates/      页面
tools/                  验收与运维脚本（含 licenses.py 生成第三方许可清单）
v1/                     冻结的 v1 二进制 + 配置（不入库）
```
