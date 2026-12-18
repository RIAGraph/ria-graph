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
  firm. History (SEC bulk 2011-2024) covers SEC-registered firms only. `current` covers SEC firms (SEC monthly file)
  and state-registered firms (their IAPD Form ADV PDF, checkboxes read from the page by `scripts/adv_state_items.py`);
  `filed` is the date of the filing read. A firm whose filing has no Item 5 (state exempt reporting advisers) has no current row.
- Brochure themes (`brochure_themes`, latest brochure year per firm; `brochure_themes_year` per year) come from the
  firm's own Part 2A text, not a Form ADV check box. `search_firms(tag=...)` matches them by whole theme name
  (e.g. `tag="direct indexing"`, `"crypto"`, `"physicians"`) and returns them as `themes`, next to the ADV `tags`:
  say which one matched. `firm_profile.brochure_themes.evidence` has the sentence behind each theme; quote it when it
  matters. Tagging is conservative (negations, risk disclosures and boilerplate asset lists don't count), so a
  missing theme is not proof the firm doesn't offer it. Planning themes (estate, tax, insurance planning) are common
  because many financial-planning descriptions list them.
- Reps by designation: `search_people(designation="CFP")` (also ChFC, CFA, PFS, CIC). `person_profile` lists
  designations, disclosure types and outside business. Disclosures are flags only (`rep_disclosures`, from the SEC's
  IAPD feed): give the `disclosure_details` link for specifics, and don't call a flag a finding of wrongdoing (a
  customer complaint can be denied or closed with no payment).
- Firm regulatory history: `firm_profile` returns `disclosures` (Form ADV Item 11 flags from the live filing, DRP counts
  from the SEC bulk data through 2024) and `sec_actions` (SEC releases matched to the firm); `person_profile` returns
  `sec_actions` matched to the rep. Profiles list only releases where the firm/rep is a respondent (named in the
  SEC's title); `sec_actions_mentioned` counts releases that only mention it with its CRD (e.g. a barred rep's former
  employer). Item 11 covers the firm and all its advisory affiliates: big firms answer yes because
  of an affiliate, so check `drps_firm` (DRPs naming the firm itself) before saying the firm was charged, and give the
  `details` link. A flag or a release is an allegation or a settlement (often without admitting or denying), not a
  finding of wrongdoing; say so. `sec_action_matches` is deliberately conservative (CRD number next to the name in the
  release text, or exact unique firm name + home state): most releases match nothing, and no match does not mean a
  clean record. Administrative orders were read only when under the Advisers Act or naming a registered firm exactly.
- `form_crs` is each adviser's current Form CRS (client relationship summary), parsed from the PDF IAPD serves
  (`crs_url`); `firm_profile.form_crs` shows it. Form CRS is an SEC rule, so state-registered firms are almost never
  in it, and firms with no retail clients file none. Flags come from free text: a false flag can be a miss, so for
  anything that matters open `crs_url`. `disciplinary_history` is the firm's own Yes/No answer (Yes = the firm or any
  of its professionals has a disclosure; not a finding of wrongdoing). `fee_commissions` is only set for firms that
  act as a broker. `account_minimum` is the smallest stated minimum in dollars (0 = none, empty = not stated).
- For trends, rankings or comparisons, or whenever the user asks for a chart or graph, use `chart`. It takes SQL with
  x first and the number second; order and LIMIT the rows (15–30 read best). Put its `text_chart` in your reply in a
  code block, and give the HTML `path`.
- For contact emails of chosen reps, use `enrich` (CRDs or a SELECT with a `crd` column). Say where each email came
  from (`method`); a `guessed_email` is unverified, so say so. Never present a guess as found.
- Every answer includes `as_of`: the dataset date (when the data was refreshed), not when a fact happened. Report it,
  and give each fact its own date: AUM with `firms.last_filed`, events with `date` (the day the change showed up in
  the feed), 13F with `period`. `recent_events` adds `filed` (the Form ADV filing date) to each `aum_change`. The free
  release is monthly.
- Join paths for `sql` are in `queries.JOINS` (also in the `sql` tool description and `describe_tables` notes).
- `aum_m` in `firms` is the last filed figure. `aum_nowcast.nowcast_m` is today's estimate.
- `f13_positions` holds each RIA's latest 13F quarter, with `prev_value`/`prev_shares` from its previous filed quarter
  (`prev_period`) and `status` (judged by shares). `ticker` is blank when unknown: name the holding by issuer + class.
  Client counts by year are in `aum_reports` (`firm_profile.client_history` has the last 6).
- In `teams` and `events`, `city` and `state` are where the advisor landed, not the firm's headquarters.
- `branch_teams` / `branch_team_members` are an ESTIMATE (no filing names teams): reps at the same firm and branch
  linked by moving together, an uncommon shared surname, or joining together. Say "likely team" and give `confidence`
  and `signals`; never present one as a filed or confirmed team. Only firms with 50+ current reps are scanned, teams are
  2-15 people, and BD-only reps (not in the IAPD feed) are missing, so counts run below industry team counts.
  `firm_profile.likely_teams` and `person_profile.likely_team` surface them. `teams` (lift-outs) is observed moves.
- `banks_trust.rssd` is the Federal Reserve ID (joins `bank_trust_quarters`); `crd` is set only when the bank or
  trust company is also a registered adviser. State trust companies file no Call Report, so their figures are blank.
- `nonprofits.ein` joins `nonprofit_officers` and `nonprofit_contractors`. To find who manages a foundation's or
  endowment's money, filter `nonprofit_contractors` on `is_investment = '1'`; `crd` links to `firms`.
  `nonprofits.cik_13f` is the nonprofit's own 13F filer CIK; `nonprofit_formd` lists Form D offerings it issued or
  is named on (`cik` joins `formd_offerings`).
- `f5500_plans.form` is 5500 or 5500-SF. Small plans (5500-SF) never name an advisor or recordkeeper (no Schedule C);
  `broker_comp > 0` means an insurance broker is paid. Broker names are in `f5500_ins_brokers` (full 5500 only).
- `producers.npn` (national producer number, text) joins `producer_appointments` and `producer_contacts`. Florida,
  Iowa and Nevada list agents from every state (non-resident licenses); Texas only adds city/state. Filter by source
  with `license_states like '%IA%'`. Appointments exist only for FL and TX, so `carriers = 0` for an IA/NV-only agent
  means "not published", not "no carriers". Nevada has no variable-annuity line and some NV-only agents have lines
  `other` (no qualification listed). Iowa data is CC BY 4.0: credit the Iowa Insurance Division when republishing.
  `producer_contacts.source_state` says which state published the contact (FL first, then IA, then NV).
  `producers.crd` links an agent to `people` (name + state match, unique both sides). Filter lines with
  `lines like '%annuity%'` etc.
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
  `producer_contacts` (work emails, business phones and addresses that Florida, Iowa and Nevada publish) is gated the same way; free-mail
  emails and mailing addresses never ship (they stay in `contacts_private.csv.gz`, outside `TABLES`).
- Enrichment (`riagraph/enrich.py`, `riagraph/providers.py`): output never enters a release. Provider keys come only
  from environment variables on the user's machine, go only in request headers, and never appear in a URL, log,
  exception or output file (tests check this). The hosted server never guesses, never calls a provider and writes no
  files. Opt-outs (`emails.is_opted_out`) apply to every email it outputs.
- The SEC needs a declared User-Agent: read `SEC_UA` from the environment. Never hardcode contact details.
