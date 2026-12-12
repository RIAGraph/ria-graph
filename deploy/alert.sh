#!/bin/bash
# alert "message": syslog always; Slack too when ALERT_WEBHOOK is set in /etc/riagraph/alert.env
. /etc/riagraph/alert.env 2>/dev/null || true
msg="RIAGraph MCP ($(hostname)): $*"
logger -t riagraph -- "$msg"
if [ -n "${ALERT_WEBHOOK:-}" ]; then
  curl -fsS -m 10 -H 'Content-Type: application/json' -d "$(jq -nc --arg t "$msg" '{text: $t}')" "$ALERT_WEBHOOK" >/dev/null \
    || logger -t riagraph "alert webhook failed"
fi
