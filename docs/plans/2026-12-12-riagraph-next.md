# RIAGraph next: brochure emails, hosted MCP, bring-your-own-key enrichment

Decided by Christian 2026-12-12. Build in this order; each step ships on its own.

## 1. ADV Part 2 brochure emails in the free release

**Goal.** Firms publish contact emails in their Form ADV Part 2A brochures (public SEC filings). Ship them as a
release table, with the source brochure and date, so a user can see where each address came from.

**Measured on the 2026-12-09 current-brochure pull** (20,380 brochures, 16,894 firms): 13,378 brochures hold an
email; 14,454 firm/email pairs at 11,594 firms; 167 free-mail; ~4,700 role addresses (info@, compliance@).
Third-party domains show up across many firms: compliance consultants (dinsmorecomplianceservices.com at 80 firms,
beaconcompliance.com, acaglobal.com), regulators (sec.gov, ag.state.nv.us), fund complexes (franklintempleton.com).

**Design.**
- `scripts/brochure_emails.py build --rows <rows.jsonl> --snapshot <events/snapshot> --out data/brochure_emails/<date>`
  is pure extraction: every (firm, email) in the newest brochure that holds it, plus the rep it belongs to when the
  local part matches a current rep at that firm by name pattern (jane.doe, jdoe, …). Writes `emails.csv.gz`.
- **Policy lives in `riagraph/release.py`** (the privacy boundary), applied at every build:
  - drop free-mail domains (gmail etc.) and government / regulator domains (.gov, state.xx.us, sec.gov, finra.org,
    nasaa.org);
  - drop third-party addresses: domain not on the firm's own Form ADV websites **and** seen at 3+ firms;
  - drop opt-outs: `config/email_optout.txt` holds sha256 hashes (of a lowercased email, or of `@domain`) so the
    list itself publishes no addresses. `riagraph release optout <email|@domain>` appends one.
  - columns shipped: crd, firm_name, email, kind (person = matched to a rep | role = info@-style | other), rep_crd,
    rep_name, domain_match (domain is on the firm's own site), brochure_id, brochure_date, source_url.
- **Gated off until the lawyer check.** `release build` withholds the table unless `--ship-emails` is passed; the
  manifest lists it under `withheld`. The monthly job does not pass the flag. Christian adds it after legal sign-off.
- Docs: `TABLES` docstring, AGENTS.md privacy rule, README "no emails" lines (accurate either way: brochure emails
  only when shipped; crawled/enriched emails never ship).
- Monthly job (`fin-leads/scripts/riagraph_monthly.sh`): build emails from the newest brochure rows, link
  `brochure_emails` into the data root. Brochure text itself is refreshed by hand (Chrome fetch), so emails age
  with it; `brochure_date` shows how old each one is.

**Tests first:** extraction (free/junk dropped, newest brochure wins, rep match, kind), release policy (gate,
free/gov/third-party/opt-out dropped, domain_match, withheld in manifest), opt-out CLI hashing.

**Open, owner-gated:** lawyer check (publishing individuals' business emails from public filings; opt-out wording;
CAN-SPAM note in README). Then pass `--ship-emails` in the monthly job.

## 2. Hosted remote MCP on Hetzner

**Goal.** Anyone pastes `https://mcp.riagraph.com/mcp` into claude.ai Settings → Connectors. Open (no key) for now
(Christian, 2026-12-12), on the existing box `nightly-runner` (4 vCPU, 7.6 GB, shared with itsaplan, the annuity
engine and carrier-product-db), so it must never be able to hurt those.

**Server** (`riagraph serve`, `riagraph/hosted.py`): the same tools over streamable HTTP, minus the ones that only
make sense locally (`update_data`, `export_csv`; `chart` returns the text chart, no HTML file).
- `/mcp` (MCP), `/health` (runs a real query; 503 if the data can't be read), `/stats` (loopback only: counts,
  errors, 429s, p50/p95 per tool, in-flight, data date).
- Rate limits keyed by MCP session (claude.ai traffic all comes from Anthropic's IPs, so per-IP alone would throttle
  every claude.ai user together): per session, per IP (looser), plus a cap on queries running at once.
- Every tool call has a time limit (DuckDB interrupt); DuckDB threads and memory capped; no file or network access
  from SQL (already locked); request body capped.
- One JSON log line per request: time, tool, status, ms, session/IP as a salted hash (no raw IPs stored).

**Box** (`deploy/`): Docker container on 127.0.0.1 only, hard limits (1.5 CPU, 1.5 GB, pids), read-only root,
non-root, all capabilities dropped, restart unless-stopped, healthcheck, log rotation. Caddy proxies only `/mcp` and
`/health` for mcp.riagraph.com (added once DNS points at the box).
- `watchdog.sh` (cron, 5 min): health fails twice → restart + alert; disk > 90% → alert.
- `refresh.sh` (cron, daily): download a newer release into a staging dir, smoke-test it, swap atomically, keep the
  previous file; health fails after the swap → roll back + alert. Needs the repo public (Monday) or a token.
- `report.sh` (cron, daily): yesterday's usage from `/stats` and the logs.
- Alerts go to a Slack webhook in `/etc/riagraph/alert.env` (Christian supplies it); until then to syslog.
- Outside the box: GitHub Actions uptime check every 15 min against the public URL (a failed run emails the owner).

**Tests first:** health, tool calls over HTTP, hosted tool set, rate limits, query timeout, `/stats` loopback-only,
log lines carry no raw IP, DuckDB limits from env.

## 3. Bring-your-own-key enrichment

`riagraph enrich list.csv` + MCP tool `enrich`, working from the installed release (firms.website + reps):
crawl firm site → learn email format → verify with the user's key. Providers: MillionVerifier first, Hunter
(free plan to test), Apollo only if its free plan has API access. Reuses `scripts/crawl_emails.py` /
`infer_emails.py` logic moved into the package. Brochure emails (step 1) seed the format learning.

## 4. Paid hosted tier

Design only after 1–3: pre-verified email per rep, API, Stripe. Lawyer check on data-broker registration
(CA, VT, TX, OR) before anything is sold.
