#!/usr/bin/env bash
# Wait for the downloader to report COMPLETE, then verify all 41 files and
# flatten libtorrent's nested "<save_path>/<torrent name>/" directory so that
# config.toml's raw_data_path (one level of *.zip) works as documented.
#
#   setsid nohup bash tools/finalize_data.sh >> tools/finalize.log 2>&1 &
set -uo pipefail
cd "$(dirname "$0")/.."

TORRENT=810air.torrent
OUTER='裁判文书全量数据（已完成）'
INNER="$OUTER/裁判文书全量数据（已完成）"
LOG=tools/dl.log
PY=.venv-torrent/bin/python

say() { echo "$(date '+%F %T') $*"; }

say 'waiting for COMPLETE in tools/dl.log ...'
while true; do
    if grep -q 'COMPLETE' "$LOG" 2>/dev/null; then
        say 'downloader reported COMPLETE'
        break
    fi
    if ! pgrep -f 'download_torrent\.py' >/dev/null 2>&1 \
       && ! pgrep -f 'watchdog\.sh' >/dev/null 2>&1; then
        say 'ERROR: neither downloader nor watchdog is running'
        exit 1
    fi
    sleep 60
done

say 'stopping watchdog and waiting for the downloader to exit ...'
pkill -f 'watchdog\.sh' 2>/dev/null
for _ in $(seq 1 60); do
    pgrep -f 'download_torrent\.py' >/dev/null 2>&1 || break
    sleep 5
done

say 're-hashing every piece (authoritative hash check, reads ~94 GiB) ...'
"$PY" tools/recheck_torrent.py "$TORRENT" "$OUTER"
rc=$?
if [ "$rc" -ne 0 ]; then
    say "ERROR: piece recheck failed (rc=$rc); not flattening"
    exit "$rc"
fi

say 'verifying file sizes against the torrent metadata ...'
"$PY" tools/verify_data.py "$TORRENT" "$OUTER"
rc=$?
if [ "$rc" -ne 0 ]; then
    say "ERROR: verify_data.py reported problems (rc=$rc); not flattening"
    exit "$rc"
fi

if [ -d "$INNER" ]; then
    say "flattening: $INNER/* -> $OUTER/"
    mv -n "$INNER"/* "$OUTER"/
    rmdir "$INNER" 2>/dev/null || say 'NOTE: inner dir not empty, left in place'
fi

say 're-verifying after flatten ...'
"$PY" tools/verify_data.py "$TORRENT" "$OUTER"
say 'DONE — next step: cargo run --release --bin convert (see README step 2)'
