#!/bin/zsh
# Quarterly Form D refresh: fetch new SEC quarters, rebuild, write stats. SEC_UA must be set.
set -euo pipefail
cd "$(dirname "$0")/.."
out="data/formd/$(date +%F)"
.venv/bin/python scripts/form_d.py fetch
.venv/bin/python scripts/form_d.py build --out "$out"
.venv/bin/python scripts/form_d.py stats --dir "$out"
