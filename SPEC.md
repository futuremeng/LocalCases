# Specification

What LocalCases must do, written before the code that does it. This file is also
the record of how the repository was produced: components marked
**reimplemented** were written against this specification and not against another
project's sources; components marked **carried over** were written for the same
author's earlier tool and contain no third-party code.

## 1. Purpose

A user has their own corpus of court judgments as CSV files. They want to search
it on their own machine: keyword search in Chinese, exact filters, counts by
court/year/type, and a desktop window. No network service, no shared corpus, no
account.

## 2. Import

* Input: a directory of source files. Accept ZIP archives whose members are CSV,
  and loose CSV files, with no packaging step for a user's own export.
* Columns are identified by header name, not position. The 15 columns of the
  original export and their common English/alternate spellings are recognized; an
  unrecognizable header must abort that file with a clear error rather than import
  empty rows; a missing column yields an empty value; an extra column is ignored.
* Stored values are byte-identical to the source, markup included. No stripping,
  no re-wrapping, no entity games.
* Identity: a row is identified by the document its link names. Re-importing an
  updated export must not create a second copy of a document that is already
  stored, and must not renumber documents that are already stored.
* Rows without a usable identity are still importable, get a positional key that
  cannot collide with another row, and are counted.
* A run that is interrupted resumes where it stopped without replaying rows into
  the counters twice.
* Ids are small integers, stable, and handed out in a deterministic order: running
  the import with different parallelism produces a byte-identical library.
* Counters describe reality: rows seen, kept, duplicates, empty bodies, rows
  without identity, date-parse failures, body length totals. A user must be able
  to see whether their corpus is dirty.
* Re-running the import of a corpus that is already imported changes nothing.

## 3. Index

* Full-text: Chinese tokenization, a stop-word list that is deliberately small —
  legal terms a searcher types (原告, 被告, 判决, 合同, 纠纷) must stay searchable.
  Words longer than a token threshold are junk and dropped.
* Every keyword search is a conjunction: two terms mean both.
* Identifiers (案号, 案件名称) rank above prose; a case number typed into the box
  finds that case first.
* Exact layer: values that are filtered or aggregated (court, region, cause, type,
  procedure, procedure group/kind, source, statute, court code) are indexed as
  single terms with column access, next to the tokenized fields rather than in
  place of them, so adding filters never changes existing keyword results.
* Numeric layer: year/month/day, judgment and publication dates as day numbers
  (unknown = a sentinel that is still countable), case year/sequence, party and
  statute counts, body length, has-text, has-markup.
* Sorting by relevance, by judgment date, or by id; cursor pagination by id must
  stay cheap however deep the page is.
* Facet counts are computed over the same query as the hits, including the error
  bound of approximate terms aggregations.
* An index built by an earlier version of this format must open and answer
  unchanged; the field names, analyzer chain and options are the on-disk contract.

## 4. Query API

Local HTTP, JSON only, no HTML rendering anywhere in the engine.

* `GET /api/search` — hits + `search_meta` (+ `facets` when `group_by` names
  groups). Parameters: keyword, offset, sort, the exact filters, date ranges,
  text-length bounds, `id_gt` cursor, facet groups and size.
* `GET /api/facets` — the same query, buckets instead of documents.
* `GET /api/case/{id}` — the stored row verbatim plus its derived facts. The
  engine returns text; the caller decides how to display it.
* `GET /api/export.csv` — the same query as a download, capped by a configured
  limit.
* `GET /api/health` — the service is up, how many documents are indexed, the
  contract it speaks (`version`, `schema`), and the `corpus_digest` a finished
  import recorded: one SHA-256 over every stored record in ascending id order,
  each entry framed by its key and the row's length, so insertion order,
  compaction and index rebuilds cannot move it while one changed byte must.
  A library predating the digest answers `null` — the absence is the answer,
  never a hash computed at request time. So a consumer can refuse a mismatch
  and pin the corpus snapshot it measured.
* A filter value that cannot be parsed is a client error, never a silently
  widened query. Unknown parameters are ignored, so older clients keep working.
* Full-width/half-width and simplified/traditional spellings find each other.

## 5. Exposure and safety

* Loopback by default. Nothing listens on a routable address unless the operator
  asks for it, and doing so without a token is logged as a warning.
* A shared secret (`x-localcases-token`) gates the API when configured: without
  it, any page open in the user's browser could read the whole library off
  loopback. The desktop shell always configures one.
* So a consumer installed next to us can find that per-run token, a running
  service publishes `<state dir>/localcases.json` — mode 0600, written through a
  private temporary, removed on a clean exit. It carries `pid` because a killed
  process leaves the file behind: a consumer must confirm the process is alive
  before trusting the token in it.
* The webview is restricted to the loopback origins the shell actually binds.
* Requests time out; responses are compressed.
* A machine with no room for the corpus may run a forwarder instead: the same
  loopback address and token gate in front, the library somewhere else. It swaps
  the loopback token for the upstream one, serves one request per connection, and
  returns exactly the bytes the upstream sent — it never rewrites a response. It
  speaks plain HTTP without TLS, so it is for a network the operator controls;
  beyond that, a tunnel is the answer. Anything but `http://host:port` is refused
  rather than guessed at, and an upstream that closes without answering is an
  error, not an empty page. Its gate excepts exactly one request: the browser's
  CORS preflight, which no browser will attach a token to, and which the service
  answers in its CORS layer — above that service's own gate.
* A library is memory-mapped and written by one process: it cannot sit on a share
  two machines mount, and it may only be copied while closed.
* The corpus directory is never committed, never uploaded, never sent anywhere.
* Importing is an act by the user, who is responsible for having a lawful basis to
  process the personal data inside judgments. The application must say so.

## 6. Desktop

* Tauri shell; the engine is linked into the app and served on a loopback port
  from a fixed range, with a token generated per run.
* The front-end is plain HTML/CSS/JS with no build step, and must never build
  markup out of a corpus value: a judgment containing HTML cannot inject content.
* The shell owns no query logic: one implementation of search and exposure, in the
  engine.
* `LOCALCASES_REMOTE_API` (with `LOCALCASES_UPSTREAM_TOKEN`) starts the same
  window against another machine's service: no engine is opened locally, the
  loopback service forwards, and the front-end is untouched.

## 7. Verification (how a change is allowed to land)

* Importing the reference corpus again must produce a library identical
  entry-for-entry to the reference library.
* A fresh index of that library must answer a fixed query set with the same
  totals, cursors and facet buckets as the reference build.
* Counters, filters, facets and sorting are cross-checked against numbers
  recomputed from the source CSV files, not against a golden file.
* A recorded `corpus_digest` is re-derived from every record on every `check`
  run: a digest that disagrees with the records — or records whose digest was
  never recorded — fail the run.
* The API's internal consistency (facet bucket vs. filter total within the
  reported error bound, cursor paging vs. offset paging, export cap) is checked on
  every run.
* Unit tests cover header mapping, identity extraction, date and case-number
  parsing, procedure splitting and the token gate.
* The version a bundle announces is the version the service reports: the shell's
  build script reads `tauri.conf.json`, its own manifest and the engine's, and
  refuses to build when the three differ — `/api/health` answers with the
  engine's number, and §4 lets a consumer refuse a contract it does not speak.

### What a run actually reports, and the one expected difference

On a 989,517-row corpus imported twice — once by this author's earlier tool, once
here — `compare` finds the two libraries identical entry for entry, and the query
fingerprint over a fresh index of each finds 31 of 32 checks identical. The one
difference is required by §3 rather than tolerated: that earlier tool's stop-word
list contained 原告, 被告 and 判决, so in its build a search for 原告 returned 0
documents. Here the stop-word list holds function words only, and the same queries
return 93,342, 119,287 and (both terms) 91,940. Any query naming one of those words
therefore differs between the two builds *by design*, and the fingerprint tool will
keep reporting it.

The storage layout — which values go into the value log, how large those files are
— is this project's own choice and deliberately not the earlier tool's. It changes
the shape of the files, not the entries a library holds, which is what `compare`
checks.

## 8. Bundled datasets

* Data is bundled only where it is an official document published for public use,
  carries no personal data the publisher did not itself publish, and is small
  enough for a reader to check by hand. Three corpora qualify, and they qualify
  on three different grounds:
  `data/guiding-cases` — the SPC's guiding cases, whose parties the publisher
  anonymises (某), so they ship whole;
  `data/gazette-cases` — the SPC Gazette's selected judgments, which print
  身份证号 and 住所地 because a judgment is written to identify the parties, so
  the citation and 裁判摘要 ship and the body stays in `local_data/`;
  `data/procuratorate-cases` — the SPP's guiding cases, which name real parties
  in the title and nothing that identifies them to a stranger, so these ship
  whole too. A fourth dataset qualifies on a fourth ground, and the reason is
  written where the rule is read: `data/liang-jiecai-incident` is an overseas
  incident fact file (梁杰财案, Brooklyn 2026) assembled from six media articles
  cross-checked against each other — no 文书 behind it, so it keeps per-record
  article URLs, runs the same publish gate, and carries a five-state annotation
  (多源一致/单源确认/多源冲突/转述待核/缺失) that records a source conflict as
  two claims with `resolved: false` instead of resolving it; 案号, 裁判日期 and
  法律依据 stay empty because no source publishes any of the three. What the
  sources published about the victim's family stays in `local_data/`. A user's
  own judgment corpus is never bundled.
* A dataset is a build product, never a hand-edited file: a tool under `tools/`
  produces every byte of it from the source site and records, per record, the
  source URL, the fetch time and the hash of the page it was read from.
* Every stored column states its origin: verbatim from the source, derived under
  a written rule, or empty because the source does not publish that fact. A
  derived value that lands in a filterable column must be reproducible from the
  text; anything that would have to be guessed stays empty.
* `manifest.json` is the contract — file hashes, record and section counts, the
  gaps, and the patterns a publish gate looks for. `tools/check_dataset.py`
  re-checks a dataset against it and reads the expected CSV header out of the
  importer's own `COLUMNS` table, so a dataset cannot drift away from what
  `convert` accepts. A publish gate's patterns are named in the manifest as
  well, so the generator that gates a write and the checker that confirms the
  gate read one definition: defined twice they drift, and one program then
  calls a corpus clean under the same name the other calls it dirty. A corpus
  may still name the checker's built-in set instead — the Gazette corpus was
  gated with it, and that set is held here on purpose so the promise can be
  confirmed from the files alone, on a machine that never ran the builder.
* Importing a bundled dataset must yield a library `check` passes and an index
  that answers keyword search; the measured numbers live in the dataset README,
  and CI runs the import of every bundled corpus, not only of the first one.

## 9. Provenance

| component | status |
| --- | --- |
| `src/model.rs`, `src/extract.rs`, `src/query.rs` | carried over (own work) |
| `src/bin/convert.rs`, `index.rs`, `check.rs`, `compare.rs` | carried over (own work); extended here for loose CSV and aliased headers |
| `tools/*.py` | carried over (own work) |
| `tools/crawl_guiding_cases.py`, `tools/check_dataset.py` | written for this project |
| `data/guiding-cases/` | built by that crawler from court.gov.cn; the text is the publisher's, the structure and provenance are this project's |
| `tools/build_gazette_cases.py`, `tools/crawl_procuratorate_cases.py` | written for this project |
| `data/gazette-cases/`, `local_data/gazette-cases/` | built by that builder from a CC0 compilation of Gazette documents, which are themselves outside copyright (著作权法 第五条); every record keeps the gongbao.court.gov.cn URL it came from |
| `data/procuratorate-cases/` | built by that crawler from the batch pages on spp.gov.cn; the text is the publisher's, the structure and provenance are this project's |
| `tools/build_liang_jiecai_incident.py` | written for this project |
| `data/liang-jiecai-incident/`, `local_data/liang-jiecai-incident/` | built by that generator from a six-article media ledger cross-checked 2026-12-10; no 文书 is quoted, every record keeps the article URL it was read from and its publication timestamp |
| `tools/build_gongwang_private_settlement.py`, `tools/check_gongwang_suite.py` | written for this project |
| `docs/gongwang-fieldwork/语料模板.md`, `docs/gongwang-fieldwork/采集规范.md` | written for this project — 田野采集扩展（batch-5 起）：S3 口述件对象化、双记不覆盖、元纪律延伸 |
| `data/gongwang-private-settlement/` | built by that generator from its raw/batch-*.json ledger blocks (batch 1, 2026-12-28; 田野批 5 试填样例 2026-12-29); the 基线层 holds compute inputs only — the statutory baseline and 折价率 are recomputed from 《工亡待遇参数表》 in the sister OpenLawData repo, whose hash the manifest pins; every field carries an S1–S4 evidence grade, every record its 出处 and 采集日期 |
| `src/lib.rs`, `config.rs`, `search.rs`, `api.rs`, `server.rs`, `bin/serve.rs` | reimplemented from this specification |
| `stopwords.txt`, `ui/`, `desktop/`, this file | written for this project |

The library and index formats are deliberately compatible with the "v2" on-disk
format of the MPL-2.0 project this author's earlier tool belonged to, so a library
built there opens here. Compatibility is a property of the format: no source,
comment, string, help text, stop-word list or document from that project was
copied into this repository.

That was checked rather than asserted. The authorship of every file in the earlier
repository was read out of its history, which is what separates *carried over*
(this author's own files) from *reimplemented* (files the project's original author
wrote). The reimplemented files were then compared line by line against those
originals: no comment or prose line is shared with them, and the identical lines
that remain are derive/serde/cfg attributes, third-party API calls, and identifiers
the on-disk format forces (the partition names, the 15 stored column names). The
closest structural similarity of any reimplemented file is 34%; the stop-word list,
the README, the front-end and the desktop shell share nothing with the earlier
project at all.

