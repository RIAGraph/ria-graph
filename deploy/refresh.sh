#!/bin/bash
# Daily (cron): if a newer monthly release is out, download it, smoke-test it, swap it in atomically, keep the old
# file, and roll back if the server isn't healthy on the new one. The server reopens the file on its own.
set -euo pipefail
# healthchecks.io: ping HC_REFRESH (URL only in /etc/riagraph/alert.env) with the exit code, so a dead box or cron shows up too
. /etc/riagraph/alert.env 2>/dev/null || true
trap 'rc=$?; [ -n "${HC_REFRESH:-}" ] && curl -fsS -m 10 --retry 3 -o /dev/null "${HC_REFRESH}/$rc"; exit $rc' EXIT
D=/opt/riagraph/data; T=/opt/riagraph/staging; A=/usr/local/lib/riagraph/alert.sh
U=${RIAGRAPH_RELEASE_URL:-https://github.com/RIAGraph/ria-graph/releases/latest/download}
fail() { $A "refresh failed: $*"; exit 1; }
exec 9>/run/riagraph-swap.lock; flock -w 600 9 || fail "swap lock held for 10 min (optout.sh stuck?)"
mkdir -p "$T"; rm -f "$T"/*
curl -fsSL -m 60 -o "$T/manifest.json" "$U/manifest.json" || fail "can't fetch the release manifest (repo private or GitHub down)"
new=$(jq -r .built "$T/manifest.json"); cur=$(jq -r .built "$D/manifest.json" 2>/dev/null || echo "")
[[ "$new" > "$cur" ]] || exit 0
curl -fsSL -m 1800 -o "$T/riagraph.duckdb.gz" "$U/riagraph.duckdb.gz" || fail "download"
# the manifest names the upload's sha256 (releases from 2027-01 on): a corrupt or swapped file never goes live
want=$(jq -r '.sha256_gz // empty' "$T/manifest.json")
[ -n "$want" ] || fail "release manifest has no sha256_gz"
echo "$want  $T/riagraph.duckdb.gz" | sha256sum -c --quiet - || fail "download failed its sha256 check"
gunzip "$T/riagraph.duckdb.gz" || fail "gunzip"
# opt-outs received since the release was built (POST /optout -> requests.txt): scrub them before swap-in
if [ -s /opt/riagraph/optout/requests.txt ]; then
  cp /opt/riagraph/optout/requests.txt /var/lib/riagraph/optout.snapshot
  cp /var/lib/riagraph/optout.snapshot "$T/requests.txt"
  docker run --rm --network none --user 0:0 --cap-drop ALL -v "$T:/data:rw" riagraph-mcp:latest \
    riagraph release scrub /data/riagraph.duckdb --optout-file /data/requests.txt >/dev/null || fail "opt-out scrub"
  rm -f "$T/requests.txt"
fi
chmod 644 "$T/riagraph.duckdb"
firms=$(docker run --rm --network none -v "$T:/data:ro" -e RIAGRAPH_DB=/data/riagraph.duckdb riagraph-mcp:latest \
  riagraph query "select (select count(*) from firms) n, (select value from _meta where key='as_of') as_of" \
  | jq -r '.rows[0].n') || fail "smoke test could not read the new file"
[ "${firms:-0}" -gt 10000 ] || fail "new file has only ${firms:-0} firms"
ln -f "$D/riagraph.duckdb" "$D/riagraph.duckdb.prev" 2>/dev/null || true
mv -f "$T/riagraph.duckdb" "$D/riagraph.duckdb"          # same filesystem: atomic
sleep 10
if curl -fsS -m 10 http://127.0.0.1:8095/health | jq -e '.ok' >/dev/null; then
  cp "$T/manifest.json" "$D/manifest.json"
  [ -f /var/lib/riagraph/optout.snapshot ] && cp /var/lib/riagraph/optout.snapshot /var/lib/riagraph/optout.applied
  $A "updated data to $(jq -r .as_of "$D/manifest.json") ($firms firms)"
else
  mv -f "$D/riagraph.duckdb.prev" "$D/riagraph.duckdb"
  fail "server unhealthy on the new file; rolled back"
fi
