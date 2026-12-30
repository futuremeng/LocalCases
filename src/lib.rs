use fjall::{Keyspace, KvSeparationOptions, PartitionCreateOptions, PartitionHandle};
use std::sync::Arc;

pub use config::CONFIG;
pub use model::CaseV2;
pub use search::{Search, Searcher};

pub mod api;
pub mod config;
pub mod digest;
pub mod discovery;
pub mod extract;
pub mod model;
pub mod proxy;
pub mod query;
pub mod search;
pub mod server;

/// The contract this build speaks: the on-disk library/index layout and the
/// JSON API fields that go with it. `serve` reports it in `/api/health` and in
/// the discovery file, so a consumer can refuse a mismatched contract instead
/// of mis-parsing fields. Bump it when a stored field changes meaning.
pub const SCHEMA: u32 = 2;

/// The fjall partitions a LocalCases library is made of. These strings are
/// on-disk format: changing one means migrating existing libraries.
pub mod v2 {
    /// id -> the imported row: all 15 source columns, 全文 kept verbatim
    pub const P_CASES: &str = "cases";
    /// id -> derived facts (dates as day numbers, court codes, procedure groups,
    /// statute list, text statistics)
    pub const P_FIELDS: &str = "fields";
    /// source document key -> id; identity, duplicate detection, id reuse
    pub const P_IDS: &str = "ids";
    /// per-CSV progress records, so an interrupted import resumes where it stopped
    pub const P_PROGRESS: &str = "progress";
    /// counters behind the import report (rows, kept, duplicates, empty 全文, …)
    pub const P_STATS: &str = "stats";
    /// single meta row: schema version, id counter, …（100 系 8500 万服务约定）
    pub const P_META: &str = "meta";
}

/// The service state. `library` is declared last on purpose: Rust drops
/// struct fields in declaration order, and fjall tears a keyspace's file-handle
/// table (plus its background threads) down when the last `Keyspace` clone goes
/// away. A state that held only partition handles aborted on the first read
/// that needed a segment file, with `should acquire file handle` from lsm-tree.
#[derive(Clone)]
pub struct AppState {
    /// `P_CASES`
    pub records: PartitionHandle,
    /// `P_FIELDS`
    pub derived: PartitionHandle,
    /// `P_STATS`: the import report. `/api/health` reads the recorded corpus
    /// digest from here and never computes it itself.
    pub stats: PartitionHandle,
    pub searcher: Arc<Searcher>,
    /// Keeps the partitions usable; see the note above.
    pub library: Keyspace,
}

/// Create options for the two large partitions. A judgment row runs to tens of
/// kilobytes, so anything above a kilobyte is written to the value log and the
/// LSM tree is left holding keys plus small pointers — much less tree data to
/// rewrite every time compaction runs. The 1 KiB cut-off is above almost all of
/// the derived records, so the small fields a facet or detail page wants stay
/// next to the key instead of costing a second read.
pub fn record_partition_options() -> PartitionCreateOptions {
    PartitionCreateOptions::default()
        .max_memtable_size(192_000_000)
        .with_kv_separation(
            KvSeparationOptions::default()
                .separation_threshold(1_024)
                .file_target_size(128_000_000),
        )
}

// ── 100 系 8500 万服务面（2026-12-30 两仓合一并入；与语料系共存于一个 lib）──
pub mod controller;
pub mod tantivy;

pub use controller::{api_case_groups, api_facets, api_search, case, help, search, style};
pub use tantivy::Tan;

#[cfg(feature = "vsearch")]
use qdrant_client::Qdrant;

use bincode::{Decode, Encode};
use serde::{Deserialize, Serialize};

/// 8500 万服务的进程状态（100 系 main.rs/controller.rs 用）。原名 AppState，
/// 与语料系 AppState 撞名，改名 ServiceState——controller.rs/main.rs 的
/// `use crate::{AppState…}` 已就地改 `ServiceState as AppState`。
#[derive(Clone)]
pub struct ServiceState {
    pub db: PartitionHandle,
    pub searcher: Arc<tantivy::Searcher>,
    #[cfg(feature = "vsearch")]
    pub qclient: Qdrant,
}

/// 100 系 v2 分区写路径调优（convert_v2/index_v2 用）。
pub fn kv_sep_partition_option() -> PartitionCreateOptions {
    PartitionCreateOptions::default()
        .max_memtable_size(128_000_000)
        .with_kv_separation(
            KvSeparationOptions::default()
                .separation_threshold(750)
                .file_target_size(256_000_000),
        )
}

/// 一行原始文书（15 列原样）——100 系 controller 反序列化用，
/// 保留上游 cncases 的字段命名与注释掉的历史字段。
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
