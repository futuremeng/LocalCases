//! v2 ingest ledger: which CSV members are in the keyspace, with what quality.
//!
//! Reads the same `progress` partition `convert_v2` checkpoints into and diffs
//! it against the traversal plan (sorted zips, sorted members) it would build.
//! Prints one row per zip member plus a per-zip rollup, and a final summary:
//! rows/kept/dup totals and whether they add up to the corpus row count.
//!
//! usage: ledger_v2 [config.toml] [--json]

use std::fs;
use std::path::{Path, PathBuf};

use bincode::config::standard;
use bincode::{Decode, Encode};
use fjall::Config;
use localcases::CONFIG;
use localcases::v2::{P_PROGRESS, P_STATS};

/// Mirrors `convert_v2::MemberProgress` — bincode field order must match.
#[derive(Debug, Clone, Default, Encode, Decode)]
struct MemberProgress {
    rows_done: u64,
    first_id: u32,
    last_id: u32,
    qual: Quality,
}

/// Mirrors `convert_v2::Quality`.
#[derive(Debug, Clone, Default, Encode, Decode)]
struct Quality {
    rows_seen: u64,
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
    no_doc_id: u64,
}

fn add(a: &mut Quality, b: &Quality) {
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

struct Member {
    zip: String,
    member: String,
    key: String,
}

fn plan(raw_path: &Path) -> Vec<Member> {
    let mut zips: Vec<PathBuf> = fs::read_dir(raw_path)
        .unwrap()
        .filter_map(|e| {
            let p = e.unwrap().path();
            p.to_string_lossy().ends_with(".zip").then_some(p)
        })
        .collect();
    zips.sort();
    let mut out = Vec::new();
    for zip_path in &zips {
        let zip_name = zip_path.file_name().unwrap().to_string_lossy().to_string();
        let file = fs::File::open(zip_path).unwrap();
        let mut archive = zip::ZipArchive::new(file).unwrap();
        let mut members: Vec<String> = Vec::new();
        for i in 0..archive.len() {
            let entry = archive.by_index(i).unwrap();
            if let Ok(name) = entry.name() {
                if name.ends_with(".csv") {
                    members.push(name.to_string());
                }
            }
        }
        members.sort();
        for member in members {
            out.push(Member {
                zip: zip_name.clone(),
                key: format!("{zip_name}/{member}"),
                member,
            });
        }
    }
    out
}

fn main() {
    let json = std::env::args().any(|a| a == "--json");
    let raw_path = CONFIG
        .raw_data_path
        .as_deref()
        .expect("raw_data_path in config");
    let progress_keys = {
        let keyspace = Config::new(CONFIG.db.as_str()).open().unwrap();
        let progress = keyspace
            .open_partition(P_PROGRESS, Default::default())
            .unwrap();
        let mut map = std::collections::BTreeMap::new();
        for kv in progress.iter() {
            let (k, v) = kv.unwrap();
            let prog: MemberProgress =
                bincode::decode_from_slice::<MemberProgress, _>(v.as_ref(), standard())
                    .unwrap()
                    .0;
            map.insert(String::from_utf8_lossy(k.as_ref()).to_string(), prog);
        }
        let stored_next_id = keyspace
            .open_partition(P_STATS, Default::default())
            .unwrap()
            .get(b"next_id")
            .unwrap()
            .map(|v| {
                v.as_ref()
                    .try_into()
                    .ok()
                    .map(u32::from_be_bytes)
                    .unwrap_or(0)
            });
        (map, stored_next_id)
    };
    let (progress, stored_next_id) = progress_keys;

    let plan = plan(Path::new(raw_path));
    let mut per_zip: std::collections::BTreeMap<String, (usize, usize, Quality)> =
        Default::default();
    let mut total_rows = 0u64;
    let mut total_kept = 0u64;
    let mut total_dup = 0u64;
    let mut missing: Vec<&Member> = Vec::new();

    for m in &plan {
        let entry = per_zip.entry(m.zip.clone()).or_default();
        entry.0 += 1;
        match progress.get(&m.key) {
            Some(p) if p.rows_done > 0 => {
                entry.1 += 1;
                add(&mut entry.2, &p.qual);
                total_rows += p.qual.rows;
                total_kept += p.qual.kept;
                total_dup += p.qual.duplicates;
                if !json {
                    println!(
                        "MEMBER {} {} rows={} kept={} dup={} ids {}..{}",
                        m.key,
                        if p.rows_done > 0 { "done" } else { "empty" },
                        p.qual.rows,
                        p.qual.kept,
                        p.qual.duplicates,
                        p.first_id,
                        p.last_id
                    );
                }
            }
            other => {
                if !json {
                    println!(
                        "MEMBER {} {}",
                        m.key,
                        if other.is_some() {
                            "no-rows"
                        } else {
                            "MISSING"
                        }
                    );
                }
                missing.push(m);
            }
        }
    }

    if json {
        let mut rollup = serde_json::Map::new();
        for (zip, (members, done, q)) in &per_zip {
            rollup.insert(
                zip.clone(),
                serde_json::json!({
                    "members": members, "members_done": done,
                    "complete": members == done && !missing.iter().any(|m| m.zip == *zip),
                    "rows": q.rows, "kept": q.kept, "dup": q.duplicates,
                    "csv_errors": q.csv_errors, "empty_text": q.empty_text,
                }),
            );
        }
        println!(
            "{}",
            serde_json::json!({
                "zips": per_zip.len(),
                "members": plan.len(),
                "members_missing": missing.len(),
                "rows": total_rows, "kept": total_kept, "dup": total_dup,
                "stats_next_id": stored_next_id,
                "per_zip": rollup,
            })
        );
        return;
    }

    println!();
    println!("{{:<40}}  done/members        rows         kept         dup");
    for (zip, (members, done, q)) in &per_zip {
        println!(
            "{zip:<40}  {done:>3}/{members:<3} {:>14} {:>12} {:>12}",
            q.rows, q.kept, q.duplicates
        );
    }
    println!();
    println!(
        "TOTAL {} zips, {} members, {} missing, rows {} kept {} dup {}",
        per_zip.len(),
        plan.len(),
        missing.len(),
        total_rows,
        total_kept,
        total_dup
    );
    println!("stats/next_id: {:?}", stored_next_id);
    if total_kept + total_dup == 85_057_901 && missing.is_empty() {
        println!("VERDICT: ingest complete — kept+dup == 85057901 v1 rows, no member missing");
    } else {
        println!(
            "VERDICT: INCOMPLETE — expected kept+dup == 85057901, {} members missing",
            missing.len()
        );
    }
}
