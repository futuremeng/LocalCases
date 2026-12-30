//! v2 annotation store: labels persisted next to the corpus keyspace.
//!
//! The 标注 capability on the engine side. A labels JSONL carries one object
//! per document id:
//!
//!   {"id": 506001, "layers": {...}, "evidence": {...}, "note": "..."}
//!
//! `--apply` writes each object verbatim (JSON bytes) into a `labels`
//! partition keyed by the id — the same keyspace the retrieval service opens,
//! so an annotated library ships its labels with it. `--dump` lists what is
//! stored; `--clear=<id>` drops one; `--count` is a cheap census.
//!
//! usage: annotate_v2 [config.toml] --labels=<file.jsonl> [--apply]
//!        annotate_v2 [config.toml] --dump [--limit=N]
//!        annotate_v2 [config.toml] --count
//!        annotate_v2 [config.toml] --clear=<id>

use localcases::CONFIG;
use fjall::{Config, PartitionCreateOptions};
use std::fs;

/// Partition name for labels; kept here until a second consumer exists, then
/// promoted to `cases::v2::P_LABELS`.
const P_LABELS: &str = "labels";

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--help" || a == "-h") {
        eprintln!("usage: annotate_v2 [config.toml] --labels=<file.jsonl> [--apply]\n\
                   annotate_v2 [config.toml] --dump [--limit=N]\n\
                   annotate_v2 [config.toml] --count\n\
                   annotate_v2 [config.toml] --clear=<id>");
        return;
    }
    let keyspace = Config::new(CONFIG.db.as_str()).open().unwrap();
    let labels = keyspace
        .open_partition(P_LABELS, PartitionCreateOptions::default())
        .unwrap();

    if let Some(a) = args.iter().find(|a| a.starts_with("--clear=")) {
        let id: u32 = a.trim_start_matches("--clear=").parse().expect("id");
        labels.remove(id.to_be_bytes()).unwrap();
        println!("cleared {id}");
        return;
    }
    if args.iter().any(|a| a == "--count") {
        println!("labels: {}", labels.len().unwrap());
        return;
    }
    if args.iter().any(|a| a == "--dump") {
        let limit: usize = args.iter()
            .filter_map(|a| a.strip_prefix("--limit="))
            .next()
            .and_then(|v| v.parse().ok())
            .unwrap_or(usize::MAX);
        let mut n = 0;
        for kv in labels.iter() {
            let (k, v) = kv.unwrap();
            let id = u32::from_be_bytes(k.as_ref().try_into().unwrap());
            println!("{}\t{}", id, String::from_utf8_lossy(v.as_ref()));
            n += 1;
            if n >= limit {
                break;
            }
        }
        println!("-- {n} label(s)");
        return;
    }
    if let Some(path) = args.iter().find_map(|a| a.strip_prefix("--labels=")) {
        let apply = args.iter().any(|a| a == "--apply");
        let content = fs::read_to_string(path).expect("labels file readable");
        let mut n = 0u64;
        let mut skipped = 0u64;
        for (i, line) in content.lines().enumerate() {
            let line = line.trim();
            if line.is_empty() {
                continue;
            }
            // minimal parse: we only need the id; the rest is stored verbatim
            let id: Option<u64> = serde_json::from_str::<serde_json::Value>(line)
                .ok()
                .and_then(|v| v.get("id").and_then(|i| i.as_u64()));
            let Some(id) = id else {
                skipped += 1;
                eprintln!("line {}: no numeric id, skipped", i + 1);
                continue;
            };
            let id = id as u32;
            if apply {
                labels.insert(id.to_be_bytes(), line.as_bytes()).unwrap();
            }
            n += 1;
        }
        println!("{} label(s) {} ({} skipped)", n,
                 if apply { "applied" } else { "validated" }, skipped);
        if !apply {
            println!("re-run with --apply to write");
        }
        return;
    }
    eprintln!("nothing to do: pass --labels/--dump/--count/--clear");
}
