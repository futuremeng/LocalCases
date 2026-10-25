//! v2 indexing: fjall_v2 (L0 + L1) -> tantivy schema v2.
//!
//! Builds the full-text fields exactly like schema v1 (same names, same jieba
//! analyzer, same boosts) *plus* raw+fast structured fields, so keyword result
//! counts stay comparable with the deployed index while filters and aggregations
//! become possible. Writes into a fresh directory (`index_path` in the config);
//! the deployed `search_index/` is never opened by this binary.

use bincode::config::standard;
use cases::extract::{self, Derived};
use cases::v2::*;
use cases::{CONFIG, CaseV2, Tan, kv_sep_partition_option};
use fjall::Config;
use tantivy::TantivyDocument;
use tantivy::schema::Schema;
use tracing::info;
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt};

#[cfg(not(target_os = "windows"))]
#[global_allocator]
static GLOBAL: tikv_jemallocator::Jemalloc = tikv_jemallocator::Jemalloc;

type Field = tantivy::schema::Field;

/// Field handles the indexer needs.
struct Handles {
    id: Field,
    case_id: Field,
    case_name: Field,
    court: Field,
    case_type: Field,
    procedure: Field,
    judgment_date: Field,
    public_date: Field,
    parties: Field,
    cause: Field,
    legal_basis: Field,
    full_text: Field,
    year: Field,
    month: Field,
    day: Field,
    court_s: Field,
    region_s: Field,
    cause_s: Field,
    case_type_s: Field,
    case_type_code_s: Field,
    procedure_s: Field,
    procedure_group_s: Field,
    procedure_kind_s: Field,
    source_s: Field,
    law_s: Field,
    court_code_s: Field,
    judgment_days: Field,
    public_days: Field,
    case_year: Field,
    case_seq: Field,
    party_count: Field,
    law_count: Field,
    text_len: Field,
    has_text: Field,
    has_html: Field,
}

fn handles(schema: &Schema) -> Handles {
    let f = |name: &str| schema.get_field(name).expect("schema v2 field missing");
    Handles {
        id: f("id"),
        case_id: f("case_id"),
        case_name: f("case_name"),
        court: f("court"),
        case_type: f("case_type"),
        procedure: f("procedure"),
        judgment_date: f("judgment_date"),
        public_date: f("public_date"),
        parties: f("parties"),
        cause: f("cause"),
        legal_basis: f("legal_basis"),
        full_text: f("full_text"),
        year: f("year"),
        month: f("month"),
        day: f("day"),
        court_s: f("court_s"),
        region_s: f("region_s"),
        cause_s: f("cause_s"),
        case_type_s: f("case_type_s"),
        case_type_code_s: f("case_type_code_s"),
        procedure_s: f("procedure_s"),
        procedure_group_s: f("procedure_group_s"),
        procedure_kind_s: f("procedure_kind_s"),
        source_s: f("source_s"),
        law_s: f("law_s"),
        court_code_s: f("court_code_s"),
        judgment_days: f("judgment_days"),
        public_days: f("public_days"),
        case_year: f("case_year"),
        case_seq: f("case_seq"),
        party_count: f("party_count"),
        law_count: f("law_count"),
        text_len: f("text_len"),
        has_text: f("has_text"),
        has_html: f("has_html"),
    }
}

fn main() {
    if std::env::args().any(|a| a == "--help" || a == "-h") {
        eprintln!(
            "usage: index_v2 [config.toml]\n\
             Builds a schema-v2 tantivy index from the v2 keyspace. Requires\n\
             index_schema_version = 2 in the config."
        );
        return;
    }

    tracing_subscriber::registry()
        .with(tracing_subscriber::EnvFilter::new(
            "info,tantivy=warn,html5ever=error",
        ))
        .with(tracing_subscriber::fmt::layer())
        .init();

    if CONFIG.index_schema_version.unwrap_or(1) < 2 {
        panic!("config must set index_schema_version = 2 for index_v2");
    }

    let schema = Tan::schema();
    let h = handles(&schema);

    let index = Tan::index().unwrap();
    // A much larger heap than v1's 50 MB: fewer, bigger segments, far less
    // merging work at 85M documents. Indexing is parallel because the corpus is
    // built once and read forever; ~1 GiB arena per worker thread.
    let threads = std::thread::available_parallelism()
        .map(|n| n.get().clamp(1, 8))
        .unwrap_or(4);
    info!("indexing with {threads} worker threads, ~1 GiB each");
    let mut writer = index
        .writer_with_num_threads(threads, threads * 1_000_000_000)
        .unwrap();

    let keyspace = Config::new(&CONFIG.db)
        .max_write_buffer_size(512_000_000)
        .open()
        .unwrap();
    let cases = keyspace
        .open_partition(P_CASES, kv_sep_partition_option())
        .unwrap();
    let fields = keyspace
        .open_partition(P_FIELDS, kv_sep_partition_option())
        .unwrap();

    let started = std::time::Instant::now();
    let mut count: u64 = 0;

    for entry in cases.iter() {
        let (k, v) = entry.unwrap();
        let id = u32::from_be_bytes(k.as_ref().try_into().unwrap());
        let case: CaseV2 = bincode::decode_from_slice(&v, standard()).unwrap().0;
        let derived: Derived = match fields.get(k.as_ref()).unwrap() {
            Some(d) => bincode::decode_from_slice(&d, standard()).unwrap().0,
            None => {
                tracing::warn!("id {id}: derived record missing");
                Derived::default()
            }
        };

        let mut doc = TantivyDocument::default();
        doc.add_u64(h.id, id as u64);

        // ---- full-text layer: identical treatment to schema v1 ----
        // No HTML stripping here: 全文 is stored verbatim in the v2 keyspace.
        for (field, value) in [
            (h.case_id, case.case_id.as_str()),
            (h.case_name, case.case_name.as_str()),
            (h.court, case.court.as_str()),
            (h.case_type, case.case_type.as_str()),
            (h.procedure, case.procedure.as_str()),
            (h.judgment_date, case.judgment_date.as_str()),
            (h.public_date, case.public_date.as_str()),
            (h.parties, case.parties.as_str()),
            (h.cause, case.cause.as_str()),
            (h.legal_basis, case.legal_basis.as_str()),
        ] {
            if !value.is_empty() {
                doc.add_text(field, value);
            }
        }
        if CONFIG.index_with_full_text && derived.has_text {
            doc.add_text(h.full_text, case.full_text.trim());
        }

        // ---- v1-compatible numeric date parts ----
        let parts: Vec<&str> = case.judgment_date.split('-').collect();
        if let Some(y) = parts.first().and_then(|s| s.parse::<u64>().ok()) {
            doc.add_u64(h.year, y);
        }
        if let Some(m) = parts.get(1).and_then(|s| s.parse::<u64>().ok()) {
            doc.add_u64(h.month, m);
        }
        if let Some(d) = parts.get(2).and_then(|s| s.parse::<u64>().ok()) {
            doc.add_u64(h.day, d);
        }

        // ---- structured layer: exact terms + fast fields ----
        for (field, raw) in [
            (h.court_s, case.court.as_str()),
            (h.region_s, case.region.as_str()),
            (h.cause_s, case.cause.as_str()),
            (h.case_type_s, case.case_type.as_str()),
            (h.case_type_code_s, case.case_type_code.as_str()),
            (h.procedure_s, case.procedure.as_str()),
            (h.procedure_group_s, derived.procedure_group.as_str()),
            (h.procedure_kind_s, derived.procedure_kind.as_str()),
            (h.source_s, case.source.as_str()),
            (h.court_code_s, derived.court_code.as_str()),
        ] {
            // Index time trim keeps every stored term reachable through the query
            // string — the filter parser trims what it receives, so a value stored
            // with a stray leading newline (the corpus has a few, e.g. a 案件类型
            // cell that swallowed a line break) could never be filtered for, and
            // would show up as a mangled facet key. The keyspace keeps it verbatim.
            let value = raw.trim();
            if !value.is_empty() {
                doc.add_text(field, value);
            }
        }
        for law in extract::law_names(&case.legal_basis) {
            let law = law.trim();
            if !law.is_empty() {
                doc.add_text(h.law_s, law);
            }
        }

        // Days-since-epoch are written even when unknown (-1) so the unknown
        // bucket stays visible in histograms instead of silently vanishing.
        doc.add_i64(h.judgment_days, derived.judgment_days);
        doc.add_i64(h.public_days, derived.public_days);
        if derived.case_year != 0 {
            doc.add_u64(h.case_year, derived.case_year as u64);
        }
        if derived.case_seq != 0 {
            doc.add_u64(h.case_seq, derived.case_seq as u64);
        }
        doc.add_u64(h.party_count, derived.party_count as u64);
        doc.add_u64(h.law_count, derived.law_count as u64);
        doc.add_u64(h.text_len, derived.text_len as u64);
        doc.add_bool(h.has_text, derived.has_text);
        doc.add_bool(h.has_html, derived.has_html);

        writer.add_document(doc).unwrap();
        count += 1;

        if count % 500_000 == 0 {
            writer.commit().unwrap();
            info!("{count} indexed, {}s", started.elapsed().as_secs());
        }
    }

    writer.commit().unwrap();
    let reader = index.reader().unwrap();
    info!(
        "Total {count} documents, {} segments, {}s",
        reader.searcher().segment_readers().len(),
        started.elapsed().as_secs()
    );
}
