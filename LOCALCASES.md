# LocalCases：第 2 步的切割清单

第 1 步（本分支 `localcases`）已经把 v1 管线和语料分发入口删掉了。现在的归属统计
（`git blame` 按作者行数，fork base `27b11b91`）：

| | 行数 | 占比 |
| --- | --- | --- |
| 本分支 tracked 代码 | 7,232 | 100% |
| 我写的（`be_loving`） | 5,462 | 75.6% |
| 上游写的（`cncases`） | 1,766 | 24.4% |

MPL-2.0 是**文件级** copyleft：只要一个文件源自上游，即便里面 912/1,301 行是我重写的，
整个文件仍是 Covered Software。所以要让 LocalCases 换许可（Apache-2.0），必须**整文件
替换**下面这些上游起源的文件——删掉上游的行不算脱钩。

## 必须重写的 Rust（≈655 行）

| 文件 | 上游行 | 重写时要复现的行为（规格，不是抄代码） |
| --- | --- | --- |
| `src/config.rs` | 31 | TOML 加载：`db`/`index_path`/`addr`/`raw_data_path`/`export_limit`/`max_results`/`page_facets`/`page_facet_size`/`index_with_full_text`；进程内单例 |
| `src/bin/main.rs` | 69 | 打开 fjall keyspace + `cases` 分区、打开 tantivy searcher、axum 路由 `/`、`/case/{id}`、`/style.css`、`/help.txt`、`/api/search`、`/api/facets`、zstd 压缩、10 s 超时、jemalloc |
| `src/lib.rs` | 66 | `AppState`、partition 名常量（已在 `v2 mod`，我的）、fjall 分区创建选项（memtable / kv-separation 阈值）——注意 v2 实测 kv-separation 不是收益点，可直接换成 convert_v2 的调优参数 |
| `src/tantivy.rs` | 103 | **索引格式必须和现有 `search_index_v2*` 兼容**：字段名与选项逐一对应（jieba 分词 + WithFreqsAndPositions、`id` STORED\|FAST、`*_s` raw/fast、数值 fast）、`case_id` boost 9 / `case_name` boost 3、`set_conjunction_by_default`、`ReloadPolicy::OnCommitWithDelay`、自定义停用词 + `stop-words` crate |
| `src/controller.rs` | 386 | 上游残留集中在：DTO/结构声明（`Case`/`CasePage`/`SearchPage`/`CaseData`/`SearchMeta`）、`case` 详情页 handler、`escape_html`/`render_text`、链接生成小工具（`keep`/`qs`/`paged`/`group_href`/`with_value`/`values_of`/`keep`）、`api_search` 外壳。查询构造/分面/游标/参数解析那些已经是我写的（`query.rs` 458 行、`facet_views`/`chips`/`label_of`/`bucket_key` 等） |

如果桌面端用 Tauri/Electron 自带 UI，`controller.rs` 里服务端渲染 HTML 的那一层（页面
handler、`templates/*.html`、`static/style.css`、`static/help.txt` ≈ 1,100 行上游内容）
**可以直接丢掉**，只保留 JSON API（`/api/search`、`/api/facets`）——上游残留就从 1,766 行
降到 ~655 行。

## 要换掉的数据文件

| 文件 | 上游行 | 替代 |
| --- | --- | --- |
| `stopwords.txt` | 201 | 已经依赖 `stop-words` crate（MIT）；再加自己的词表，或直接从 v2 语料统计高频低信息词 |
| `static/style.css` / `templates/*.html` / `static/help.txt` | 816 | 桌面端 UI 本来就要重画；API 说明改由 OpenAPI/文档生成 |

## 重写后怎么证明没跑偏

这套验收全是我写的工具，直接复用：

```bash
# 1. keyspace 不变：新代码读同一份 keyspace
target/check_v2 config_v2.toml                       # 8 项 PASS
# 2. 索引兼容：新 tantivy.rs 打开旧索引
target/index_v2 config_v2.toml                       # 重建到临时 index_path
# 3. 答案不变：与切割前指纹逐查询对拍
python3 tools/cmp_v2.py --base http://127.0.0.1:<新端口> --compare /tmp/fp_sample_old.json
# 4. 真值不变：拿 CSV 重算
python3 tools/verify_v2.py --base http://127.0.0.1:<新端口> --raw sample_data   # 43/43
python3 tools/spot_v2_api.py --base http://127.0.0.1:<新端口>                   # 34/34
python3 tools/ui_smoke.py --base http://127.0.0.1:<新端口> --year-from 2013 --year-to 2013
```

切割前的指纹存盘：`python3 tools/cmp_v2.py --base <切割前的服务> --dump fp_pre_cut.json`。

## 许可与数据

* 新仓库：`LICENSE` = Apache-2.0，加 `NOTICE`；`tools/licenses.py` 已能生成
  `LICENSES.third-party.md`（440 crate，无不可规避 copyleft），桌面安装包必须随带它。
* clean-room：按上表的规格写，不逐行对照上游源码；不复制上游的注释、错误字符串、
  `help.txt` 文案、`stopwords.txt` 词表、README 段落。先提 spec commit 再提实现。
* 不带语料。导入格式就是那 15 列 CSV/JSONL（缺列留空）；导入即视为用户声明有合法处理权。
* 桌面端默认本地处理、不外传；导入时可选脱敏（`当事人`/姓名/住址/电话/证件号 掩码），
  当前代码里没有任何脱敏逻辑，这是新增项。
* 名称用 LocalCases，界面与文档里声明与人民法院、裁判文书网、caseopen 项目无关联。
