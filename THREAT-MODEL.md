# Threat model: RIAGraph
<!-- threat-model-format: 1 -->
<!-- Drafted by an agent from the code on 2026-12-15; read by the owner the same day. Owner: "This needs to be safe, secure, and perform well." W1-W8 confirmed by the owner; no report types are dismissed yet, so Not wanted is empty. Entries still marked (assumed) were not covered by the owner's answers. -->

## System
RIAGraph is an open-source (AGPL-3.0) dataset of SEC and state registered investment advisers, built monthly from
public filings (SEC, IAPD, DOL, IRS, FFIEC, state insurance regulators) and published as a DuckDB file on GitHub
releases. The `riagraph` Python package is both a local MCP server/CLI (`riagraph mcp`, `riagraph query`) and the
hosted, open, keyless MCP server at `https://mcp.riagraph.com/mcp` (`riagraph serve` in Docker behind Caddy on one
shared Hetzner host that also runs other jobs). Opt-outs arrive by mail at optout@riagraph.com (a Cloudflare Email
Worker) and are applied to the live data. `riagraph.com` is a static page served by the same Caddy. `tests/`, `docs/`
and `config/` do not ship; `scripts/` (the data pipeline) runs only on the maintainer's machine.

## Principals
- P1 Anonymous MCP client: anyone on the internet, including agents acting for claude.ai users (all of whom arrive
  from Anthropic's IPs). Controls: JSON-RPC bodies to `/mcp`, every tool argument (free-form DuckDB SQL in `sql`,
  `chart`, `enrich.sql`, `export_csv`), headers (`mcp-session-id`, `X-Forwarded-For`, `Host`), export link names
  under `/exports/`. Trusted for: read-only queries over the public release, within rate and resource caps. No key
  by design.
- P2 Mail sender to optout@riagraph.com: anyone. Controls: envelope, every header including `From` and extra
  `Authentication-Results`, body, size. Trusted for: removing only their own address, and only when DMARC, or DKIM/SPF
  aligned with the `From` domain, passes at Cloudflare's MX.
- P3 Filers and website owners: advisers, issuers and states whose filings, brochures and web pages the pipeline
  parses. Controls: every text field that lands in a table (names, brochure text, emails, websites), and so the
  content of hosted answers, CSV exports and charts. Trusted for: nothing.
- P4 Site visitor of riagraph.com. Controls: request URL and headers only. Trusted for: nothing.
- P5 Local user running `riagraph mcp` / the CLI on their own machine, with their own Hunter/Apollo keys in env.
  Controls: everything on that machine. Trusted for: their own machine and keys.
- P6 Opt-out Email Worker (Cloudflare): holds `OPTOUT_SECRET`. Controls: the `POST /optout` body. Trusted for:
  submitting addresses whose mail it has authenticated.
- P7 Release source: GitHub releases of RIAGraph/ria-graph, or `RIAGRAPH_RELEASE_URL`. Controls: the manifest and
  database that local installs and the host's daily refresh download. Trusted for: serving the maintainer's build.
- P8 Other jobs on the shared host: run outside the container on the same box (assumed: as other users or root).
  Trusted for: sharing CPU, memory and disk within the container's caps (assumed).
- P9 Maintainer/operator: builds and uploads releases, deploys over SSH, holds all secrets (`/etc/riagraph/*.env`
  root 600; fine-grained GitHub token never in files). Trusted for: everything.

## Assets
- A1 Opt-out integrity: an opted-out address or `@domain` stays out of every output and every later release.
  Losing it is a privacy and legal exposure for the owner.
- A2 The privacy boundary of a release: only tables in `TABLES` ship; the most sensitive are `brochure_emails` and
  the gated `producer_contacts`. Crawl output, enrichment output, guessed emails, free-mail addresses and mailing
  addresses (`contacts_private.csv.gz`) must never ship or reach hosted output.
- A3 Availability of the hosted server and of the shared host's other jobs (CPU, memory, disk).
- A4 Secrets: `RIAGRAPH_OPTOUT_SECRET`/`OPTOUT_SECRET`, `FORWARD_TO`, alert and healthcheck URLs, the GitHub token,
  a local user's provider keys.
- A5 Visitor and requester privacy: the free product does no visitor tracking; logs hold no raw IPs; the opt-out
  store holds hashes and masked addresses, never an address.
- A6 Integrity of the data file served by the host and installed by local users.
- A7 Planned paid features (leave/seller scores) are not part of the free product and must not leak into it.

## Wanted
- W1 An opted-out address or `@domain` appears in any hosted answer (`sql`, `enrich`, `chart`, `export_csv`), in a
  release built after the opt-out, or comes back after a monthly refresh or rollback. Where: S1, S3, S4, S5. Why:
  opt-outs must stick across releases (owner).
- W2 Data outside the privacy boundary ships or is served: a table not in `TABLES`, a gated table without its flag,
  crawl or enrichment output, guessed emails, free-mail or mailing addresses. Where: S4, S1. Why: AGENTS.md calls
  `TABLES` the privacy boundary.
- W3 An anonymous MCP client gets past read-only: writes or reads files, reaches the network from SQL, changes DuckDB
  settings, reads `/stats`, lists or reads another user's export, or triggers a download or provider call on the host.
  Where: S1, S2. Why: the server is open with no key (owner).
- W4 Someone other than the owner of an address gets it opted out, reaches `/optout` without the secret, or makes the
  Worker reply to or forward mail it should not (loops, spoofed senders, mail bombs). Where: S3. Why: someone opting out another person's email is bad (owner).
- W5 One anonymous client degrades the shared host: rate limits bypassed (for example by a spoofed
  `X-Forwarded-For`), unbounded memory or time, export disk fill, log growth. Where: S1, S2, S6. Why: one heavy user must
  not slow everyone else, and the box runs other jobs (owner).
- W6 A secret or personal value leaks: provider keys into a URL, log, exception or file; `OPTOUT_SECRET` or webhook
  URLs into the repo or logs; raw IPs or full addresses into logs. Where: S1, S3, S6, S8. Why: any secret or code-base
  leak is bad (owner).
- W7 Filer-controlled text (P3) causes harm downstream: script injection in a chart page or the site, formula
  injection in a CSV opened in Excel or Sheets. Where: S1, S2, S7. Why: anything malicious or insecure is bad (owner).
- W8 A tampered or wrong data file reaches users or the host, or a deploy step runs something other than the
  maintainer's code. Where: S5, S6. Why: anything malicious or insecure is bad (owner).

## Not wanted

## Validation
- V1 A hosted finding names the request P1 sends (tool name and arguments, or HTTP path and headers), shows it passes
  Caddy's `@app` matcher in `deploy/Caddyfile.snippet`, and traces the path through `riagraph/hosted.py`
  `HostedApp.__call__` to the operation.
- V2 A denial-of-service finding counts when one unauthenticated client, within the documented per-session and
  per-IP limits, exhausts a cap that `compose.yml` and `Limits` do not already bound. (assumed)
- V3 An opt-out finding names the address form (case, whitespace, subdomain, plus-tag) and the output where it
  survives, against `emails.is_opted_out` and `release.scrub`.
- V4 An opt-out Worker finding gives the raw message (headers and body) and the `Authentication-Results` value
  Cloudflare's MX would write.
- V5 Check with `.venv/bin/python -m pytest -q`, `ruff check .`, and `cd deploy/optout-worker && node --test test/`.
  Tests use the fixture tree in `tests/conftest.py`, never real data.

## Surfaces
### S1 Hosted MCP endpoint and its tools
- paths: `riagraph/hosted.py`, `riagraph/server.py`, `riagraph/queries.py`, `riagraph/charts.py`, `riagraph/enrich.py`, `riagraph/data.py`
- reached by: P1 (over Caddy), P3 (indirectly, through data content)
- input: JSON-RPC bodies, tool arguments including arbitrary DuckDB SQL, `mcp-session-id`, `X-Forwarded-For`, `Host`
- invariants:
  - I1 The DuckDB connection is opened read-only with external access off and configuration locked. Enforced:
    `riagraph/data.py` `connect` (`read_only=True`, `enable_external_access: False`, `lock_configuration: True`).
  - I2 The hosted server never downloads data, never writes chart files, and has no `update_data` or local
    `export_csv` tool. Enforced: `riagraph/server.py` `build_server` (`_DB(download=not hosted)`, `save=not hosted`,
    `if not hosted`).
  - I3 Hosted `enrich` takes no provider and returns no guessed columns. Enforced: `riagraph/enrich.py` `mcp_enrich`
    (`if hosted`, `guesses=False`, `GUESS_COLUMNS`).
  - I4 Every tool call holds a slot (free-form SQL/chart/enrich/export at most half), and a timer interrupts a query
    past `query_timeout`. Enforced: `riagraph/server.py` `build_server.run`.
  - I5 Bodies over `max_body` get 413; POSTs are rate limited per client and `tools/call` per session; `export_csv`
    has its own hourly bucket. Enforced: `riagraph/hosted.py` `HostedApp._mcp`, `Buckets`.
  - I6 `X-Forwarded-For` is believed only from a trusted peer; `/stats` answers only a trusted peer with no
    `X-Forwarded-For`. Enforced: `riagraph/hosted.py` `HostedApp.__call__`, `trusted_peers`.
  - I7 Access logs carry client and session only as daily-salted hashes. Enforced: `riagraph/hosted.py` `_Hasher`.
  - I8 Allowed `Host` values come from `RIAGRAPH_HOSTS` (DNS-rebinding protection). Enforced: `riagraph/hosted.py`
    `create_app` (`TransportSecuritySettings`).
  - I9 Chart HTML escapes cell values and titles, and the embedded spec escapes `</`. Enforced: `riagraph/charts.py`
    `_table`, `html_chart`.
- sinks: `con.execute` of user SQL, DuckDB memory and threads, error text returned to the client, access log.

### S2 Hosted CSV export links
- paths: `riagraph/exports.py`
- reached by: P1
- input: `export_csv` query and `name`; the file name in `GET/HEAD /exports/<name>`
- invariants:
  - I10 A download name must match `<32 hex>-<slug>.csv` before any file access, so no path traversal and no guessing.
    Enforced: `riagraph/exports.py` `NAME`, `find`.
  - I11 Links expire after `ttl`; a new export is refused while stored bytes exceed `export_max_bytes`. Enforced:
    `riagraph/exports.py` `sweep`, `find`; `riagraph/server.py` `hosted_export`.
  - I12 Hosted exports stop at `export_max_rows`. Enforced: `riagraph/queries.py` `export_csv` (`max_rows`),
    `riagraph/server.py` `hosted_export`.
  - I13 Downloads are sent as `text/csv` attachments with `no-store` and `nosniff`. Enforced: `riagraph/hosted.py`
    `HostedApp._download`.
- sinks: file write under `RIAGRAPH_EXPORT_DIR`, file read and send, the disk of the shared host.

### S3 Opt-out by email
- paths: `deploy/optout-worker/*.js`, `deploy/optout-worker/wrangler.toml`, `deploy/optout.sh`, `riagraph/emails.py`
- reached by: P2 (mail), P6 (`POST /optout`, routed in `riagraph/hosted.py`)
- input: raw mail; JSON `{"email", "needs_human"}` with a bearer secret
- invariants:
  - I14 Bounces, auto-replies and list mail are neither acted on nor answered. Enforced:
    `deploy/optout-worker/lib.js` `isAutomated`.
  - I15 An address is removed only when the first `Authentication-Results` field, written by `mx.cloudflare.net`,
    shows DMARC, or DKIM/SPF aligned with the `From` domain, as a pass; a malformed field is untrusted. Otherwise the
    mail is only forwarded to a person. Enforced: `deploy/optout-worker/lib.js` `authResults`, `authenticated`;
    `deploy/optout-worker/index.js`.
  - I16 Mail asking for more than the sender's own removal (other addresses, a firm or domain, legal words, long
    text) is forwarded to a person. Enforced: `deploy/optout-worker/lib.js` `classify`.
  - I17 `/optout` is off unless both dir and secret are set, accepts POST only, is rate limited, compares the bearer
    in constant time, caps the body at 4 KB and requires a well-formed address. Enforced: `riagraph/hosted.py`
    `HostedApp.__call__`, `HostedApp._optout`, `EMAIL_RE`.
  - I18 Only the sha256 of the lowercased address and a masked form are stored. Enforced: `riagraph/hosted.py`
    `HostedApp._record_optout`, `mask_email`; `riagraph/emails.py` `optout_hash`.
  - I19 New hashes are scrubbed from a copy of the live file, smoke-tested, swapped atomically and rolled back on a
    failed health check, under the lock shared with the refresh. Enforced: `deploy/optout.sh`.
- sinks: `requests.txt`, `log.txt`, the live database file, outgoing reply and forward, Slack alert text.

### S4 Release build and privacy boundary
- paths: `riagraph/release.py`, `riagraph/cli.py`, `riagraph/data/email_optout.txt`, `scripts/**`
- reached by: P3 (filing and web content), P9 (runs it)
- input: downloaded filings, brochures and crawled pages under `data/`; CLI flags
- invariants:
  - I20 Only tables and columns listed in `TABLES` ship; gated tables ship only with `--ship-emails` /
    `--ship-contacts`. Enforced: `riagraph/release.py` `TABLES`, `build`.
  - I21 `brochure_emails` keeps only rows that are not free-mail, regulator, government, third-party or opted out.
    Enforced: `riagraph/emails.py` `shippable`; `riagraph/release.py` `_apply_email_policy`.
  - I22 `producer_contacts` drops opted-out and non-work addresses. Enforced: `riagraph/release.py`
    `_apply_contact_policy`; `riagraph/emails.py` `contact_email`.
  - I23 `scrub` deletes rows whose lowercased, trimmed email or `@domain` hash is on the list, in every table with an
    `email` column. Enforced: `riagraph/release.py` `scrub`.
  - I24 A build whose tables shrank more than 20% against the published release is stopped. Enforced:
    `riagraph/release.py` `check`.
- sinks: `riagraph.duckdb.gz` and `manifest.json` uploaded to GitHub releases.

### S5 Release download and refresh
- paths: `riagraph/data.py`, `deploy/refresh.sh`
- reached by: P7
- input: `manifest.json` and `riagraph.duckdb.gz` from the release URL
- invariants:
  - I25 A GitHub token goes only to `api.github.com`, never along the redirect to file storage. Enforced:
    `riagraph/data.py` `_open`.
  - I26 A download replaces the installed file atomically and leaves the old one on failure. Enforced:
    `riagraph/data.py` `update`; `deploy/refresh.sh` (`mv -f`, `.prev` rollback).
  - I27 On the host, pending opt-out hashes are scrubbed from a new release before it is swapped in. Enforced:
    `deploy/refresh.sh`.
- sinks: the live database file; `~/.riagraph/` on local machines.

### S6 Host, container and deploy
- paths: `deploy/Dockerfile`, `deploy/compose.yml`, `deploy/Caddyfile.snippet`, `deploy/*.sh`, `deploy/cron`, `.github/workflows/*.yml`
- reached by: P1 and P4 (via Caddy), P8, P9
- input: internet traffic to Caddy; operator commands
- invariants:
  - I28 Caddy forwards only `/mcp`, `/health`, `/exports/*` and `/optout` to the app, caps bodies at 256 KB, and
    the app port binds to 127.0.0.1. Enforced: `deploy/Caddyfile.snippet` `@app`; `deploy/compose.yml` `ports`.
  - I29 The container runs as uid 10001 with a read-only root, read-only data mount, all capabilities dropped,
    `no-new-privileges`, and CPU, memory, pids and log size caps. Enforced: `deploy/compose.yml`,
    `deploy/Dockerfile` `USER rg`.
  - I30 Secrets come from root-only files on the host (`/etc/riagraph/optout.env`, `alert.env`), never the repo.
    Enforced: `deploy/compose.yml` `env_file`; `deploy/refresh.sh`.
  - I31 The uptime workflow has no token permissions and runs only in the upstream repo. Enforced:
    `.github/workflows/uptime.yml` (`permissions: {}`, `if: github.repository`).
- sinks: Docker, cron as root, `/opt/riagraph/*`, Slack and healthchecks webhooks.

### S7 Static site riagraph.com
- paths: `site/**`
- reached by: P4
- input: none beyond the URL
- invariants:
  - I32 The site loads no third-party script or connection and cannot be framed. Enforced: `deploy/Caddyfile.snippet`
    `Content-Security-Policy` (`default-src 'none'`, `frame-ancestors 'none'`).
- sinks: the page in the visitor's browser.

### S8 Local install and enrichment providers
- paths: `riagraph/providers.py`, `riagraph/names.py`, `riagraph/websites.py`, `riagraph/banner.py`
- reached by: P5; P3 through data content
- input: CLI arguments, MCP tool arguments from the local agent, `HUNTER_API_KEY` / `APOLLO_API_KEY`
- invariants:
  - I33 Provider keys come only from the environment and travel only in request headers, never in a URL, log,
    exception or output. Enforced: `riagraph/providers.py` (`X-API-KEY` header, name-mangled `__key`).
  - I34 Enrichment output applies opt-outs and never enters a release. Enforced: `riagraph/enrich.py`
    (`emails.is_opted_out`); `riagraph/release.py` `TABLES`.
- sinks: provider HTTP calls, CSV and HTML files under `~/.riagraph/`.

## Global invariants
- G1 Every email the system outputs, hosted or local, release or tool, is checked against the opt-out hashes for
  the address and its `@domain`. Enforced: `riagraph/emails.py` `is_opted_out`; `riagraph/release.py` `scrub`.
- G2 The free product does no visitor tracking: no analytics in the site, no raw IPs in app logs, no Caddy access
  log for the MCP host. Enforced: `deploy/Caddyfile.snippet`; `riagraph/hosted.py` `_Hasher`.
- G3 The data is public-filing data only; nothing outside `TABLES` ships. Enforced: `riagraph/release.py` `TABLES`.
