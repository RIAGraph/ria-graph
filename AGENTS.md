# AGENTS.md

## Answering questions with RIAGraph data
- Connect the MCP server (`riagraph mcp`; see README "Use it from an agent"), or use `riagraph query "<sql>"`.
- Workflow: `search_firms` / `search_people` gives you CRD numbers → `firm_profile` / `person_profile`.
  For anything else, call `describe_tables` once, then `sql` (DuckDB dialect, read-only).
- Units: `_m` = $ millions, `_b` = $ billions, `_k` = $ thousands, other money columns are dollars. CRDs are text.
  In `adv_*` tables, `year='current'` is the live Form ADV filing.
- To find firms by what they do (financial planning, hybrid, insurance, pension consulting, performance fee,
  private funds...), use `search_firms(tag=...)`. `hybrid` = the firm is a broker-dealer, or it advises individuals
  and its employees are broker-dealer reps (`bd_reps`, ADV 5B(2)); `affiliated broker-dealer` = a related BD (7A1), often a fund
  distributor. Say which one you used. Tags come from `adv_items` (Form ADV Items 5-7), latest row per
  firm. Both sources (SEC bulk 2011-2024, SEC monthly file for `current`) cover SEC-registered firms only: a state
  firm has tags only if it was once SEC-registered, so a tag search misses most state firms.
- Reps by designation: `search_people(designation="CFP")` (also ChFC, CFA, PFS, CIC). `person_profile` lists
  designations, disclosure types and outside business. Disclosures are flags only (`rep_disclosures`, from the SEC's
  IAPD feed): give the `disclosure_details` link for specifics, and don't call a flag a finding of wrongdoing (a
  customer complaint can be denied or closed with no payment).
- For trends, rankings or comparisons, or whenever the user asks for a chart or graph, use `chart`. It takes SQL with
  x first and the number second; order and LIMIT the rows (15–30 read best). Put its `text_chart` in your reply in a
  code block, and give the HTML `path`.
- For contact emails of chosen reps, use `enrich` (CRDs or a SELECT with a `crd` column). Say where each email came
  from (`method`); a `guessed_email` is unverified, so say so. Never present a guess as found.
- Every answer includes `as_of` (the data date). Report it. The free release is monthly.
- `aum_m` in `firms` is the last filed figure. `aum_nowcast.nowcast_m` is today's estimate.
- `f13_positions` holds each RIA's latest 13F quarter, with `prev_value`/`prev_shares` from its previous filed quarter
  (`prev_period`) and `status` (judged by shares). `ticker` is blank when unknown: name the holding by issuer + class.
  Client counts by year are in `aum_reports` (`firm_profile.client_history` has the last 6).
- In `teams` and `events`, `city` and `state` are where the advisor landed, not the firm's headquarters.
- `banks_trust.rssd` is the Federal Reserve ID (joins `bank_trust_quarters`); `crd` is set only when the bank or
  trust company is also a registered adviser. State trust companies file no Call Report, so their figures are blank.
- `nonprofits.ein` joins `nonprofit_officers` and `nonprofit_contractors`. To find who manages a foundation's or
  endowment's money, filter `nonprofit_contractors` on `is_investment = '1'`; `crd` links to `firms`.
  `nonprofits.cik_13f` is the nonprofit's own 13F filer CIK; `nonprofit_formd` lists Form D offerings it issued or
  is named on (`cik` joins `formd_offerings`).
- `f5500_plans.form` is 5500 or 5500-SF. Small plans (5500-SF) never name an advisor or recordkeeper (no Schedule C);
  `broker_comp > 0` means an insurance broker is paid. Broker names are in `f5500_ins_brokers` (full 5500 only).
- `producers.npn` (national producer number, text) joins `producer_appointments` and `producer_contacts`. Florida
  lists agents from every state (non-resident licenses); Texas only adds city/state. `producers.crd` links an agent to
  `people` (name + state match, unique both sides). Filter lines with `lines like '%annuity%'` etc.
- `broker_dealers` is the SEC's active broker-dealer list; `crd` is blank for about a third (not every BD can be
  matched without BrokerCheck); say how it was found (`crd_match`). `ria_crd` set = dual registrant. Which RIAs name a
  BD as an affiliate: `bd_affiliations` (Schedule D 7.A). `firm_lei.method` says whether the firm reported the LEI
  itself (adv_1p) or it was matched by name + city (name_city).
- `deals` is derived from filings, not a deal database: filter `confidence <> 'low'` by default, and say the date is
  when the owner reports acquiring its stake (or when the target's registration ended for `absorbed`). Deals that
  leave no trace in Form ADV or job history (asset purchases where the seller stays registered, non-RIA targets) are
  missing. `firm_profile` lists a firm's deals as target or acquirer. Example: biggest acquirers since 2023:
  `select acquirer_name, count(*) n, round(sum(target_aum_m)) aum_m from deals where year >= 2023 and confidence
  <> 'low' and kind <> 'new_parent' group by 1 order by n desc limit 20`.

## Working on this repo
- Layout:
  - `riagraph/` is the installable package: MCP server, CLI, release builder. Core deps are only duckdb + mcp.
  - `scripts/` is the data pipeline (the `[pipeline]` extra). Each script's docstring lists its inputs and outputs.
- Gates: `.venv/bin/python -m pytest -q` and `ruff check .` (ruff 0.15).
- Tests come first. Tests for the release and the MCP tools build a tiny fixture tree (`tests/conftest.py`).
  Never point tests at real data.
- New tables or columns in the release go in `TABLES` in `riagraph/release.py`; a new table also goes in `CATALOG`
  in `riagraph/server.py` and the README's "What's in it" list (tests/test_instructions.py checks both). That list is the privacy boundary:
  never add crawl output, enrichment output, or anything that isn't public filing data. The one email table,
  `brochure_emails` (addresses firms print in their own SEC brochures), is gated (`--ship-emails`) and filtered by
  `riagraph/emails.py` (free-mail, regulators, third parties, opt-outs in `riagraph/data/email_optout.txt`).
  `producer_contacts` (Florida's published work emails, business phones and addresses) is gated the same way; free-mail
  emails and mailing addresses never ship (they stay in `contacts_private.csv.gz`, outside `TABLES`).
- Enrichment (`riagraph/enrich.py`, `riagraph/providers.py`): output never enters a release. Provider keys come only
  from environment variables on the user's machine, go only in request headers, and never appear in a URL, log,
  exception or output file (tests check this). The hosted server never guesses, never calls a provider and writes no
  files. Opt-outs (`emails.is_opted_out`) apply to every email it outputs.
- The SEC needs a declared User-Agent: read `SEC_UA` from the environment. Never hardcode contact details.
