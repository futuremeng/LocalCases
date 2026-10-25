use bincode::{Decode, Encode};
pub use config::CONFIG;
pub use controller::{api_facets, api_search, case, help, search, style};
use fjall::{KvSeparationOptions, PartitionCreateOptions, PartitionHandle};
pub use model::CaseV2;
use scraper::Html;
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tantivy::Searcher;
pub use tantivy::Tan;

#[cfg(feature = "vsearch")]
use qdrant_client::Qdrant;

mod config;
mod controller;
pub mod extract;
pub mod model;
pub mod query;
mod tantivy;

/// Partition names of the v2 keyspace. Kept separate from the v1 `cases`
/// partition so the deployed service is never touched while v2 is built.
pub mod v2 {
    /// id -> `CaseV2` (all 15 raw columns, 全文 verbatim)
    pub const P_CASES: &str = "cases";
    /// id -> `extract::Derived` (typed/derived facts)
    pub const P_FIELDS: &str = "fields";
    /// doc_key -> id (identity + duplicate detection)
    pub const P_IDS: &str = "ids";
    /// "member/<zip>/<csv>" -> progress record, for resumable conversion
    pub const P_PROGRESS: &str = "progress";
    /// counters for the data-quality profile report
    pub const P_STATS: &str = "stats";
    /// single meta row: schema version, id counter, …
    pub const P_META: &str = "meta";
}

#[derive(Clone)]
pub struct AppState {
    pub db: PartitionHandle,
    pub searcher: Arc<Searcher>,
    #[cfg(feature = "vsearch")]
    pub qclient: Qdrant,
}

pub fn kv_sep_partition_option() -> PartitionCreateOptions {
    PartitionCreateOptions::default()
        .max_memtable_size(128_000_000)
        .with_kv_separation(
            KvSeparationOptions::default()
                .separation_threshold(750)
                .file_target_size(256_000_000),
        )
}

#[derive(Debug, Encode, Decode, Serialize, Deserialize)]
pub struct Case {
    #[serde(rename = "原始链接")]
    pub doc_id: String,
    #[serde(rename = "案号")]
    pub case_id: String,
    #[serde(rename = "案件名称")]
    pub case_name: String,
    #[serde(rename = "法院")]
    pub court: String,
    // #[serde(rename = "所属地区")]
    // pub region: String,
    #[serde(rename = "案件类型")]
    pub case_type: String,
    // #[serde(rename = "案件类型编码")]
    // case_type_code: String,
    // #[serde(rename = "来源")]
    // source: String,
    #[serde(rename = "审理程序")]
    pub procedure: String,
    #[serde(rename = "裁判日期")]
    pub judgment_date: String,
    #[serde(rename = "公开日期")]
    pub public_date: String,
    #[serde(rename = "当事人")]
    pub parties: String,
    #[serde(rename = "案由")]
    pub cause: String,
    #[serde(rename = "法律依据")]
    pub legal_basis: String,
    #[serde(rename = "全文")]
    pub full_text: String,
}

pub fn remove_html_tags(html: &str) -> String {
    let document = Html::parse_document(html);
    document.root_element().text().collect::<Vec<_>>().join(" ")
}
