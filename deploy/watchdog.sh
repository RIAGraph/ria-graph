#!/bin/bash
# Every 5 min (cron): health, restarts, error/429 spikes, disk. Alerts only on a change of state, not every run.
set -u
# healthchecks.io: ping HC_WATCHDOG (URL only in /etc/riagraph/alert.env) with the exit code, so a dead box or cron shows up too
. /etc/riagraph/alert.env 2>/dev/null || true
trap 'rc=$?; [ -n "${HC_WATCHDOG:-}" ] && curl -fsS -m 10 --retry 3 -o /dev/null "${HC_WATCHDOG}/$rc"; exit $rc' EXIT
S=/var/lib/riagraph; mkdir -p "$S"; A=/usr/local/lib/riagraph/alert.sh; C=riagraph-mcp
flag() { [ -f "$S/$1" ]; }; set_flag() { touch "$S/$1"; }; clear_flag() { rm -f "$S/$1"; }

if ! docker inspect -f '{{.State.Running}}' $C 2>/dev/null | grep -q true; then
  docker compose -f /opt/riagraph/src/deploy/compose.yml up -d >/dev/null 2>&1
  flag down || { $A "container was not running; started it"; set_flag down; }
elif curl -fsS -m 10 http://127.0.0.1:8095/health >/dev/null; then
  flag down && $A "recovered: /health OK"; clear_flag down; echo 0 > "$S/fails"
else
  n=$(( $(cat "$S/fails" 2>/dev/null || echo 0) + 1 )); echo $n > "$S/fails"
  if [ $n -ge 2 ]; then
    docker restart $C >/dev/null; echo 0 > "$S/fails"
    flag down || { $A "/health failed twice; restarted the container. $(docker logs --tail 3 $C 2>&1 | tr '\n' ' ' | cut -c1-300)"; set_flag down; }
  fi
fi

rc=$(docker inspect -f '{{.RestartCount}}' $C 2>/dev/null || echo 0); old=$(cat "$S/restarts" 2>/dev/null || echo "$rc")
[ "$rc" -gt "$old" ] && $A "container restarted by Docker $((rc - old))x since the last check (crash or out of memory)"
echo "$rc" > "$S/restarts"

if st=$(curl -fsS -m 10 http://127.0.0.1:8095/stats); then
  now=$(jq -c '{e: .errors_5xx, l: .rate_limited, u: .uptime_s}' <<<"$st"); prev=$(cat "$S/stats" 2>/dev/null || echo '{}')
  echo "$now" > "$S/stats"
  if [ "$(jq -r .u <<<"$now")" -ge "$(jq -r '.u // 0' <<<"$prev")" ]; then   # same process: deltas are meaningful
    de=$(( $(jq -r .e <<<"$now") - $(jq -r '.e // 0' <<<"$prev") )); dl=$(( $(jq -r .l <<<"$now") - $(jq -r '.l // 0' <<<"$prev") ))
    [ $de -ge 20 ] && $A "$de server errors (5xx) in the last 5 min"
    if [ $dl -ge 500 ]; then flag busy || { $A "$dl rate-limited requests in 5 min: heavy use or abuse"; set_flag busy; }; else clear_flag busy; fi
  fi
fi

use=$(df --output=pcent / | tail -1 | tr -dc 0-9)
if [ "$use" -ge 90 ]; then [ "$(cat "$S/disk" 2>/dev/null)" = "$(date +%F)" ] || { $A "disk / at ${use}%"; date +%F > "$S/disk"; }; fi
