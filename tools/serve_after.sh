#!/usr/bin/env bash
# Wait for tools/run_pipeline.sh to finish, then start the search service and
# smoke-test it. Intended to be launched right after run_pipeline.sh:
#
#   setsid nohup bash tools/serve_after.sh > tools/serve_after.log 2>&1 &
set -uo pipefail
cd "$(dirname "$0")/.."

LOG=tools/deploy.log
say() { echo "$(date '+%F %T') $*"; }

say 'waiting for run_pipeline.sh to finish ...'
while pgrep -f 'run_pipeline\.sh' >/dev/null 2>&1; do
    sleep 30
done

if ! tail -n 20 "$LOG" 2>/dev/null | grep -q 'start the search service'; then
    say 'ERROR: pipeline did not report success; not starting the service'
    tail -n 10 "$LOG" 2>/dev/null
    exit 1
fi

say 'pipeline OK: convert + index finished; starting search service'
setsid nohup ./target/release/main config.toml \
    > tools/server.log 2>&1 < /dev/null &

# Probe the address declared in config.toml (the query param is `search=`,
# not `q=`). A 0.0.0.0 bind is always probed over loopback.
# NB: split on quotes and take field 2 — a greedy sed like s/.*"(.*)".*/\1/
# would grab the quoted example inside the trailing comment instead.
ADDR=$(awk -F'"' '/^addr[[:space:]]*=/ {print $2; exit}' config.toml)
[ -n "$ADDR" ] || ADDR='127.0.0.1:8081'
HOST=${ADDR%%:*}
PORT=${ADDR##*:}
case "$HOST" in
    0.0.0.0 | '') HOST=127.0.0.1 ;;
esac
URL="http://$HOST:$PORT/api/search?search=%E5%90%88%E5%90%8C&limit=1"
say "probing $URL"
for _ in $(seq 1 120); do
    if curl -fsS "$URL" > /tmp/serve_check.json 2>/dev/null; then
        say 'service is answering; sample response:'
        head -c 300 /tmp/serve_check.json
        echo
        exit 0
    fi
    sleep 5
done

say 'ERROR: service did not answer within 10 min; see tools/server.log'
tail -n 20 tools/server.log 2>/dev/null
exit 1
