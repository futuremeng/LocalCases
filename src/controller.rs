use askama::Template;
use axum::{
    Json,
    body::Body,
    extract::{Path, Query, State},
    http::{Response, StatusCode, header},
    response::{Html, IntoResponse},
};
use bincode::config::standard;
use indexmap::IndexSet;
use serde::Serialize;
use std::sync::LazyLock;
use tantivy::aggregation::AggregationCollector;
use tantivy::aggregation::agg_req::Aggregations;
use tantivy::collector::{Count, TopDocs};
use tantivy::query::{AllQuery, BooleanQuery, Occur};
use tantivy::schema::Value;
use tantivy::{DocAddress, Order, TantivyDocument};
use tracing::info;

#[cfg(feature = "vsearch")]
use serde::Deserialize;

#[cfg(feature = "vsearch")]
use std::sync::Mutex;

#[cfg(feature = "vsearch")]
use fastembed::{EmbeddingModel, TextEmbedding, TextInitOptions};

#[cfg(feature = "vsearch")]
use qdrant_client::{
    Qdrant,
    qdrant::{RecommendPointsBuilder, SearchPointsBuilder, point_id::PointIdOptions},
};

pub use crate::query::SearchParams as QuerySearch;

use crate::query::{SearchParams, Sort, aggs_json};
use crate::{CONFIG, Case, CaseV2, ServiceState as AppState};

static EXPORT_LIMIT: LazyLock<usize> = LazyLock::new(|| CONFIG.export_limit.unwrap_or(10000));
static MAX_RESULTS: LazyLock<usize> = LazyLock::new(|| CONFIG.max_results.unwrap_or(50000));

// ---- 案级 facet（2026-12-30 主人拍板，8500 万离线批处理产物，零索引重构）----
// case-groups.jsonl 每行 {case_group_id, members[doc_key], count}，由
// /mnt/data/gw_work/group_v2.py 离线生成；查询时 doc_key 经 ids 分区解析为
// 内部 id 后作为 Should 子句 AND 进过滤——不动 tantivy 索引一分一毫。
static CASE_GROUPS: LazyLock<std::collections::HashMap<String, Vec<String>>> =
    LazyLock::new(|| {
        let mut map = std::collections::HashMap::new();
        let Some(path) = CONFIG.case_group_map.as_deref() else {
            return map;
        };
        let Ok(text) = std::fs::read_to_string(path) else {
            info!("case_group_map {path} not readable; case_group facet off");
            return map;
        };
        for line in text.lines() {
            let Ok(v) = serde_json::from_str::<serde_json::Value>(line) else {
                continue;
            };
            if let (Some(g), Some(members)) = (v.get("case_group_id"), v.get("members")) {
                if let (Some(g), Some(members)) = (g.as_str(), members.as_array()) {
                    let keys: Vec<String> = members
                        .iter()
                        .filter_map(|m| m.as_str().map(str::to_owned))
                        .collect();
                    if !keys.is_empty() {
                        map.insert(g.to_owned(), keys);
                    }
                }
            }
        }
        info!("case_group facet: {} groups loaded", map.len());
        map
    });

/// doc_key → 内部 id（ids 分区，u32 大端）。与主进程共读同一 keyspace。
static CASE_GROUP_IDS: LazyLock<Option<fjall::Keyspace>> =
    LazyLock::new(|| fjall::Config::new(CONFIG.db.as_str()).open().ok());

/// Decode one record from the `cases` partition into the page shape. Records are
/// the v2 shape: all 15 raw columns with 全文 verbatim, so `doc_id` comes from
/// 原始链接 (the doc key).
fn decode_case(bytes: &[u8]) -> Case {
    let (c, _): (CaseV2, _) = bincode::decode_from_slice(bytes, standard()).unwrap();
    Case {
        doc_id: c.doc_key().to_string(),
        case_id: c.case_id,
        case_name: c.case_name,
        court: c.court,
        case_type: c.case_type,
        procedure: c.procedure,
        judgment_date: c.judgment_date,
        public_date: c.public_date,
        parties: c.parties,
        cause: c.cause,
        legal_basis: c.legal_basis,
        full_text: c.full_text,
    }
}

fn escape_html(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#39;"),
            _ => out.push(ch),
        }
    }
    out
}

/// v2 stores 全文 verbatim (no markup at all), so the detail page has to escape
/// it and rebuild the paragraph shape itself. v1 got its paragraphs from
/// `split_whitespace()` + `<p>…</p>` inside the stored text; the source has no
/// newlines, so the same split is reproduced here — view layer only.
fn render_text(raw: &str) -> String {
    raw.split_whitespace()
        .map(escape_html)
        .collect::<Vec<_>>()
        .join("<br>\n")
}

#[derive(Template)]
#[template(path = "case.html", escape = "none")]
pub struct CasePage {
    id: u32,
    case: Case,
    enable_similar: bool,
    similar_cases: Vec<(u32, String, String)>,
}

#[cfg(feature = "vsearch")]
#[derive(Debug, Deserialize)]
pub struct QueryCase {
    #[cfg(feature = "vsearch")]
    with_similar: Option<bool>,
}

pub async fn case(
    #[cfg(feature = "vsearch")] Query(params): Query<QueryCase>,
    State(state): State<AppState>,
    Path(id): Path<u32>,
) -> impl IntoResponse {
    info!("id: {}", id);
    if let Some(v) = state.db.get(id.to_be_bytes()).unwrap() {
        let mut case = decode_case(&v);
        case.parties = case.parties.trim_matches(',').replace(',', "，");
        case.legal_basis = case.legal_basis.trim_matches(',').replace(',', "，");
        // 全文 is stored verbatim: escape it and rebuild the paragraph shape.
        case.full_text = render_text(case.full_text.trim());

        #[allow(unused_mut)]
        let mut enable_similar = false;
        #[allow(unused_mut)]
        let mut similar_cases = Vec::new();
        #[cfg(feature = "vsearch")]
        {
            let mut with_similar = params.with_similar.unwrap_or(false);
            if !case.case_type.starts_with("刑事") {
                with_similar = false;
            } else {
                enable_similar = true;
            }

            if with_similar {
                let now = std::time::Instant::now();
                let similar_ids = similar(id, &state.qclient).await;

                for sid in similar_ids {
                    if let Some(v) = state.db.get(sid.to_be_bytes()).unwrap() {
                        let (scase, _): (Case, _) =
                            bincode::decode_from_slice(&v, standard()).unwrap();
                        similar_cases.push((sid, scase.case_name, scase.case_id));
                    }
                }
                let elapsed = now.elapsed().as_secs_f32();
                info!(
                    "similar id: {}, found {} similar cases, elapsed: {}s",
                    id,
                    similar_cases.len(),
                    elapsed
                );
            }
        }

        let case = CasePage {
            id,
            case,
            enable_similar,
            similar_cases,
        };
        into_response(&case)
    } else {
        (StatusCode::NOT_FOUND, "Not found").into_response()
    }
}

#[derive(Template)]
#[template(path = "search.html")]
pub struct SearchPage {
    search_meta: SearchMeta,
    cases: Vec<CaseData>,
    /// structured layer only: current filter values, active chips, facet
    /// sidebar and the links that carry the filters along
    form: FilterForm,
    chips: Vec<Chip>,
    groups: Vec<FacetGroup>,
    prev_href: String,
    next_href: String,
    cursor_href: String,
    export_href: String,
    clear_href: String,
}

#[cfg(feature = "vsearch")]
static MODEL: LazyLock<Mutex<TextEmbedding>> = LazyLock::new(|| {
    let modle = match CONFIG.embedding_model {
        2 => EmbeddingModel::BGELargeZHV15,
        _ => EmbeddingModel::BGESmallZHV15,
    };
    let model =
        TextEmbedding::try_new(TextInitOptions::new(modle).with_show_download_progress(true))
            .unwrap();
    Mutex::new(model)
});

#[derive(Serialize)]
struct SearchMeta {
    offset: usize,
    search: String,
    search_type: String,
    limit: usize,
    total: usize,
    export: bool,
    enable_vsearch: bool,
    /// true when the index carries the structured (schema v2) fields
    structured: bool,
}

/// Default facet groups for the HTML page. Cheap ones only: a `law` facet costs
/// ~2.5 s over the full corpus, so it appears only when `group_by=law` names it
/// or the config asks for it (`page_facets`).
const DEFAULT_PAGE_FACETS: &[&str] = &["court", "year", "case_type", "procedure_group"];

static PAGE_FACETS: LazyLock<Vec<String>> = LazyLock::new(|| match CONFIG.page_facets.as_ref() {
    Some(v) if !v.is_empty() => v.clone(),
    _ => DEFAULT_PAGE_FACETS
        .iter()
        .map(|g| (*g).to_string())
        .collect(),
});

/// Buckets per facet group on the search page (the API default stays 20).
static PAGE_FACET_SIZE: LazyLock<usize> = LazyLock::new(|| {
    CONFIG
        .page_facet_size
        .unwrap_or(8)
        .clamp(1, crate::query::MAX_FACET_SIZE)
});

/// Percent-encode one query-string value. Every generated link goes through
/// this: askama HTML-escapes `&`/`%`/`+`, which does not make them safe *in a
/// URL*, and Chinese facet keys must be encoded to survive at all.
fn pct(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char)
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// Keep one raw query-string parameter if it actually carries a value.
fn keep(params: &mut Vec<(String, String)>, key: &'static str, raw: Option<&String>) {
    if let Some(v) = raw.map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) {
        params.push((key.to_string(), v));
    }
}

/// The parameters that must survive into every link on the page. `offset` and
/// `id_gt` are deliberately left out: paging links set them themselves, and
/// carrying an id cursor into an offset link mixes two kinds of cursor.
fn page_params(p: &SearchParams) -> Vec<(String, String)> {
    let mut out = Vec::new();
    keep(&mut out, "search", p.search.as_ref());
    keep(&mut out, "search_type", p.search_type.as_ref());
    keep(&mut out, "court", p.court.as_ref());
    keep(&mut out, "region", p.region.as_ref());
    keep(&mut out, "cause", p.cause.as_ref());
    keep(&mut out, "case_type", p.case_type.as_ref());
    keep(&mut out, "case_type_code", p.case_type_code.as_ref());
    keep(&mut out, "procedure", p.procedure.as_ref());
    keep(&mut out, "procedure_group", p.procedure_group.as_ref());
    keep(&mut out, "procedure_kind", p.procedure_kind.as_ref());
    keep(&mut out, "source", p.source.as_ref());
    keep(&mut out, "law", p.law.as_ref());
    keep(&mut out, "court_code", p.court_code.as_ref());
    keep(&mut out, "year_from", p.year_from.as_ref());
    keep(&mut out, "year_to", p.year_to.as_ref());
    keep(&mut out, "date_from", p.date_from.as_ref());
    keep(&mut out, "date_to", p.date_to.as_ref());
    keep(&mut out, "pub_from", p.pub_from.as_ref());
    keep(&mut out, "pub_to", p.pub_to.as_ref());
    keep(&mut out, "has_text", p.has_text.as_ref());
    keep(&mut out, "has_html", p.has_html.as_ref());
    keep(&mut out, "min_text_len", p.min_text_len.as_ref());
    keep(&mut out, "max_text_len", p.max_text_len.as_ref());
    keep(&mut out, "sort", p.sort.as_ref());
    // how many buckets to show is a display preference: after clicking "更多",
    // picking a facet or paging must not silently drop back to the default
    let size = p.size.map(|s| s.to_string());
    keep(&mut out, "size", size.as_ref());
    out
}

/// Replace (or, with `None`, drop) one parameter as a whole.
fn overridden(
    params: &[(String, String)],
    key: &str,
    value: Option<&str>,
) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = params.iter().filter(|(k, _)| k != key).cloned().collect();
    if let Some(v) = value.filter(|v| !v.is_empty()) {
        out.push((key.to_string(), v.to_string()));
    }
    out
}

fn qs(params: &[(String, String)]) -> String {
    if params.is_empty() {
        return "/".to_owned();
    }
    format!(
        "/?{}",
        params
            .iter()
            .map(|(k, v)| format!("{k}={}", pct(v)))
            .collect::<Vec<_>>()
            .join("&")
    )
}

/// Buckets per facet group for one request: what the caller asked for, clamped,
/// or `page_default` (the page's configured value, 20 for the bare API).
fn effective_facet_size(p: &SearchParams, page_default: usize) -> usize {
    p.size
        .unwrap_or(page_default)
        .clamp(1, crate::query::MAX_FACET_SIZE)
}

fn paged(params: &[(String, String)], offset: usize) -> String {
    qs(&overridden(params, "offset", Some(&offset.to_string())))
}

/// One filter parameter may carry several values of the same field: the API
/// reads a comma as OR, so the page keeps exactly one parameter per field with
/// a comma-joined list instead of duplicating the key.
fn split_values(v: &str) -> Vec<&str> {
    v.split(',')
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .collect()
}

fn values_of(params: &[(String, String)], key: &str) -> Vec<String> {
    params
        .iter()
        .filter(|(k, _)| k == key)
        .flat_map(|(_, v)| split_values(v).into_iter().map(str::to_owned))
        .collect()
}

/// Add or drop one value inside a field's parameter list.
fn with_value(
    params: &[(String, String)],
    key: &str,
    value: &str,
    add: bool,
) -> Vec<(String, String)> {
    let mut vals = values_of(params, key);
    if add {
        if !vals.iter().any(|v| v == value) {
            vals.push(value.to_owned());
        }
    } else {
        vals.retain(|v| v != value);
    }
    let mut out: Vec<(String, String)> = params.iter().filter(|(k, _)| k != key).cloned().collect();
    if !vals.is_empty() {
        out.push((key.to_owned(), vals.join(",")));
    }
    out
}

/// `year` is a numeric field, so one year bucket means a from/to pair; every
/// other group ORs the clicked value into its own parameter.
fn group_href(group: &str, key: &str, params: &[(String, String)]) -> String {
    if group == "year" {
        let p = overridden(params, "year_from", Some(key));
        qs(&overridden(&p, "year_to", Some(key)))
    } else {
        qs(&with_value(params, group, key, true))
    }
}

fn group_selected(group: &str, key: &str, params: &[(String, String)]) -> bool {
    if group == "year" {
        ["year_from", "year_to"]
            .iter()
            .all(|k| params.iter().any(|(pk, v)| pk == k && v == key))
    } else {
        values_of(params, group).iter().any(|v| v == key)
    }
}

/// Drop a whole group (both year bounds, or the one comma-separated list).
fn group_clear_href(group: &str, params: &[(String, String)]) -> String {
    if group == "year" {
        let p = overridden(params, "year_from", None);
        qs(&overridden(&p, "year_to", None))
    } else {
        qs(&overridden(params, group, None))
    }
}

fn label_of(key: &str) -> String {
    let named = match key {
        "search" => "关键词",
        "court" => "法院",
        "region" => "地区",
        "cause" => "案由",
        "case_type" => "案件类型",
        "case_type_code" => "类型码",
        "procedure" => "审理程序",
        "procedure_group" => "程序",
        "procedure_kind" => "程序细分",
        "source" => "来源",
        "law" => "法律",
        "court_code" => "法院代码",
        "year_from" | "year_to" => "年份",
        "date_from" | "date_to" => "裁判日期",
        "pub_from" | "pub_to" => "公开日期",
        "has_text" => "正文",
        "has_html" => "含标记",
        "min_text_len" | "max_text_len" => "字数",
        "sort" => "排序",
        _ => "",
    };
    if named.is_empty() {
        key.to_owned()
    } else {
        named.to_owned()
    }
}

/// Current filter values, for refilling the form.
#[derive(Debug, Default)]
pub struct FilterForm {
    pub court: String,
    pub cause: String,
    pub case_type: String,
    pub procedure_group: String,
    pub source: String,
    pub law: String,
    pub year_from: String,
    pub year_to: String,
    pub date_from: String,
    pub date_to: String,
    pub has_text: String,
    pub min_text_len: String,
    pub sort: String,
}

impl FilterForm {
    fn of(p: &SearchParams) -> FilterForm {
        let get = |v: &Option<String>| v.clone().unwrap_or_default();
        FilterForm {
            court: get(&p.court),
            cause: get(&p.cause),
            case_type: get(&p.case_type),
            procedure_group: get(&p.procedure_group),
            source: get(&p.source),
            law: get(&p.law),
            year_from: get(&p.year_from),
            year_to: get(&p.year_to),
            date_from: get(&p.date_from),
            date_to: get(&p.date_to),
            has_text: get(&p.has_text),
            min_text_len: get(&p.min_text_len),
            sort: get(&p.sort),
        }
    }
}

/// One active filter, removable.
#[derive(Debug)]
pub struct Chip {
    pub label: String,
    pub value: String,
    pub href: String,
}

#[derive(Debug)]
pub struct FacetBucket {
    pub key: String,
    pub count: u64,
    pub href: String,
    /// already the active filter for this group, so the link removes it again
    pub selected: bool,
    /// this count may be off by up to the group's error bound
    pub approximate: bool,
}

#[derive(Debug)]
pub struct FacetGroup {
    pub name: String,
    pub label: String,
    pub buckets: Vec<FacetBucket>,
    pub error_bound: u64,
    pub other: u64,
    pub more_href: String,
    pub fewer_href: String,
}

fn bucket_key(b: &serde_json::Value) -> Option<String> {
    if let Some(s) = b.get("key_as_string").and_then(|v| v.as_str()) {
        return Some(s.to_owned());
    }
    if let Some(s) = b.get("key").and_then(|v| v.as_str()) {
        return Some(s.to_owned());
    }
    b.get("key")
        .and_then(|v| v.as_f64())
        .map(|f| format!("{}", f as i64))
}

/// The aggregation output becomes the sidebar. `groups` is the order the page
/// asked for, so the sidebar order is ours rather than the JSON map's.
fn facet_views(
    facets: &serde_json::Value,
    groups: &[String],
    params: &[(String, String)],
    size: usize,
) -> Vec<FacetGroup> {
    let mut out = Vec::new();
    for name in groups {
        let Some(obj) = facets.get(name) else {
            continue;
        };
        let error_bound = obj
            .get("doc_count_error_upper_bound")
            .and_then(|v| v.as_u64())
            .unwrap_or(0);
        let other = obj
            .get("sum_other_doc_count")
            .and_then(|v| v.as_u64())
            .unwrap_or(0);
        let buckets: Vec<FacetBucket> = obj
            .get("buckets")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|b| {
                        let key = bucket_key(b)?;
                        let selected = group_selected(name, &key, params);
                        Some(FacetBucket {
                            approximate: error_bound > 0,
                            href: if selected {
                                // clicking a value that is already chosen drops
                                // just that value, not the whole field
                                qs(&with_value(params, name, &key, false))
                            } else {
                                group_href(name, &key, params)
                            },
                            selected,
                            count: b.get("doc_count").and_then(|v| v.as_u64()).unwrap_or(0),
                            key,
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        if buckets.is_empty() {
            continue;
        }
        out.push(FacetGroup {
            // relative to what is on screen now, so the toggle still makes
            // sense whatever `page_facet_size` the config asks for
            fewer_href: qs(&overridden(
                params,
                "size",
                Some(&((size / 2).max(1)).to_string()),
            )),
            more_href: qs(&overridden(
                params,
                "size",
                Some(
                    &(size.saturating_mul(6))
                        .min(crate::query::MAX_FACET_SIZE)
                        .to_string(),
                ),
            )),
            name: name.clone(),
            label: label_of(name).to_owned(),
            error_bound,
            other,
            buckets,
        });
    }
    out
}

/// Active filters as removable chips; `year_from`/`year_to` become one range.
fn chips(params: &[(String, String)]) -> Vec<Chip> {
    let mut out: Vec<Chip> = Vec::new();
    for (k, v) in params {
        if matches!(
            k.as_str(),
            "search" | "search_type" | "sort" | "size" | "year_from" | "year_to"
        ) {
            continue;
        }
        for value in split_values(v) {
            out.push(Chip {
                label: label_of(k),
                value: value.to_owned(),
                href: qs(&with_value(params, k, value, false)),
            });
        }
    }
    let bound = |k: &str| {
        params
            .iter()
            .find(|(pk, _)| pk == k)
            .map(|(_, v)| v.clone())
            .unwrap_or_else(|| "…".to_owned())
    };
    if params
        .iter()
        .any(|(k, _)| k == "year_from" || k == "year_to")
    {
        out.push(Chip {
            label: "年份".to_owned(),
            value: format!("{}–{}", bound("year_from"), bound("year_to")),
            href: group_clear_href("year", params),
        });
    }
    out
}

/// The JSON endpoints: facets only when the caller asked for them.
async fn search_cases(
    query: Query<QuerySearch>,
    state: State<AppState>,
) -> Result<(Vec<CaseData>, SearchMeta, Option<serde_json::Value>), (StatusCode, String)> {
    let (cases, meta, facets, _) = search_cases_inner(query, state, false).await?;
    Ok((cases, meta, facets))
}

/// The one implementation behind `/api/search`, `/api/facets` and the HTML page.
/// `page_facets` is what the HTML page sets: default facet groups even when the
/// caller named none, so one pass answers list + counts + buckets.
async fn search_cases_inner(
    Query(input): Query<QuerySearch>,
    State(state): State<AppState>,
    page_facets: bool,
) -> Result<
    (
        Vec<CaseData>,
        SearchMeta,
        Option<serde_json::Value>,
        Vec<String>,
    ),
    (StatusCode, String),
> {
    let now = std::time::Instant::now();
    let mut offset = input.offset.unwrap_or_default();
    if offset > *MAX_RESULTS {
        offset = *MAX_RESULTS
    }
    let search = input.search.clone().unwrap_or_default();
    let export = input.export.unwrap_or_default();
    let search_type =
        if cfg!(feature = "vsearch") && input.search_type.as_deref() == Some("vsearch") {
            "vsearch".to_owned()
        } else {
            "keyword".to_owned()
        };
    let limit = if export { *EXPORT_LIMIT } else { 20 };
    // Structured layer. Bad filter input is a client error, never a silent
    // widening of the query.
    let filters = input.filters().map_err(|e| (StatusCode::BAD_REQUEST, e))?;
    let mut groups = input.groups();
    if groups.is_empty() && page_facets && state.searcher.structured.is_some() {
        groups = PAGE_FACETS.clone();
    }
    let facet_size = effective_facet_size(&input, if page_facets { *PAGE_FACET_SIZE } else { 20 });
    // Sorting by a fast field only exists on schema v2 indexes.
    let sort = if state.searcher.structured.is_some() {
        input.sort()
    } else {
        Sort::Relevance
    };
    let mut ids: IndexSet<u32> = IndexSet::with_capacity(20);
    let mut total = 0;
    let mut facets: Option<serde_json::Value> = None;
    // A structured-only request (no keyword) is a real query: filters, facet
    // groups and explicit sorting must all trigger it. vsearch still needs text.
    // 案级 facet（2026-12-30 主人拍板，零索引重构）：case_group 是独立取件
    // 路径——离线批处理映射 gid→doc_keys，经 ids 分区解析为内部 id 后直接
    // 取件分页，不经 tantivy 查询（id 字段 STORED|FAST 未索引，TermQuery
    // 走不通；独立路径与关键字/过滤不叠加，带关键字时 400）。
    if let Some(gid) = input.case_group.as_deref() {
        if !search.trim().is_empty() || !filters.is_empty() {
            return Err((
                StatusCode::BAD_REQUEST,
                "case_group cannot combine with search/filters (v1)".to_owned(),
            ));
        }
        if !CASE_GROUPS.contains_key(gid) {
            return Err((StatusCode::BAD_REQUEST, format!("unknown case_group {gid}")));
        }
        let members = CASE_GROUPS.get(gid).unwrap();
        let keyspace = CASE_GROUP_IDS.as_ref().ok_or((
            StatusCode::SERVICE_UNAVAILABLE,
            "ids partition unavailable".to_owned(),
        ))?;
        let ids_part = keyspace
            .open_partition(crate::v2::P_IDS, fjall::PartitionCreateOptions::default())
            .map_err(|e| (StatusCode::SERVICE_UNAVAILABLE, e.to_string()))?;
        let mut set: Vec<u32> = Vec::with_capacity(members.len());
        for key in members {
            if let Ok(Some(v)) = ids_part.get(key.as_bytes()) {
                if let Ok(b) = v.as_ref().try_into() {
                    set.push(u32::from_be_bytes(b));
                }
            }
        }
        set.sort_unstable();
        total = set.len();
        ids = set.into_iter().skip(offset).take(limit).collect();
    } else if !search.trim().is_empty()
        || (!filters.is_empty() || !groups.is_empty() || input.sort.is_some())
            && search_type == "keyword"
    {
        let search = fast2s::convert(&search);
        if search_type == "keyword" {
            let searcher = state.searcher.reader.searcher();
            let keyword: Box<dyn tantivy::query::Query> = if search.trim().is_empty() {
                Box::new(AllQuery)
            } else {
                state.searcher.query_parser.parse_query_lenient(&search).0
            };
            // Filters are AND'ed onto the keyword query, so the ranking of the
            // surviving documents is exactly the v1 ranking.
            let query: Box<dyn tantivy::query::Query> =
                match (&state.searcher.structured, filters.is_empty()) {
                    (Some(fields), false) => {
                        let mut occurs = vec![(Occur::Must, keyword)];
                        occurs.extend(
                            filters
                                .clauses(fields)
                                .into_iter()
                                .map(|q| (Occur::Must, q)),
                        );
                        Box::new(BooleanQuery::new(occurs))
                    }
                    _ => keyword,
                };

            total = searcher.search(&query, &Count).unwrap();

            let docs: Vec<DocAddress> = match sort {
                Sort::Relevance => searcher
                    .search(
                        &query,
                        &TopDocs::with_limit(limit)
                            .and_offset(offset)
                            .order_by_score(),
                    )
                    .unwrap_or_default()
                    .into_iter()
                    .map(|(_score, addr)| addr)
                    .collect(),
                Sort::Date => searcher
                    .search(
                        &query,
                        &TopDocs::with_limit(limit)
                            .and_offset(offset)
                            .order_by_fast_field::<i64>("judgment_days", Order::Desc),
                    )
                    .unwrap_or_default()
                    .into_iter()
                    .map(|(_days, addr)| addr)
                    .collect(),
                Sort::Id => searcher
                    .search(
                        &query,
                        &TopDocs::with_limit(limit)
                            .and_offset(offset)
                            // Ascending: pairs with the `id_gt` cursor, which is
                            // how deep pagination/export is meant to walk the set.
                            .order_by_fast_field::<u64>("id", Order::Asc),
                    )
                    .unwrap_or_default()
                    .into_iter()
                    .map(|(_id, addr)| addr)
                    .collect(),
            };
            tracing::info!(docs = docs.len(), "case_group debug: docs collected");
            for doc_address in docs {
                if let Some(id) = searcher
                    .doc::<TantivyDocument>(doc_address)
                    .unwrap()
                    .get_first(state.searcher.id)
                    .unwrap()
                    .as_u64()
                {
                    ids.insert(id as u32);
                }
            }

            if !groups.is_empty() {
                facets = Some(facets_for(&searcher, &query, &groups, facet_size)?);
            }
        } else {
            #[cfg(feature = "vsearch")]
            if search_type == "vsearch" {
                {
                    let query_vec = MODEL.lock().unwrap().embed(vec![&search], None).unwrap();
                    let client = state.qclient;
                    let search_limit = limit + offset;
                    total = search_limit;
                    if let Ok(search_result) = client
                        .search_points(
                            SearchPointsBuilder::new(
                                &CONFIG.collection_name,
                                query_vec.into_iter().next().unwrap(),
                                search_limit as u64,
                            )
                            .with_payload(false)
                            .limit(limit as u64)
                            .offset(offset as u64),
                        )
                        .await
                    {
                        for point in &search_result.result {
                            let id = point
                                .id
                                .as_ref()
                                .unwrap()
                                .point_id_options
                                .as_ref()
                                .unwrap();
                            if let PointIdOptions::Num(id) = id {
                                ids.insert(*id as u32);
                            }
                        }
                    } else {
                        tracing::error!("Qdrant search_points failed");
                    }
                }
            }
        }

        let elapsed = now.elapsed().as_secs_f32();
        if export {
            info!(
                "export {search_type} {search}, total:{total}, offset: {offset}, limit: {limit}, elapsed: {elapsed}s"
            );
        } else {
            info!(
                "search {search_type} {search}, total:{total}, offset: {offset}, limit: {limit}, elapsed: {elapsed}s "
            );
        }
    }

    let mut cases = Vec::with_capacity(ids.len());
    for id in ids {
        if let Some(v) = state.db.get(id.to_be_bytes()).unwrap() {
            let case = decode_case(&v);
            let preview = case.full_text.trim().chars().take(240).collect::<String>();
            let case_data = CaseData {
                id,
                preview,
                doc_id: case.doc_id,
                case_id: case.case_id,
                case_name: case.case_name,
                court: case.court,
                case_type: case.case_type,
                procedure: case.procedure,
                judgment_date: case.judgment_date,
                public_date: case.public_date,
                parties: case.parties,
                cause: case.cause,
                legal_basis: case.legal_basis,
                full_text: case.full_text,
            };
            cases.push(case_data);
        }
    }

    let search_meta = SearchMeta {
        offset,
        search,
        search_type,
        total,
        export,
        limit,
        enable_vsearch: cfg!(feature = "vsearch"),
        structured: state.searcher.structured.is_some(),
    };

    Ok((cases, search_meta, facets, groups))
}

/// Run the requested `terms` aggregations over the very same query that produced
/// the hits, so facet counts always describe the filtered set.
fn facets_for(
    searcher: &tantivy::Searcher,
    query: &dyn tantivy::query::Query,
    groups: &[String],
    size: usize,
) -> Result<serde_json::Value, (StatusCode, String)> {
    let request = aggs_json(groups, size).map_err(|e| (StatusCode::BAD_REQUEST, e))?;
    let aggs: Aggregations =
        serde_json::from_value(request).map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
    let collector = AggregationCollector::from_aggs(aggs, Default::default());
    let result = searcher
        .search(query, &collector)
        .map_err(|e| (StatusCode::BAD_REQUEST, e.to_string()))?;
    serde_json::to_value(result).map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))
}

pub async fn search(query: Query<QuerySearch>, state: State<AppState>) -> impl IntoResponse {
    let params = query.0.clone();
    let carried = page_params(&params);
    let (cases, search_meta, facets, groups) = match search_cases_inner(query, state, true).await {
        Ok(outcome) => outcome,
        Err((code, message)) => {
            return (
                code,
                [(header::CONTENT_TYPE, "text/plain; charset=utf-8")],
                message,
            )
                .into_response();
        }
    };

    // export to csv
    if search_meta.export {
        let fname = format!(
            "{}_{}_{}_{}.csv",
            search_meta.search, search_meta.total, search_meta.limit, search_meta.offset
        );
        let body = Vec::new();
        let mut wtr = csv::Writer::from_writer(body);
        wtr.write_record([
            "id",
            "url",
            "case_id",
            "case_name",
            "court",
            "case_type",
            "procedure",
            "judgment_date",
            "public_date",
            "parties",
            "cause",
            "legal_basis",
            "full_text",
        ])
        .unwrap();
        for case in &cases {
            wtr.write_record([
                &case.id.to_string(),
                &case.doc_id,
                &case.case_id,
                &case.case_name,
                &case.court,
                &case.case_type,
                &case.procedure,
                &case.judgment_date,
                &case.public_date,
                &case.parties.trim_matches(',').replace(',', "，"),
                &case.cause,
                &case.legal_basis.trim_matches(',').replace(',', "，"),
                &case.full_text,
            ])
            .unwrap();
        }
        wtr.flush().unwrap();

        let headers = [
            (header::CONTENT_TYPE, "text/csv; charset=utf-8"),
            (
                header::CONTENT_DISPOSITION,
                &format!("attachment; filename={fname}"),
            ),
        ];
        return (headers, wtr.into_inner().unwrap()).into_response();
    }

    // Every link on the page carries the active filters; the old page lost them
    // because the hrefs were spelled out from `search`/`offset` alone.
    let offset = search_meta.offset;
    let cursor_href = cases
        .last()
        .map(|c| {
            let p = overridden(&carried, "sort", Some("id"));
            qs(&overridden(&p, "id_gt", Some(&c.id.to_string())))
        })
        .unwrap_or_default();
    let export_params = overridden(&carried, "export", Some("true"));
    let export_params = overridden(
        &export_params,
        "offset",
        Some(&search_meta.offset.to_string()),
    );
    let only_query: Vec<(String, String)> = carried
        .iter()
        .filter(|(k, _)| k == "search" || k == "search_type")
        .cloned()
        .collect();

    let body = SearchPage {
        form: FilterForm::of(&params),
        chips: chips(&carried),
        groups: facets
            .as_ref()
            .map(|f| {
                facet_views(
                    f,
                    &groups,
                    &carried,
                    effective_facet_size(&params, *PAGE_FACET_SIZE),
                )
            })
            .unwrap_or_default(),
        prev_href: if offset >= 20 {
            paged(&carried, offset - 20)
        } else {
            String::new()
        },
        next_href: paged(&carried, offset + 20),
        cursor_href,
        export_href: qs(&export_params),
        clear_href: qs(&only_query),
        search_meta,
        cases,
    };
    into_response(&body)
}

pub async fn api_search(query: Query<QuerySearch>, state: State<AppState>) -> impl IntoResponse {
    match search_cases(query, state).await {
        Ok((cases, search_meta, facets)) => {
            let search_data = SearchData {
                search_meta,
                cases,
                facets,
            };
            Json(search_data).into_response()
        }
        Err((code, message)) => {
            (code, Json(serde_json::json!({ "error": message }))).into_response()
        }
    }
}

/// Count-only endpoint: the same filters and keyword, but buckets instead of
/// documents. `group_by=court,year` returns one terms aggregation per group.
/// GET /api/case_groups — 案级 facet 的清单面：按成员数降序列出案组（离线批处理
/// 产物 case-groups.jsonl，2026-12-30）。size 默认 20，上限 1000。
pub async fn api_case_groups(
    Query(input): Query<crate::query::CaseGroupsQuery>,
) -> impl IntoResponse {
    let size = input.size.unwrap_or(20).clamp(1, 1000);
    let mut rows: Vec<(String, usize)> = CASE_GROUPS
        .iter()
        .map(|(g, m)| (g.clone(), m.len()))
        .collect();
    rows.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    Json(serde_json::json!({
        "total_groups": rows.len(),
        "groups": rows.iter().take(size).map(|(g, c)| serde_json::json!({
            "case_group_id": g, "count": c})).collect::<Vec<_>>(),
    }))
}

pub async fn api_facets(query: Query<QuerySearch>, state: State<AppState>) -> impl IntoResponse {
    match search_cases(query, state).await {
        Ok((_, search_meta, facets)) => Json(serde_json::json!({
            "search_meta": search_meta,
            "facets": facets.unwrap_or(serde_json::Value::Null),
        }))
        .into_response(),
        Err((code, message)) => {
            (code, Json(serde_json::json!({ "error": message }))).into_response()
        }
    }
}

#[derive(Serialize)]
pub struct CaseData {
    id: u32,
    preview: String,
    doc_id: String,
    case_id: String,
    case_name: String,
    court: String,
    case_type: String,
    procedure: String,
    judgment_date: String,
    public_date: String,
    parties: String,
    cause: String,
    legal_basis: String,
    full_text: String,
}

#[derive(Serialize)]
pub struct SearchData {
    search_meta: SearchMeta,
    cases: Vec<CaseData>,
    /// terms aggregations, present only when `group_by` was requested
    #[serde(skip_serializing_if = "Option::is_none")]
    facets: Option<serde_json::Value>,
}

pub async fn style() -> impl IntoResponse {
    let headers = [
        (header::CONTENT_TYPE, "text/css"),
        (
            header::CACHE_CONTROL,
            "public, max-age=1209600, s-maxage=86400",
        ),
    ];

    (headers, include_str!("../static/style.css"))
}

pub async fn help() -> impl IntoResponse {
    let headers = [
        (header::CONTENT_TYPE, "text/plain; charset=utf-8"),
        (
            header::CACHE_CONTROL,
            "public, max-age=1209600, s-maxage=86400",
        ),
    ];

    (headers, include_bytes!("../static/help.txt").as_slice())
}

fn into_response<T: Template>(t: &T) -> Response<Body> {
    match t.render() {
        Ok(body) => Html(body).into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

#[cfg(feature = "vsearch")]
pub async fn similar(id: u32, qclient: &Qdrant) -> Vec<u32> {
    let mut ids = Vec::with_capacity(10);
    if let Ok(rsp) = qclient
        .recommend(RecommendPointsBuilder::new(&CONFIG.collection_name, 10).add_positive(id as u64))
        .await
    {
        for point in &rsp.result {
            if let Some(id) = point.id.as_ref().unwrap().point_id_options.as_ref()
                && let PointIdOptions::Num(id) = id
            {
                ids.push(*id as u32);
            }
        }
    } else {
        tracing::error!("Qdrant recommend {id} failed");
    }
    ids
}

#[cfg(test)]
mod render_tests {
    use super::*;

    #[test]
    fn escapes_markup_so_stored_text_cannot_inject() {
        let out = render_text("<script>alert(1)</script> 原告&被告");
        assert!(!out.contains("<script"), "{out}");
        assert!(
            out.contains("&lt;script&gt;alert(1)&lt;/script&gt;"),
            "{out}"
        );
        assert!(out.contains("原告&amp;被告"), "{out}");
    }

    #[test]
    fn rebuilds_paragraph_shape_with_br() {
        // The source column has no newlines: whitespace separates the lines.
        assert_eq!(
            render_text("成都市青羊区人民法院\n民事判决书"),
            "成都市青羊区人民法院<br>\n民事判决书"
        );
        // runs of spaces/newlines collapse, surrounding whitespace is dropped
        assert_eq!(render_text("  a   b \n c  "), "a<br>\nb<br>\nc");
        assert_eq!(render_text(""), "");
    }

    #[test]
    fn quotes_and_apostrophes_are_escaped() {
        let out = render_text("说\"好\"的'人'");
        assert_eq!(out, "说&quot;好&quot;的&#39;人&#39;");
    }
}

#[cfg(test)]
mod ui_tests {
    use super::*;

    #[test]
    fn percent_encodes_values_so_filters_survive() {
        assert_eq!(pct("合同"), "%E5%90%88%E5%90%8C");
        assert_eq!(pct("a&b c"), "a%26b%20c");
        assert_eq!(pct("k-1.0_2~3"), "k-1.0_2~3");
    }

    #[test]
    fn clicking_a_second_value_ors_it_into_the_same_parameter() {
        let p = vec![
            ("search".to_string(), "合同".to_string()),
            ("court".to_string(), "旧法院".to_string()),
        ];
        let h = group_href("court", "慈溪市人民法院", &p);
        // one parameter, comma-joined: the API reads a comma as OR
        assert_eq!(h.matches("court=").count(), 1, "{h}");
        assert!(h.starts_with("/?search=%E5%90%88%E5%90%8C&court="), "{h}");
        assert!(h.contains("%2C"), "{h}");
        let back = overridden(&[("court".to_string(), "A,B".to_string())], "court", None);
        assert!(back.is_empty());
        assert_eq!(
            values_of(&[("court".to_string(), "A, B,".to_string())], "court").len(),
            2
        );
    }

    #[test]
    fn a_year_bucket_becomes_a_from_to_pair() {
        let p = vec![("search".to_string(), "借款".to_string())];
        assert_eq!(
            group_href("year", "2020", &p),
            "/?search=%E5%80%9F%E6%AC%BE&year_from=2020&year_to=2020"
        );
        let both = overridden(
            &overridden(&p, "year_from", Some("2020")),
            "year_to",
            Some("2020"),
        );
        assert!(group_selected("year", "2020", &both));
        assert!(!group_selected(
            "year",
            "2020",
            &overridden(&p, "year_from", Some("2020"))
        ));
        let cleared = group_clear_href("year", &both);
        assert!(!cleared.contains("year_"), "{cleared}");
    }

    #[test]
    fn facet_view_keeps_counts_and_marks_approximate_buckets() {
        let j = serde_json::json!({
            "court": {
                "buckets": [
                    {"key": "北京市朝阳区人民法院", "doc_count": 243266},
                    {"key": "上海市浦东新区人民法院", "doc_count": 395914}
                ],
                "doc_count_error_upper_bound": 4,
                "sum_other_doc_count": 83620465
            },
            "year": {
                "buckets": [{"key": 2020.0, "doc_count": 2910500}],
                "doc_count_error_upper_bound": 0,
                "sum_other_doc_count": 0
            }
        });
        let groups = vec!["court".to_string(), "year".to_string()];
        let p = vec![("search".to_string(), "借款".to_string())];
        let views = facet_views(&j, &groups, &p, 8);
        assert_eq!(views.len(), 2, "sidebar order follows the request");
        assert_eq!(views[0].buckets[0].count, 243266);
        assert!(views[0].buckets[0].approximate);
        assert_eq!(views[0].other, 83620465);
        assert_eq!(views[1].buckets[0].key, "2020", "numeric keys stay plain");
        assert!(!views[1].buckets[0].approximate);
    }

    #[test]
    fn a_selected_bucket_link_drops_just_that_value() {
        let j = serde_json::json!({"court": {
            "buckets": [{"key": "A", "doc_count": 1}],
            "doc_count_error_upper_bound": 0,
            "sum_other_doc_count": 0
        }});
        let groups = vec!["court".to_string()];
        let p = vec![("court".to_string(), "A".to_string())];
        let v = facet_views(&j, &groups, &p, 8);
        assert!(v[0].buckets[0].selected);
        assert_eq!(v[0].buckets[0].href, "/");

        let c = chips(&vec![
            ("search".to_string(), "合同".to_string()),
            ("court".to_string(), "A".to_string()),
        ]);
        assert_eq!(c.len(), 1, "the keyword is not a chip");
        assert_eq!(c[0].label, "法院");
        assert_eq!(c[0].href, "/?search=%E5%90%88%E5%90%8C");
    }

    #[test]
    fn several_values_of_one_group_each_get_a_chip_and_can_be_removed_alone() {
        let j = serde_json::json!({"court": {
            "buckets": [{"key": "A", "doc_count": 1}, {"key": "B", "doc_count": 2}],
            "doc_count_error_upper_bound": 0,
            "sum_other_doc_count": 0
        }});
        let groups = vec!["court".to_string()];
        let p = vec![("court".to_string(), "A,B".to_string())];
        let v = facet_views(&j, &groups, &p, 8);
        assert!(
            v[0].buckets.iter().all(|b| b.selected),
            "both values are active"
        );
        let a = v[0].buckets.iter().find(|b| b.key == "A").unwrap();
        assert!(a.href.contains("court=B"), "{}", a.href);
        let c = chips(&p);
        assert_eq!(c.len(), 2, "one chip per value");
        assert!(c[0].href.contains("court=B") && c[1].href.contains("court=A"));
        assert_eq!(
            chips(&vec![("court".to_string(), "A,B".to_string())]).len(),
            2
        );
    }

    #[test]
    fn a_chosen_facet_size_survives_into_every_link() {
        let mut p = SearchParams::default();
        p.search = Some("合同".to_owned());
        p.size = Some(48);
        let c = page_params(&p);
        assert!(c.iter().any(|(k, v)| k == "size" && v == "48"), "{c:?}");
        assert!(paged(&c, 20).contains("size=48"), "paging keeps it");
        assert!(
            facet_views(
                &serde_json::json!({"court": {
                    "buckets": [{"key": "A", "doc_count": 1}],
                    "doc_count_error_upper_bound": 0,
                    "sum_other_doc_count": 0
                }}),
                &vec!["court".to_string()],
                &c,
                48
            )[0]
            .more_href
            .contains("size=288"),
            "更多 is relative to the size on screen"
        );
        assert!(
            chips(&c).is_empty(),
            "facet size is not a filter, so no chip"
        );
    }

    #[test]
    fn year_bounds_render_as_one_chip() {
        let c = chips(&vec![
            ("year_from".to_string(), "2015".to_string()),
            ("year_to".to_string(), "2016".to_string()),
        ]);
        assert_eq!(c.len(), 1);
        assert_eq!(c[0].value, "2015–2016");
        assert_eq!(c[0].href, "/");
    }
}
