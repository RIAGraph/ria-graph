#!/bin/zsh
# Quarterly AUM nowcast refresh: new SEC files + market data, rebuild. SEC_UA must be set.
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python scripts/aum_model.py fetch
.venv/bin/python scripts/aum_model.py build --out "data/aum/$(date +%F)" --rebuild
