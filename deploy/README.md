# Hosted MCP server (maintainers)

`riagraph serve` in a capped Docker container on the shared Hetzner box (`nightly-runner`), behind Caddy at
`https://mcp.riagraph.com/mcp`. Open, no key. Code: `riagraph/hosted.py`. Plan: `docs/plans/2026-12-12-riagraph-next.md`.

## Deploy
```sh
deploy/deploy.sh                 # rsync code -> /opt/riagraph/src, rebuild, install ops scripts + /etc/cron.d/riagraph, check /health
```
First time only: copy the data (`rsync ~/.riagraph/riagraph.duckdb ~/.riagraph/manifest.json nightly-runner:/opt/riagraph/data/`,
then `chown root:root`, `chmod 644`), and once DNS points at the box append `deploy/Caddyfile.snippet` to
`/etc/caddy/Caddyfile` (`sudo cp` a backup first, `caddy validate --config /etc/caddy/Caddyfile`, `sudo systemctl reload caddy`).

## What protects the rest of the box
| Limit | Value | Where |
|---|---|---|
| CPU / RAM / processes | 1.5 cores, 1.5 GB (no swap), 256 | `compose.yml` |
| DuckDB | 2 threads, 1 GB, no file or network access from SQL | `Dockerfile` env, `data.connect` |
| Queries at once | 4 (SQL/chart at most 2, so fast tools always have room); wait 10 s, then "busy" | `RIAGRAPH_MAX_INFLIGHT` |
| Time per query | 20 s, then interrupted | `RIAGRAPH_QUERY_TIMEOUT` |
| Rate | 60/min per MCP session (burst 20), 600/min per client IP (burst 120) | `RIAGRAPH_*_PER_MIN` |
| Request size | 256 KB | Caddy + app |
| Exposure | port bound to 127.0.0.1; Caddy forwards only `/mcp`, `/health`, `/exports/*`, `/optout`; read-only root and data; non-root; all capabilities dropped | `compose.yml` |

New MCP clients don't send a session id, so for them the per-IP limit applies. claude.ai traffic arrives from Anthropic's
IPs, which is why the IP limit is loose and the box-wide caps above are the real fail-safe.

## CSV exports
The hosted `export_csv` tool (on only when `RIAGRAPH_EXPORT_DIR` is set) writes the CSV to `/opt/riagraph/exports` on the box
(mounted read-write at `/exports`, owned by uid 10001 = container user `rg`; on disk, not tmpfs, so it doesn't eat the
1.5 GB memory cap) and returns `https://mcp.riagraph.com/exports/<32 hex>-<name>.csv` (`RIAGRAPH_PUBLIC_URL`).
Caps: 50,000 rows per export, links expire after 24 h, 2 GB total (past that, new exports are refused until old ones expire), 10 exports per hour per session.
Code: `riagraph/exports.py`, route in `riagraph/hosted.py`. Unknown or expired names return 404.

## Opt-outs (optout@riagraph.com)
Plan: `docs/plans/2026-12-15-optout-email.md`. Mail to optout@riagraph.com goes to the Cloudflare Email Worker
`deploy/optout-worker/` (tests: `cd deploy/optout-worker && node --test test/`; deploy: `npx wrangler deploy` there).
When DMARC/DKIM/SPF prove the mail came from the sender's own domain, it POSTs the address to `/optout`, replies, and
forwards anything asking for more (other addresses, a whole firm, legal words, long text) to `FORWARD_TO`.
Unverified mail is never acted on: it only goes to `FORWARD_TO`.
- `/optout` is on only when `RIAGRAPH_OPTOUT_DIR` (compose) and `RIAGRAPH_OPTOUT_SECRET` (`/etc/riagraph/optout.env`,
  root 600, never in the repo; same value as the Worker secret `OPTOUT_SECRET`) are set. It stores sha256 hashes in
  `/opt/riagraph/optout/requests.txt` and masked lines (`j***@firm.com`) in `log.txt`, never an address.
- `optout.sh` (cron, every 5 min) posts new masked lines to Slack, and when there are unapplied hashes, scrubs a copy of
  the live file (`riagraph release scrub`), smoke-tests it and swaps it in (rollback like refresh). State lives in
  `/var/lib/riagraph/optout.{applied,snapshot,log.offset}`. `refresh.sh` scrubs every new monthly release before swap-in;
  both share `/run/riagraph-swap.lock`. The Mac's monthly job merges `requests.txt` into `riagraph/data/email_optout.txt`.
- Rotate the secret: new value in `/etc/riagraph/optout.env`, `docker compose up -d` (deploy.sh), then
  `ssh nightly-runner sudo cat /etc/riagraph/optout.env | sed -n 's/^RIAGRAPH_OPTOUT_SECRET=//p' | npx wrangler secret put OPTOUT_SECRET`.

## Monitoring and alerts
- `curl -s 127.0.0.1:8095/stats` on the box: requests, 5xx, 429s, sessions, p50/p95 per tool, data date.
- Logs: `sudo docker logs riagraph-mcp` (one JSON line per request; clients/sessions are daily-salted hashes, no IPs).
- `/usr/local/lib/riagraph/watchdog.sh` every 5 min: starts a stopped container, restarts after 2 failed health checks,
  reports Docker restarts (crash/out of memory), 20+ errors or 500+ rate-limited requests in 5 min, disk ≥ 90%.
  Alerts fire on a change of state only.
- `refresh.sh` daily 05:15: newer release → download → smoke test (10k+ firms) → atomic swap (old kept as `.prev`)
  → roll back if `/health` fails. Log `/var/log/riagraph-refresh.log`.
- `report.sh` daily 08:00: yesterday's requests, tool calls, clients, 429s, errors, p95, top tools →
  `/var/log/riagraph-daily.log`.
- Alerts go to syslog (`journalctl -t riagraph`) and to Slack when `ALERT_WEBHOOK=...` is in `/etc/riagraph/alert.env` (root 600).
- healthchecks.io: `watchdog.sh`, `refresh.sh` and `report.sh` ping `HC_WATCHDOG` / `HC_REFRESH` / `HC_REPORT` from the same file with their exit code
  (checks tagged `riagraph`; alerts by email). Secrets live only in that file, never in the repo.
- From outside: `.github/workflows/uptime.yml` every 15 min (health + a real tool call) against
  https://mcp.riagraph.com (override with the repository variable `UPTIME_URL`). A failed run emails the owner.

## Common fixes
- Roll back data: `sudo mv /opt/riagraph/data/riagraph.duckdb.prev /opt/riagraph/data/riagraph.duckdb` (server reopens it).
- Tighten limits: edit env in `compose.yml` (e.g. `RIAGRAPH_IP_PER_MIN`), then `deploy/deploy.sh`.
- Take it offline: `sudo docker compose -f /opt/riagraph/src/deploy/compose.yml down` (the watchdog would restart a
  stopped container, so also `sudo rm /etc/cron.d/riagraph`).
