#!/bin/bash
# From the repo root on your Mac: deploy/deploy.sh [ssh-host]   (default nightly-runner)
# Copies the code, rebuilds the container, installs the ops scripts and cron, then checks /health on the box.
set -euo pipefail
H=${1:-nightly-runner}
cd "$(dirname "$0")/.."
rsync -az --delete --exclude .venv --exclude .git --exclude data --exclude __pycache__ --exclude .pytest_cache \
  --exclude .ruff_cache ./ "$H:/tmp/riagraph-src/"
ssh "$H" 'set -e
  sudo mkdir -p /opt/riagraph/src /opt/riagraph/data /opt/riagraph/staging /usr/local/lib/riagraph /etc/riagraph /opt/riagraph/exports /opt/riagraph/optout /var/lib/riagraph
  sudo chown 10001:10001 /opt/riagraph/exports /opt/riagraph/optout   # container user rg
  sudo rsync -a --delete /tmp/riagraph-src/ /opt/riagraph/src/
  for f in alert watchdog refresh report optout; do sudo install -m 755 /opt/riagraph/src/deploy/$f.sh /usr/local/lib/riagraph/; done
  sudo install -m 644 /opt/riagraph/src/deploy/cron /etc/cron.d/riagraph
  sudo docker compose -f /opt/riagraph/src/deploy/compose.yml up -d --build
  for i in $(seq 1 20); do curl -fsS -m 5 http://127.0.0.1:8095/health && echo && exit 0; sleep 3; done
  echo "health check failed"; sudo docker logs --tail 30 riagraph-mcp; exit 1'
