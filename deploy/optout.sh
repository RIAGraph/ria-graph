#!/bin/bash
# Every 5 min (cron): apply new opt-out requests (hashes written by POST /optout) to the live data. If any hash is not
# yet applied: copy the live file, `riagraph release scrub` the copy, smoke-test, swap atomically, roll back if the
# server isn't healthy. Posts the masked log lines (j***@firm.com) to Slack. Shares the swap lock with refresh.sh.
set -euo pipefail
O=/opt/riagraph/optout; D=/opt/riagraph/data; T=/opt/riagraph/staging-optout; A=/usr/local/lib/riagraph/alert.sh
exec 9>/run/riagraph-swap.lock; flock -n 9 || exit 0     # refresh.sh or an earlier run is swapping
fail() { $A "opt-out apply failed: $*"; exit 1; }

# 1. new masked log lines -> Slack (offset kept by the host, outside the container's volume)
off=$(cat /var/lib/riagraph/optout.log.offset 2>/dev/null || echo 0)
if [ -f "$O/log.txt" ] && [ "$(stat -c %s "$O/log.txt")" -gt "$off" ]; then
  new=$(tail -c +"$((off + 1))" "$O/log.txt")
  mkdir -p /var/lib/riagraph; stat -c %s "$O/log.txt" > /var/lib/riagraph/optout.log.offset
  $A "opt-out request(s):"$'\n'"$new"
fi

# 2. hashes not applied yet?
[ -s "$O/requests.txt" ] || exit 0
touch /var/lib/riagraph/optout.applied
pending=$(sort -u "$O/requests.txt" | comm -23 - <(sort -u /var/lib/riagraph/optout.applied) | grep -c . || true)
[ "$pending" -gt 0 ] || exit 0
cp "$O/requests.txt" /var/lib/riagraph/optout.snapshot

# 3. scrub a copy, smoke-test, swap
mkdir -p "$T"; rm -f "$T"/*
cp "$D/riagraph.duckdb" "$T/riagraph.duckdb" || fail "copy"
cp /var/lib/riagraph/optout.snapshot "$T/requests.txt"
out=$(docker run --rm --network none --user 0:0 --cap-drop ALL -v "$T:/data:rw" riagraph-mcp:latest \
  riagraph release scrub /data/riagraph.duckdb --optout-file /data/requests.txt) || fail "scrub: $out"
firms=$(docker run --rm --network none -v "$T:/data:ro" -e RIAGRAPH_DB=/data/riagraph.duckdb riagraph-mcp:latest \
  riagraph query "select count(*) n from firms" | jq -r '.rows[0].n') || fail "smoke test could not read the scrubbed file"
[ "${firms:-0}" -gt 10000 ] || fail "scrubbed file has only ${firms:-0} firms"
rm -f "$T/requests.txt" "$T"/*.wal
chmod 644 "$T/riagraph.duckdb"
ln -f "$D/riagraph.duckdb" "$D/riagraph.duckdb.prev" 2>/dev/null || true
mv -f "$T/riagraph.duckdb" "$D/riagraph.duckdb"          # same filesystem: atomic
sleep 10
if curl -fsS -m 10 http://127.0.0.1:8095/health | jq -e '.ok' >/dev/null; then
  cp /var/lib/riagraph/optout.snapshot /var/lib/riagraph/optout.applied
  $A "opt-out applied to live data ($pending new): $(echo "$out" | jq -c .deleted)"
else
  mv -f "$D/riagraph.duckdb.prev" "$D/riagraph.duckdb"
  fail "server unhealthy on the scrubbed file; rolled back"
fi
