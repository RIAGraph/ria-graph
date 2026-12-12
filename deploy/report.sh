#!/bin/bash
# Daily (cron): yesterday's usage from the access log, to syslog/Slack and /var/log/riagraph-daily.log.
set -u
r=$(docker logs --since 24h riagraph-mcp 2>&1 | grep '^{"t"' | jq -s -r '
  def pct(p): (sort | .[((length - 1) * p | floor)]) // 0;
  (map(select(.tool != null))) as $c |
  "\(length) requests, \($c | length) tool calls, \(map(.client) | unique | length) clients, " +
  "\(map(select(.status == 429)) | length) rate-limited, \(map(select(.status >= 500)) | length) errors; " +
  "p95 \($c | map(.ms) | pct(.95)) ms; top: " +
  ($c | group_by(.tool) | map({t: .[0].tool, n: length}) | sort_by(-.n) | .[:5] | map("\(.t) \(.n)") | join(", "))')
echo "$(date +%F) $r" >> /var/log/riagraph-daily.log
/usr/local/lib/riagraph/alert.sh "daily: ${r:-no data}"
