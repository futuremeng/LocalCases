//! v2 conversion: raw CSV rows -> immutable L0 records + derived L1 records.
//!
//! Differences from `convert` (v1), all of them correctness fixes:
//! - ids come from an `ids` partition keyed by the document's `docId`, not from
//!   `fs::read_dir` traversal order, so ids are stable across runs and adding a
//!   zip later never renumbers existing documents;
//! - duplicate `docId`s are detected and skipped instead of silently becoming
//!   separate documents;
//! - `全文` is stored verbatim (v1 wrapped every whitespace token in `<p>…</p>`,
//!   which is why the text layer had to be un-tagged again at query time);
//! - all 15 CSV columns are kept (v1 dropped 所属地区 / 案件类型编码 / 来源);
//! - progress is checkpointed per CSV member inside the same atomic batch as the
//!   data, so an interrupted run resumes exactly where it stopped;
//! - per-member manifest rows and data-quality counters are recorded.

use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::PathBuf;

use bincode::config::standard;
use bincode::{Decode, Encode};
use cases::extract;
use cases::v2::*;
use cases::{CONFIG, CaseV2, kv_sep_partition_option};
use fjall::{Config, PartitionCreateOptions};
use tracing::{info, warn};
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt};

#[cfg(not(target_os = "windows"))]
#[global_allocator]
static GLOBAL: tikv_jemallocator::Jemalloc = tikv_jemallocator::Jemalloc;

/// Resume checkpoint + manifest entry for one CSV member.
#[derive(Debug, Clone, Default, Encode, Decode)]
struct MemberProgress {
    /// data rows consumed (never ahead of a committed batch)
    rows_done: u64,
    /// ids handed out to this member's kept records, in traversal order
    first_id: u32,
    last_id: u32,
    /// Counters for this member. They live inside the checkpoint, so they are
    /// only ever persisted together with the `rows_done` they describe: a crash
    /// rolls both back, a resume re-adds exactly what it replays.
    qual: Quality,
}

/// Data-quality counters, rolled up per source year for the report.
#[derive(Debug, Clone, Default, Encode, Decode)]
struct Quality {
    /// rows the reader handed us, including undecodable ones
    rows_seen: u64,
    /// rows successfully decoded
    rows: u64,
    csv_errors: u64,
    kept: u64,
    duplicates: u64,
    empty_text: u64,
    html_text: u64,
    bad_judgment_date: u64,
    bad_public_date: u64,
    no_case_year: u64,
    year_mismatch: u64,
    with_law_ref: u64,
    text_chars: u64,
    /// rows whose 原始链接 carries no usable docId at all
    no_doc_id: u64,
}

fn add_quality(a: &mut Quality, b: &Quality) {
    a.rows_seen += b.rows_seen;
    a.rows += b.rows;
    a.csv_errors += b.csv_errors;
    a.kept += b.kept;
    a.duplicates += b.duplicates;
    a.empty_text += b.empty_text;
    a.html_text += b.html_text;
    a.bad_judgment_date += b.bad_judgment_date;
    a.bad_public_date += b.bad_public_date;
    a.no_case_year += b.no_case_year;
    a.year_mismatch += b.year_mismatch;
    a.with_law_ref += b.with_law_ref;
    a.text_chars += b.text_chars;
    a.no_doc_id += b.no_doc_id;
}

fn main() {
    if std::env::args().any(|a| a == "--help" || a == "-h") {
        eprintln!(
            "usage: convert_v2 [config.toml]\n\
             Converts the raw CSV export into the v2 keyspace (L0 records, L1\n\
             derived records, stable ids, manifest, quality counters). Safe to\n\
             re-run: progress is checkpointed per CSV member."
        );
        return;
    }

    tracing_subscriber::registry()
        .with(tracing_subscriber::EnvFilter::new("info,fjall=warn"))
        .with(tracing_subscriber::fmt::layer())
        .init();

    convert(CONFIG.raw_data_path.as_deref().unwrap(), CONFIG.db.as_str());
}

fn convert(raw_path: &str, db_path: &str) {
    let started = std::time::Instant::now();

    let keyspace = Config::new(db_path)
        .max_write_buffer_size(512_000_000)
        .open()
        .unwrap();
    let cases = keyspace
        .open_partition(P_CASES, kv_sep_partition_option())
        .unwrap();
    let fields = keyspace
        .open_partition(P_FIELDS, kv_sep_partition_option())
        .unwrap();
    let ids = keyspace
        .open_partition(P_IDS, PartitionCreateOptions::default())
        .unwrap();
    let progress = keyspace
        .open_partition(P_PROGRESS, PartitionCreateOptions::default())
        .unwrap();
    let stats = keyspace
        .open_partition(P_STATS, PartitionCreateOptions::default())
        .unwrap();

    // Ids are monotonic, so the highest id stored in `cases` is the resume
    // point. Deriving it from the partition rather than only from `stats`
    // matters: `stats/next_id` is written when a run *finishes*, so a run that
    // is killed mid-way would otherwise restart at 1 and silently overwrite the
    // documents it already wrote.
    let stored_next_id = match stats.get(b"next_id").unwrap() {
        Some(v) => v.as_ref().try_into().ok().map(u32::from_be_bytes),
        None => None,
    };
    let highest_id = match cases.keys().next_back() {
        Some(Ok(k)) => k.as_ref().try_into().ok().map(u32::from_be_bytes),
        Some(Err(err)) => {
            warn!("cannot read the highest id from {P_CASES}: {err}");
            None
        }
        None => None,
    };
    let mut next_id = highest_id.map(|h| h + 1).unwrap_or(1);
    match stored_next_id {
        Some(s) if s == next_id => info!("resuming at id {next_id}"),
        Some(s) => warn!(
            "stats/next_id {s} disagrees with the stored ids (would use {next_id}); \
             using the stored ids to avoid re-issuing them"
        ),
        None if next_id > 1 => warn!("no stats/next_id checkpoint; resuming at id {next_id}"),
        None => info!("starting at id 1"),
    }

    // Deterministic traversal: sorted zip names, sorted member names within each
    // zip. v1 used whatever order the directory happened to return.
    let mut zips: Vec<PathBuf> = fs::read_dir(raw_path)
        .unwrap()
        .filter_map(|e| {
            let p = e.unwrap().path();
            (p.to_string_lossy().ends_with(".zip")).then_some(p)
        })
        .collect();
    zips.sort();
    info!("{} zip archives", zips.len());

    for zip_path in &zips {
        let zip_name = zip_path.file_name().unwrap().to_string_lossy().to_string();
        info!("converting {zip_name}");

        let file = fs::File::open(zip_path).unwrap();
        let mut archive = zip::ZipArchive::new(file).unwrap();

        let mut members: Vec<String> = Vec::new();
        for i in 0..archive.len() {
            let entry = archive.by_index(i).unwrap();
            // `zip` 9.x: `name()` returns `Result<Cow<'_, str>, ZipError>`.
            match entry.name() {
                Ok(name) if name.ends_with(".csv") => members.push(name.to_string()),
                Ok(_) => {}
                Err(err) => warn!("{zip_name}: skipping zip entry {i}: {err}"),
            }
        }
        members.sort();

        for member in members {
            let member_key = format!("{zip_name}/{member}");
            let mut prog = match progress.get(member_key.as_bytes()).unwrap() {
                Some(v) => {
                    bincode::decode_from_slice::<MemberProgress, _>(&v, standard())
                        .unwrap()
                        .0
                }
                None => MemberProgress::default(),
            };
            let entry = archive.by_name(&member).unwrap();
            let mut rdr = csv::ReaderBuilder::new()
                .has_headers(true)
                .flexible(true)
                .from_reader(entry);

            let mut batch = keyspace.batch();
            let mut pending: u64 = 0;
            // Keys inserted into the still-open batch are invisible to `ids.get`,
            // so duplicates inside a batch window have to be caught here — the
            // corpus really does contain adjacent identical rows.
            let mut batch_keys: HashSet<String> = HashSet::new();
            let mut row: u64 = 0;

            for record in rdr.deserialize() {
                row += 1;
                if row <= prog.rows_done {
                    continue;
                }
                prog.qual.rows_seen += 1;
                let case: CaseV2 = match record {
                    Ok(c) => c,
                    Err(err) => {
                        warn!("{member_key} row {row}: csv error {err}");
                        prog.qual.csv_errors += 1;
                        continue;
                    }
                };

                prog.qual.rows += 1;

                // Stable identity first: an already-seen docId keeps its original
                // id and the repeated row is dropped instead of duplicated. Rows
                // with no usable docId get a positional key (unique per source
                // row) — fjall rejects empty keys outright.
                let positional;
                let doc_key = {
                    let k = case.doc_key();
                    if k.is_empty() {
                        positional = format!("row/{member_key}#{row}");
                        prog.qual.no_doc_id += 1;
                        positional.as_str()
                    } else {
                        k
                    }
                };
                if ids.get(doc_key.as_bytes()).unwrap().is_some() || batch_keys.contains(doc_key) {
                    prog.qual.duplicates += 1;
                    continue;
                }

                // Quality counters describe the documents that are actually kept.
                let derived = extract::derive(&case);
                if derived.has_text {
                    prog.qual.text_chars += derived.text_len as u64;
                } else {
                    prog.qual.empty_text += 1;
                }
                if derived.has_html {
                    prog.qual.html_text += 1;
                }
                if derived.judgment_days < 0 {
                    prog.qual.bad_judgment_date += 1;
                }
                if derived.public_days < 0 {
                    prog.qual.bad_public_date += 1;
                }
                if derived.case_year == 0 {
                    prog.qual.no_case_year += 1;
                } else if let Some(jy) = case
                    .judgment_date
                    .get(..4)
                    .and_then(|s| s.parse::<u16>().ok())
                {
                    if jy != derived.case_year {
                        prog.qual.year_mismatch += 1;
                    }
                }
                if derived.law_count > 0 {
                    prog.qual.with_law_ref += 1;
                }

                let id = next_id;
                next_id += 1;
                batch.insert(&ids, doc_key.as_bytes(), id.to_be_bytes());
                batch_keys.insert(doc_key.to_string());

                batch.insert(
                    &cases,
                    id.to_be_bytes(),
                    bincode::encode_to_vec(&case, standard()).unwrap(),
                );
                batch.insert(
                    &fields,
                    id.to_be_bytes(),
                    bincode::encode_to_vec(&derived, standard()).unwrap(),
                );

                if prog.first_id == 0 {
                    prog.first_id = id;
                }
                prog.last_id = id;
                prog.rows_done = row;
                pending += 1;
                prog.qual.kept += 1;

                if pending >= 10_000 {
                    // The checkpoint travels in the same atomic batch as the rows
                    // it describes: a crash replays nothing and loses nothing.
                    batch.insert(
                        &progress,
                        member_key.as_bytes(),
                        bincode::encode_to_vec(&prog, standard()).unwrap(),
                    );
                    batch.commit().unwrap();
                    pending = 0;
                    // Committed keys are now visible through `ids.get`.
                    batch_keys.clear();
                    batch = keyspace.batch();
                }
            }

            // Flush whatever is left, checkpoint included.
            batch.insert(
                &progress,
                member_key.as_bytes(),
                bincode::encode_to_vec(&prog, standard()).unwrap(),
            );
            batch.commit().unwrap();

            info!(
                "{member_key}: rows {} kept {} dup {} empty_text {} ({}s)",
                prog.rows_done,
                prog.qual.kept,
                prog.qual.duplicates,
                prog.qual.empty_text,
                started.elapsed().as_secs()
            );
        }
        info!("done {zip_name}");
    }

    // Roll the per-member checkpoints up into the report. Reading them back from
    // the keyspace instead of an in-memory map keeps the numbers complete even
    // when a run was interrupted and resumed.
    let mut per_year: BTreeMap<String, Quality> = BTreeMap::new();
    let mut total = Quality::default();
    let mut members = 0u64;
    for entry in progress.iter() {
        // fjall 2.x iterates over (key, value) pairs.
        let (key, value) = entry.unwrap();
        let key = String::from_utf8_lossy(key.as_ref()).to_string();
        let prog = bincode::decode_from_slice::<MemberProgress, _>(value.as_ref(), standard())
            .unwrap()
            .0;
        let year = key
            .split('/')
            .next()
            .map(year_of)
            .unwrap_or_else(|| "unknown".to_string());
        add_quality(per_year.entry(year).or_default(), &prog.qual);
        add_quality(&mut total, &prog.qual);
        members += 1;
    }

    let mut batch = keyspace.batch();
    batch.insert(&stats, b"next_id", next_id.to_be_bytes());
    for (year, q) in &per_year {
        batch.insert(
            &stats,
            format!("year/{year}").as_bytes(),
            bincode::encode_to_vec(q, standard()).unwrap(),
        );
    }
    batch.insert(
        &stats,
        b"total",
        bincode::encode_to_vec(&total, standard()).unwrap(),
    );
    batch.commit().unwrap();

    for (year, q) in &per_year {
        info!(
            "year {year}: rows {} kept {} dup {} empty_text {} html {} no_doc_id {} \
             no_case_year {} law_ref {} chars {}",
            q.rows,
            q.kept,
            q.duplicates,
            q.empty_text,
            q.html_text,
            q.no_doc_id,
            q.no_case_year,
            q.with_law_ref,
            q.text_chars
        );
    }
    info!(
        "DONE members {members} rows {} parsed {} csv_errors {} kept {} dup {} no_doc_id {} \
         empty_text {} html {} bad_jdate {} bad_pdate {} no_case_year {} year_mismatch {} \
         law_ref {} chars {} next_id {next_id} in {}s",
        total.rows,
        total.rows_seen,
        total.csv_errors,
        total.kept,
        total.duplicates,
        total.no_doc_id,
        total.empty_text,
        total.html_text,
        total.bad_judgment_date,
        total.bad_public_date,
        total.no_case_year,
        total.year_mismatch,
        total.with_law_ref,
        total.text_chars,
        started.elapsed().as_secs()
    );
}

/// `2013年.zip` / `裁判文书2020年(1).zip` -> `2020`; unparseable -> `unknown`.
fn year_of(zip_name: &str) -> String {
    let digits: String = zip_name.chars().filter(|c| c.is_ascii_digit()).collect();
    match digits.get(..4) {
        Some(y) if y.len() == 4 => y.to_string(),
        _ => "unknown".to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::year_of;

    #[test]
    fn extracts_zip_years() {
        assert_eq!(year_of("2013年.zip"), "2013");
        assert_eq!(year_of("裁判文书2020年(1).zip"), "2020");
        assert_eq!(year_of("no-year.zip"), "unknown");
    }
}
