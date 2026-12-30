//! v2 corpus statistics: one pass over the derived (fields) partition.
//!
//! The 标注/统计 capability on the engine side: per-year document counts and
//! 全文 coverage, 案件类型 / 审理程序 distributions, party/law-count shape,
//! and the quality counters the ingest ledger keeps. Everything comes from
//! `Derived` (the L1 layer), so the raw 146 GB record partition is never read.
//!
//! usage: stats_v2 [config.toml] [--json] [--top=N]

use std::collections::BTreeMap;

use bincode::config::standard;
use localcases::extract::Derived;
use localcases::v2::P_FIELDS;
use localcases::CONFIG;
use fjall::Config;
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt};

fn main() {
    let json = std::env::args().any(|a| a == "--json");
    let top: usize = std::env::args()
        .filter_map(|a| a.strip_prefix("--top=").map(|v| v.parse().unwrap_or(15)))
        .next()
        .unwrap_or(15);

    tracing_subscriber::registry()
        .with(tracing_subscriber::EnvFilter::new("info,fjall=warn"))
        .with(tracing_subscriber::fmt::layer())
        .init();

    let keyspace = Config::new(CONFIG.db.as_str()).open().unwrap();
    let fields = keyspace.open_partition(P_FIELDS, Default::default()).unwrap();

    #[derive(Default)]
    struct YearStat {
        docs: u64,
        with_text: u64,
        text_chars: u64,
        text_len_sum: u64,
        truncated: u64, // <200 chars but non-empty
    }
    let mut years: BTreeMap<u16, YearStat> = Default::default();
    let mut types: BTreeMap<u16, u64> = Default::default();
    let mut procs: BTreeMap<String, u64> = Default::default();
    let mut parties_hist: BTreeMap<u64, u64> = Default::default();
    let mut laws_hist: BTreeMap<u64, u64> = Default::default();
    let mut bad_judgment = 0u64;
    let mut bad_public = 0u64;
    let mut no_year = 0u64;
    let mut html = 0u64;
    let total = 0u64;
    let mut scanned = 0u64;

    for kv in fields.iter() {
        let (k, v) = kv.unwrap();
        scanned += 1;
        let id = u32::from_be_bytes(k.as_ref().try_into().unwrap());
        let d: Derived = bincode::decode_from_slice::<Derived, _>(v.as_ref(), standard())
            .expect("derived record decodes").0;
        let ys = years.entry(if d.case_year > 0 { d.case_year } else { 0 }).or_default();
        ys.docs += 1;
        if d.has_text {
            ys.with_text += 1;
            ys.text_chars += d.text_len as u64;
            ys.text_len_sum += d.text_len as u64;
            if d.text_len < 200 {
                ys.truncated += 1;
            }
        }
        *types.entry(d.case_type_code).or_default() += 1;
        *procs.entry(if d.procedure_group.is_empty() { "unknown".into() }
                    else { d.procedure_group.clone() }).or_default() += 1;
        *parties_hist.entry(d.party_count as u64).or_default() += 1;
        *laws_hist.entry(d.law_count as u64).or_default() += 1;
        if d.judgment_days < 0 { bad_judgment += 1; }
        if d.public_days < 0 { bad_public += 1; }
        if d.case_year == 0 { no_year += 1; }
        if d.has_html { html += 1; }
        let _ = id;
        if scanned % 5_000_000 == 0 {
            eprintln!("stats: {scanned} scanned");
        }
    }

    let type_names: BTreeMap<u16, &str> = BTreeMap::from([
        (0, "unknown"), (1, "民事"), (2, "执行"), (3, "行政"), (4, "刑事"),
        (5, "管辖"), (8, "非诉保全审查"),
    ]);

    if json {
        let mut yj = serde_json::Map::new();
        for (y, s) in &years {
            yj.insert(y.to_string(), serde_json::json!({
                "docs": s.docs,
                "with_text_pct": if s.docs > 0 {
                    ((100.0 * s.with_text as f64 / s.docs as f64) * 100.0).round() / 100.0
                } else { 0.0 },
                "avg_text_len": if s.with_text > 0 {
                    s.text_chars / s.with_text
                } else { 0 },
                "truncated_lt200": s.truncated,
            }));
        }
        println!("{}", serde_json::json!({
            "documents": scanned,
            "no_case_year": no_year,
            "bad_judgment_date": bad_judgment,
            "bad_public_date": bad_public,
            "has_html": html,
            "per_year": yj,
            "case_type_code": types.iter().map(|(k, v)|
                (type_names.get(k).copied().unwrap_or("other").to_string(), *v))
                .collect::<BTreeMap<_, _>>(),
            "procedure_group": procs.iter().take(top)
                .collect::<BTreeMap<_, _>>(),
        }));
        return;
    }

    println!("{:<6} {:>12} {:>10} {:>10} {:>12}", "year", "docs", "with_text%", "avg_len", "trunc<200");
    for (y, s) in &years {
        let wt = if s.docs > 0 { 100.0 * s.with_text as f64 / s.docs as f64 } else { 0.0 };
        let avg = if s.with_text > 0 { s.text_chars / s.with_text } else { 0 };
        println!("{:<6} {:>12} {:>9.2}% {:>10} {:>12}",
                 if *y == 0 { "(none)".to_string() } else { y.to_string() },
                 s.docs, wt, avg, s.truncated);
    }
    println!("\n案件类型编码:");
    for (k, v) in &types {
        println!("  {:<12} {:>12}", type_names.get(k).copied().unwrap_or("other"), v);
    }
    println!("\n审理程序组 (top {top}):");
    let mut pv: Vec<_> = procs.iter().collect();
    pv.sort_by_key(|(_, v)| std::cmp::Reverse(**v));
    for (k, v) in pv.iter().take(top) {
        println!("  {:<12} {:>12}", k, v);
    }
    println!("\n当事人数分布 (top {top}):");
    let mut ph: Vec<_> = parties_hist.iter().collect();
    ph.sort_by_key(|(k, _)| *k);
    for (k, v) in ph.iter().take(top) {
        println!("  {k:>3} 人 {:>12}", v);
    }
    println!("\n法条引用数分布 (top {top}):");
    let mut lh: Vec<_> = laws_hist.iter().collect();
    lh.sort_by_key(|(k, _)| *k);
    for (k, v) in lh.iter().take(top) {
        println!("  {k:>3} 条 {:>12}", v);
    }
    println!("\ntotal {scanned}  no_case_year {no_year}  bad_judgment_date {bad_judgment}  bad_public_date {bad_public}  has_html {html}");
}
