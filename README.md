<p align="center"><img src="docs/banner.svg" alt="RIAGraph" width="720"></p>
<p align="center"><a href="https://glama.ai/mcp/servers/RIAGraph/ria-graph"><img src="https://glama.ai/mcp/servers/RIAGraph/ria-graph/badge" alt="RIAGraph MCP server on Glama" width="380"></a> <a href="https://mcptry.com/servers/io.github.RIAGraph/ria-graph"><img src="https://mcptry.com/badge/io.github.RIAGraph/ria-graph" alt="mcptry"></a></p>

# RIAGraph

Open data on every SEC and state registered investment adviser (RIA): the firms, their advisors, owners, custodians, private funds, 13F holdings and 401(k) plans. It also includes what changed each day, plus the wider market around them: family offices, bank trust departments, foundations and endowments, private placements, small-plan brokers, and 1.2 million licensed insurance agents (Florida, Texas, Iowa and Nevada). Connect it to Claude, or any MCP client, by pasting one URL (`https://mcp.riagraph.com/mcp`), then ask in plain English. There's nothing to install and no key. The data comes from free public filings (SEC, FINRA/IAPD, DOL, IRS, FFIEC, state insurance regulators), and the code that builds it is open source.

It answers questions like:
- Which advisors changed firms this week, and did they move as a team?
- Who owns this RIA, and when did ownership change?
- Which custodian, private-fund administrator or wrap sponsor does a firm use?
- How fast is a firm growing once market returns are taken out, compared with its peers?
- Which CFPs work in Colorado, and which advisors there have a customer complaint or other disclosure?
- Which firms are hybrid (advisers whose reps are also broker-dealer reps), sell insurance, or run private funds?
- What's in a firm's 13F, with tickers, and what did it buy or sell since last quarter?
- Which RIAs advise 401(k) plans, and which plans did they win or lose?
- Which foundations pay an outside investment manager, and which RIA is it?
- Which advisors also hold an insurance license, and which carriers appoint them?
- What is a given advisor's work email? `enrich` returns the address the firm printed in its SEC brochure, or looks it up with **your own [Hunter](https://hunter.io) account** (free plan works). In a 20-rep test at small RIAs with no published email, Hunter found 19.

<p align="center"><img src="docs/demo.png" alt="Claude answering 'Which Colorado RIAs over $1B gained a team of advisors this year?' with one RIAGraph team_moves call: a table of receiving firms, where each team came from, size, month and office" width="760"></p>
<p align="center"><sub>A real answer, shortened: one <code>team_moves</code> call, about 20 seconds.</sub></p>

## What's in it

One monthly release, 63 tables. Ask the connector "what data do you have?" or call `describe_tables` for every table and column.

- Firms: every SEC, state and exempt reporting adviser (44k): name, kind, AUM, staff, office, website.
- Reps (445k): job history, exams, CFP/ChFC/CFA designations, disclosures (customer complaint, regulatory, criminal...), outside business activities.
- Firm regulatory history: Form ADV Item 11 disclosure flags (criminal, regulatory, civil) with DRP counts, and SEC enforcement actions since 2015 (litigation releases, administrative proceedings) matched to firms and reps.
- Advisor moves, new registrations, departures and AUM changes by day; teams that moved together.
- Estimated advisor teams inside broker-dealers, wirehouses and large RIAs (an estimate from job history: same branch, moved together, family names).
- Form ADV: owners and ownership changes, roles, custodians, private funds, wrap programs, offices, successions, and firm tags from Items 5-7 (services, client types, fees, hybrid/broker-dealer, insurance, pension consulting, private funds).
- AUM history, clients and accounts by year, organic growth (market taken out), today's AUM nowcast, per-advisor ratios, industry benchmarks.
- ADV Part 2A brochures: custodians, tech stack, fee types, minimums by year and switches; investment themes (direct indexing, private credit, crypto, ESG, estate/tax planning, niches...) with the sentence behind each; emails firms published there.
- Form CRS (client relationship summary) per retail-facing SEC adviser: services, account minimum, fee types, conflicts (proprietary products, revenue sharing, third-party payments, principal trading), its legal or disciplinary history yes/no answer, link to the PDF.
- 13F: value, position count and asset mix per RIA per quarter; each position in the latest quarter with ticker and change since the previous quarter; ETF families.
- 401(k) and other DOL Form 5500 plans: sponsors, assets, advisors and recordkeepers paid, plans won/lost, insurance brokers paid.
- Form D private placements since 2008: offerings, money raised, the RIA running the fund, executives, the brokers and reps paid to sell them.
- Family offices seen in filings, and their people.
- Bank trust departments: fiduciary assets per bank per quarter since 2001.
- Private foundations and endowments ($25M+): assets, grants, officers, the investment managers they pay (matched to RIAs), their Form D filings.
- Licensed insurance agents in Florida, Texas, Iowa and Nevada (agents from every state via non-resident licenses) and their carrier appointments (FL, TX).
- Broker-dealers (the SEC's active list) with CRD, dual-registered RIAs and RIA affiliates; LEI per RIA.
- RIA deals since 2011 (who bought whom): new control owners, parent sales, successions, tuck-ins.

## Use it from an agent (no setup)

RIAGraph ships as an MCP server. Your agent gets tools like `search_firms`, `firm_profile`, `person_profile`, `recent_events` and read-only SQL over the whole dataset.

**Hosted, nothing to install.** In claude.ai (or Claude Desktop) open Settings → Connectors → Add custom connector and paste:
```
https://mcp.riagraph.com/mcp
```
Any MCP client that speaks streamable HTTP can use the same URL; for Claude Code: `claude mcp add --transport http riagraph https://mcp.riagraph.com/mcp`. The hosted server is free and needs no key. Its `export_csv` returns a download link instead of a file (up to 50,000 rows; the link lasts 24 hours), it leaves out `update_data`, and its `enrich` returns brochure emails only. Run it locally for exports with no row cap.

**Local install** (adds CSV export, and `enrich` with your own Hunter or Apollo key). The first call downloads the monthly data release (about 900 MB) to `~/.riagraph/`. Everything after that runs locally and offline. You need [uv](https://docs.astral.sh/uv/).

**Claude Code**
```sh
claude mcp add riagraph -- uvx --from git+https://github.com/RIAGraph/ria-graph riagraph mcp
```

**Claude Desktop, Cursor, or any MCP client.** Add this to the client's MCP config:
```json
{"mcpServers": {"riagraph": {"command": "uvx",
  "args": ["--from", "git+https://github.com/RIAGraph/ria-graph", "riagraph", "mcp"]}}}
```

Then ask things like:
- "Which Colorado RIAs over $1B gained a team of advisors this year, and where did each team come from?"
- "Who owns CRD 104652, and what changed in its ownership?"
- "Find RIAs in Texas using Schwab as custodian with negative organic growth."

From the shell: `uvx --from git+https://github.com/RIAGraph/ria-graph riagraph query "select count(*) from firms"`.

**Freshness.** The free release is rebuilt monthly; `data_status` shows its date. Once a day RIAGraph checks the release's small `manifest.json` and, when a newer release is out, downloads it in the background; queries keep answering from the old copy until the new one is swapped in. Set `RIAGRAPH_NO_AUTO_UPDATE=1` to turn this off. A paid hosted version (daily feed of moves, verified emails, API) may come; [join the waitlist](https://tally.so/r/PRAZyQ) to shape it.

| Tool | What it does |
|---|---|
| `search_firms` | Search by name, state, city, kind (SEC/state/exempt), AUM range and Form ADV tag (e.g. financial planning, hybrid, affiliated broker-dealer, insurance, pension consulting, performance fee) |
| `firm_profile` | One firm: owners and changes, custodians, private funds, AUM nowcast and organic growth, clients and accounts by year, 13F by quarter and top positions with tickers and change since last quarter, 401(k) plans, Form ADV services, fees and client types, brochure fields and themes, teams joined/lost, likely teams (estimate), events |
| `search_people` / `person_profile` | Reps by name, firm, state or designation (CFP, ChFC, CFA...); job history, designations, disclosure types, outside business, role and ownership, team moves, private placements sold |
| `recent_events` | Advisor moves, joins, departures, new registrations, withdrawals, AUM changes since a date |
| `team_moves` | Teams that moved together, by receiving firm state, AUM, date or one firm (joined/left), with member names |
| `chart` | Charts any read-only query: returns a text chart for the chat and opens an interactive chart in the browser |
| `export_csv` | Saves every row of a query as a CSV file, for Clay, Apollo, Sheets or Excel |
| `enrich` | Work emails for chosen reps: brochure emails, the firm's email format, then your own Hunter or Apollo key; saves an import-ready CSV |
| `describe_tables` / `sql` | Schema and units of every table, then read-only DuckDB SQL |
| `data_status` / `update_data` | Dataset date and location; download the latest release |

To use a release you built yourself, set `RIAGRAPH_DB=/path/to/riagraph.duckdb`.

### Charts

Ask for a chart ("chart total RIA AUM by year") or run one from the shell:

```sh
riagraph chart "select year, end_aum_b from aum_industry where size_band='all' order by 1"
riagraph chart "select year, size_band, organic_pct_median from aum_industry where size_band<>'all'" --series size_band
```

- **Two outputs:** a Unicode text chart for the terminal and chat, and a self-contained HTML chart. The HTML is a dark Vega-Lite page with hover values and PNG/SVG export, plus the data table underneath.
- **Where the files go:** `~/.riagraph/charts/`.
- **Defaults:** the first column is the label/x, the first numeric column is y, and `--series` splits the data by color.
- **Chart kind:** `--kind` picks `line`, `area`, `bar`, `hbar` or `scatter`. Left out, it's a line for years and dates, ranked bars for names, and a scatter for two numbers.
- **No browser:** `--no-open` or `RIAGRAPH_NO_OPEN=1` writes the HTML file without opening it.
- **Offline:** the browser chart loads Vega from jsDelivr. Without internet you still get the data table.

### Export to Clay, Apollo or a spreadsheet

Ask your agent for a list ("export SEC RIAs in Colorado over $500M to CSV") and it saves the file to `~/.riagraph/exports/`. From the shell:

```sh
riagraph query "select crd, name, city, state, aum_m, website from firms where state='CO' and aum_m > 500" --csv -o colorado.csv
```

`--csv` writes every row (no cap) to the file, or to stdout without `-o`. Import the file into Clay, Apollo, Google Sheets or Excel.

Run `riagraph` with no arguments to see the data date and example commands.

## Build the data yourself

### Setup

```sh
python3.11 -m venv .venv
.venv/bin/pip install -e ".[pipeline,dev]"
export SEC_UA="YourCompany you@yourcompany.com"   # the SEC requires a declared User-Agent
```

`pdftotext` (poppler) is needed for Form ADV and brochure PDFs: `brew install poppler` or `apt install poppler-utils`.

All output goes to `data/` (gitignored). Stay under the SEC's fair-access limit of 10 requests per second; the scripts throttle themselves.

### Datasets

| Script | What you get | Source |
|---|---|---|
| `iapd.py` | Every registered rep's job history (`snapshot`), firm AUM and staff history since 2014 (`firm-history`) | IAPD compilation feeds, SEC monthly RIA files |
| `events.py` | Daily events: new registrations, withdrawals, advisor moves/joins/departures, SEC↔state switches, name changes, 25%+ AUM changes | IAPD feeds, diffed day over day |
| `teams.py` | Groups of advisors who moved between the same two firms together | IAPD job history |
| `branch_teams.py` | ESTIMATED teams inside broker-dealers, wirehouses and large RIAs: reps in the same branch linked by moving together, shared uncommon surnames, joining together (an estimate, not filed data; `validate` checks it against known lift-outs) | IAPD job history (run after `teams.py`) |
| `rep_details.py` | Each rep's disclosure flags (customer complaint, regulatory, criminal, termination...), designations and outside business activities (emails and phones removed) | IAPD individuals feed |
| `adv_fetch.py` + `adv_schedules.py` | Owners (Schedules A/B) and ownership changes, officer/owner/advisor roles, custodians (5K3), private funds with auditor/administrator/custodian/prime broker (7B1), wrap programs (5I2), offices (1F), successions; services, client types, fees, other businesses and search tags from Items 5–7 (`adv_items`; `adv_state_items.py` reads them from state-registered firms' ADV PDFs) | SEC bulk Form ADV 2011–2024 + each firm's current ADV PDF |
| `aum_model.py` | AUM nowcast between filings, organic growth (net of market), peer growth percentile, ratios (AUM per advisor, clients per advisor, average account, HNW share) | SEC RIA files, FRED, Ken French data library |
| `thirteenf.py` | Per RIA per quarter: 13F value, positions, ETF/stock/option mix, top ETF families, new/closed positions; each position in the latest quarter with ticker and change since the previous quarter | SEC Form 13F data sets, SEC fails-to-deliver data (CUSIP to ticker) |
| `form_d.py` | Private offerings since 2008: issuers, broker-dealers and reps paid to sell them, executives, links to RIAs | SEC Form D data sets |
| `family_offices.py` | US family offices seen in filings (registered multi-family offices, people and family-named 13F filers, exempt reporting advisers), their Form D vehicles, owners, 13F signers | Form ADV, Form 13F, Form D (run after those) |
| `banks.py` | Banks and trust companies with trust powers (incl. state trust companies with no Call Report), parent holding company, website, matching RIA; fiduciary assets and accounts per quarter since 2001 | FFIEC Call Reports (Schedule RC-T), FFIEC NIC, FDIC BankFind |
| `nonprofits.py` | Private foundations and endowed charities ($25M+): assets, endowment, grants, officers and trustees with pay, the investment managers they pay (matched to RIAs), their own 13F filings and Form D offerings | IRS Form 990 / 990-PF e-file XML (TEOS), IRS Business Master File |
| `producers.py` | Licensed insurance agents in Florida, Iowa and Nevada (agents from every state, via non-resident licenses) and Texas: lines (life, annuity, variable annuity, health, P&C), carrier appointments (FL, TX), matching IAPD rep; work emails and business phones the states publish, Florida business addresses (gated like brochure emails) | Florida DFS licensee bulk downloads, Texas DOI on data.texas.gov, Iowa Insurance Division on data.iowa.gov (CC BY 4.0), Nevada Division of Insurance producer lists |
| `firm_ids.py` | Every active broker-dealer with its CRD (and whether it is also an RIA), broker-dealers each RIA names as affiliates, LEI per RIA (Form ADV 1.P, or a unique GLEIF name + city match) | SEC active broker-dealer list, current Form ADV, GLEIF golden copy (CC0) |
| `deals.py` | RIA deals: new 25%+ entity owners, parent sales, Section 4 successions, firms whose advisors moved to one acquirer as the registration ended; with target AUM and evidence | Derived from Form ADV owners, IAPD job history, AUM reports |
| `form5500.py` | 401(k) plans with their advisors and recordkeepers, plus switches between them; small plans (5500-SF) with broker fees, TPA and custodian; insurance brokers and commissions (Schedule A) | DOL Form 5500, 5500-SF, Schedules A, C, H |
| `brochure_archive.py`, `brochure_current.py`, `brochure_fields.py`, `brochure_themes.py` | Form ADV Part 2 brochure text 2007–today, and fields pulled from it: custodians, tech stack, fees, minimums, annuity platforms, succession; investment themes and client niches (with the triggering sentence) | SEC brochure archive, IAPD |
| `brochure_emails.py` | Emails firms print in their current brochures, matched to the rep they belong to, with the source brochure and date (release table `brochure_emails`, gated; see "Monthly release") | Current Form ADV Part 2A brochures |

### Typical order

```sh
.venv/bin/python scripts/iapd.py snapshot                # rep job histories -> data/iapd/<date>/
.venv/bin/python scripts/iapd.py firm-history            # SEC firm AUM/staff cache
.venv/bin/python scripts/events.py run                   # first run backfills; then run daily (scripts/events_refresh.sh)
.venv/bin/python scripts/teams.py build --out data/teams/$(date +%F)
.venv/bin/python scripts/branch_teams.py build --out data/branch_teams/$(date +%F)   # then: validate --out <same>

# Form ADV: bulk history (two zips, ~3 GB) + current PDFs (~2 h for all ~37k firms, resumable)
mkdir -p data/raw/adv_bulk && cd data/raw/adv_bulk && \
  for p in 1 2; do curl -A "$SEC_UA" -O https://www.sec.gov/files/adv-filing-data-20111105-20241231-part$p.zip; done && cd -
.venv/bin/python scripts/adv_fetch.py run --workers 8
.venv/bin/python scripts/adv_schedules.py build --current data/raw/adv_current/$(date +%F) --out data/adv/$(date +%F)

.venv/bin/python scripts/aum_model.py fetch && .venv/bin/python scripts/aum_model.py build --out data/aum/$(date +%F)
.venv/bin/python scripts/thirteenf.py fetch && .venv/bin/python scripts/thirteenf.py build --out data/13f/$(date +%F)
.venv/bin/python scripts/form_d.py fetch && .venv/bin/python scripts/form_d.py build
.venv/bin/python scripts/family_offices.py build --out data/family_offices/$(date +%F)
# banks: CDR and FDIC download by script; NIC (ffiec.gov blocks scripts) through a Chrome tab, see banks.py --help
.venv/bin/python scripts/banks.py fetch-cdr && .venv/bin/python scripts/banks.py fetch-fdic
.venv/bin/python scripts/banks.py serve-nic   # then run `banks.py js` output in a tab on ffiec.gov/npw (quarterly)
.venv/bin/python scripts/banks.py build --out data/banks/$(date +%F)
.venv/bin/python scripts/nonprofits.py fetch    # ~30k filings by HTTP range request from the IRS zips; reruns fetch only new ones
.venv/bin/python scripts/nonprofits.py build --out data/nonprofits/$(date +%F)
.venv/bin/python scripts/producers.py fetch    # FL + TX daily files, IA + NV lists, ~1.6 GB raw (kept gzipped, newest two)
.venv/bin/python scripts/producers.py build --out data/producers/$(date +%F)
.venv/bin/python scripts/form5500.py fetch && .venv/bin/python scripts/form5500.py build
```

Each script's docstring (`python scripts/<name>.py --help`) lists its outputs and options.

## Finding contact emails (bring your own keys)

### With Hunter (recommended)

RIAGraph knows *who* to contact (every registered rep, their current firm and its website). [Hunter](https://hunter.io) knows their *email*. Connect the two with your own Hunter account: RIAGraph sends Hunter each rep's name and firm domain, from your machine, with your key.

1. Sign up at [hunter.io](https://hunter.io). The free plan gives 50 lookups a month, and a lookup that finds nothing costs nothing.
2. Copy your API key from your Hunter account.
3. Give it to RIAGraph:
   - **Shell:** add `export HUNTER_API_KEY=your-key` to `~/.zshrc` (or `~/.bashrc`), open a new terminal, then:
     ```sh
     riagraph enrich --hunter --sql "select e.crd from employment e join firms f on f.crd = e.firm_crd where e.\"end\" is null and f.state = 'CO' and f.aum_m between 100 and 500"
     ```
   - **Claude Code:** `claude mcp add riagraph -e HUNTER_API_KEY=your-key -- uvx --from git+https://github.com/RIAGraph/ria-graph riagraph mcp`, then ask "find work emails for the advisors at RIAs in Denver over $500M, using Hunter".
   - **Claude Desktop, Cursor, other MCP clients:** add `"env": {"HUNTER_API_KEY": "your-key"}` next to `"args"` in the config above.

Reps whose own address is already in their firm's SEC brochure are never sent to Hunter, so you don't spend credits on them. Each email Hunter returns comes with its score and its verification status (`valid`, or `accept_all` when the firm's mail server accepts any address). In a test on 20 reps at small RIAs with no published email, Hunter found 19 (15 `valid`, 4 `accept_all`).

**Your key stays with you.** It goes from your environment straight to Hunter in a request header. It is never sent to RIAGraph, written to a file or logged. The hosted server (`mcp.riagraph.com`) takes no keys: there `enrich` returns brochure emails only, so install locally to use Hunter.

Apollo works the same way (`APOLLO_API_KEY`, `--apollo`; its free plan needs an account on a work email). For Clay, export with `--format clay` and upload the CSV.

### How it works

Pick reps (a CSV with a `crd` column, or a query), and `riagraph enrich` writes one row per rep with an email and where it came from:

```sh
riagraph enrich reps.csv -o reps_emails.csv
riagraph enrich --sql "select e.crd from employment e join firms f on f.crd = e.firm_crd where e.\"end\" is null and f.state = 'TX' and f.aum_m between 100 and 500" --format apollo
HUNTER_API_KEY=... riagraph enrich reps.csv --hunter          # or APOLLO_API_KEY=... --apollo
```

| `method` | What it means |
|---|---|
| `brochure` | The rep's own address, printed by their firm in its Form ADV Part 2A brochure (`source_url` opens it). In `email`. |
| `guessed` | Built from the firm's email format, learned from its brochure addresses (`pattern`, `evidence`, `confidence`). **Unverified**, so it sits in `guessed_email`, never in `email`. Local installs only. |
| `hunter` / `apollo` | Found by your own provider for a rep the release had nothing on (add `--recheck` to also check guesses). Brochure emails are never re-checked, so you don't spend credits on them. |
| `none` | Nothing found. First, last, firm and domain are there for Apollo, Hunter or Clay. |

- **Your key stays with you.** It is read from `HUNTER_API_KEY` / `APOLLO_API_KEY`, goes in a request header straight to the provider, and is never written to a file or log. Hunter's free plan gives 50 lookups a month and charges nothing when it finds nothing. Apollo's free plan needs an account on a work email. A run stops cleanly when credits run out and tells you how many reps it didn't look up.
- **`--format apollo|hunter|clay|plain`** shapes the CSV for that tool's import. The `apollo` and `hunter` files hold only reps still missing an email (those tools charge per row); add `--all` for everyone.
- Up to 2,000 reps per run (500 from the MCP tool). Agents call the same thing as the `enrich` tool. The hosted server returns brochure emails only: no guesses, no keys.
- Anyone on the opt-out list (below) is left out of every output, whatever the source.

How you contact people is on you: follow CAN-SPAM, state privacy laws and, if you are a regulated firm, your own SEC/FINRA communication rules.

`scripts/enrich.py` is the research harness behind the accuracy numbers (crawl firm sites, learn formats, verify guesses with your own MillionVerifier key; it needs the data built yourself). On a 500-firm test against known emails, emails found on firm sites matched 96% of the time, and verified guesses matched 97% and covered about 45% of reps with nothing on the site. About a fifth of firms use catch-all mail servers, which a verifier can't check.

## Hosted server (maintainers)

`riagraph serve` runs the same tools over HTTP for claude.ai custom connectors, with rate limits, query time limits and resource caps. Deploy, monitoring and fail-safes: [`deploy/README.md`](deploy/README.md).

## Monthly release (maintainers)

```sh
.venv/bin/riagraph release build --data data          # -> data/release/<date>/riagraph.duckdb(.gz) + manifest.json
.venv/bin/riagraph release check data/release/<date>  # exit 1 if a table vanished, shrank >20%, or a source was skipped
gh release create data-$(date +%Y-%m) data/release/<date>/riagraph.duckdb.gz data/release/<date>/manifest.json \
  --title "Data $(date +%Y-%m)" --notes-file data/release/<date>/manifest.json --latest
```

Only the tables and columns listed in `riagraph/release.py` (`TABLES`) are shipped. Crawled emails and enrichment output never ship.

Emails in a release come from two public sources. The first is the addresses firms print in their own Form ADV Part 2A brochures (`scripts/brochure_emails.py`, table `brochure_emails`, with the source brochure and its date). That table ships only with `riagraph release build --ship-emails`. Free-mail, regulator and third-party addresses are left out, and so is anyone on the opt-out list.

`producer_contacts` (work emails, business phones and business addresses that Florida, Iowa and Nevada publish for the agents they license, `scripts/producers.py`) has its own gate, `--ship-contacts`, which stays off until the legal review clears regulator-filed emails. Free-mail emails and mailing addresses never ship; the opt-out list applies here too. Anyone can remove their own address by emailing **optout@riagraph.com** from it: it is gone from the hosted service within minutes and from the downloadable data with the next monthly release (how it works: `deploy/README.md`, "Opt-outs"). To keep an address (or a whole domain) out of every future release yourself:

```sh
.venv/bin/riagraph release optout someone@firm.com     # or @firm.com; stores only a sha256 hash in riagraph/data/email_optout.txt
```

## Tests

```sh
.venv/bin/python -m pytest -q
ruff check .
```

## License

AGPL-3.0. You can use, change and self-host it. If you run a modified version as a service for others, you must publish your changes under the same license. A hosted version and a commercial license are available from Pythia Digital LLC.

The source data are public records. This project is not affiliated with the SEC, FINRA or the DOL. Check each source's terms before you use the data commercially.

Insurance agent data for Iowa: Iowa Insurance Division, CC BY 4.0 (data.iowa.gov). Broker-dealer and RIA LEIs: GLEIF golden copy, CC0.

**Accuracy.** The data are as filed, and filings can be late or wrong. Some columns are estimates, and say so: `aum_nowcast` is a model, and when IAPD withholds a firm's home-office address, `firms.state` is filled from its other filings (`state_source` tells you which). Nothing here is investment advice or a statement about any firm or person. Found an error? Open an issue.
