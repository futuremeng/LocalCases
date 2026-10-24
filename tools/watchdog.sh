#!/usr/bin/env bash
# Keep tools/download_torrent.py alive until the torrent reports COMPLETE.
# Start it detached, e.g.:
#   setsid nohup bash tools/watchdog.sh >> tools/watchdog.log 2>&1 &
set -u
cd "$(dirname "$0")/.."

TORRENT=810air.torrent
SAVE_DIR='裁判文书全量数据（已完成）'
LOG=tools/dl.log
PY=.venv-torrent/bin/python

while true; do
    if ! pgrep -f 'download_torrent\.py' >/dev/null 2>&1; then
        if grep -q 'COMPLETE' "$LOG" 2>/dev/null; then
            echo "$(date '+%F %T') watchdog: torrent already complete, exiting"
            break
        fi
        echo "$(date '+%F %T') watchdog: downloader not running, restarting"
        setsid nohup "$PY" tools/download_torrent.py "$TORRENT" "$SAVE_DIR" \
            --state-dir tools/state --interval 30 >> "$LOG" 2>&1 < /dev/null &
    fi
    sleep 60
done
