#!/usr/bin/env bash
# README steps 2 + 3: load the raw zips into fjall, then build the tantivy
# index. Refuses to run while the torrent is still downloading (convert reads
# each zip once and assigns ids by iteration order, so partial files are a bad
# idea — it is resumable, but a truncated zip aborts with an error).
#
#   bash tools/run_pipeline.sh                 # convert then index
#   nohup bash tools/run_pipeline.sh > tools/pipeline.log 2>&1 &
set -uo pipefail
cd "$(dirname "$0")/.."

export RUSTUP_HOME=${RUSTUP_HOME:-/mnt/data/rust/rustup}
export CARGO_HOME=${CARGO_HOME:-/mnt/data/rust/cargo}
export PATH="$CARGO_HOME/bin:$PATH"

say() { echo "$(date '+%F %T') $*"; }

if [ "${FORCE:-0}" != "1" ]; then
    if pgrep -f 'download_torrent\.py' >/dev/null 2>&1; then
        say 'ERROR: downloader still running; wait for COMPLETE (or FORCE=1)'
        exit 1
    fi
    if ! grep -q 'COMPLETE' tools/dl.log 2>/dev/null; then
        say 'ERROR: no COMPLETE marker in tools/dl.log (or FORCE=1 to override)'
        exit 1
    fi
fi

BIN=target/release
if [ ! -x "$BIN/convert" ] || [ ! -x "$BIN/index" ]; then
    say 'binaries missing, building (cargo build -r --bins)'
    cargo build -r --bins || exit 1
fi

say 'step 2: convert -> fjall (db = "fjall", raw = raw_data_path in config.toml)'
"$BIN/convert" config.toml || { say 'convert failed'; exit 1; }

say 'step 3: index -> tantivy (index_path = "search_index")'
"$BIN/index" config.toml || { say 'index failed'; exit 1; }

say 'done — start the search service with:  ./target/release/main config.toml'
