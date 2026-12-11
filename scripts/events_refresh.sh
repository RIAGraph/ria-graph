#!/bin/zsh
# Daily IAPD events feed: download today's feeds, diff against yesterday, append new events.
# Schedule it with cron or launchd; SEC_UA must be set in the environment.
set -euo pipefail
cd "$(dirname "$0")/.."
date
.venv/bin/python scripts/events.py run
