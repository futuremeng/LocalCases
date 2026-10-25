# cases

本地化裁判文书检索：把一份 CSV 语料转成可断点续跑的 keyspace + 索引，在本机跑一个带
结构化过滤、分面聚合和导出功能的搜索服务。全部数据留在你自己的磁盘上。

本仓库是 [cncases/cases](https://github.com/cncases/cases)（MPL-2.0）的分支：这一条线上
去掉了 v1 管线（HTML 正文、无结构化字段的老 keyspace），并且**不再分发数据集**。

## 许可与数据（先读这一节）

* **代码**：MPL-2.0，见 [LICENSE](./LICENSE)。静态链接进去的 440 个 crate 的许可清单见
  [LICENSES.third-party.md](./LICENSES.third-party.md)，由 `python3 tools/licenses.py`
  从 `Cargo.lock` 生成（`--check` 可以在 CI 里检查它是否过期）。依赖里没有不可规避的
  copyleft：`self_cell`（Apache-2.0 OR GPL-2.0）、`r-efi`（MIT OR Apache-2.0 OR LGPL-2.1）、
  `ryu`（Apache-2.0 OR BSL-1.0）都取宽松侧；剩下的 MPL-2.0 / CDLA-Permissive-2.0 依赖
  只需保留声明。
* **数据**：本仓库不提供、也不再链接任何裁判文书数据集（原先的 `810air.torrent` 与 BT
  步骤已删除）。那份 102 GB 的语料是第三方对裁判文书网的批量抓取，文书里含自然人姓名、
  住址、联系方式等信息。请自行确认你获取和处理这些数据是否有合法依据（《个人信息保护法》
  《数据安全法》《网络数据安全管理条例》以及数据来源站点的服务条款），本仓库不为其来源、
  完整性或你的使用方式负责。
* 本项目与人民法院、裁判文书网以及 caseopen 项目均无关联。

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
