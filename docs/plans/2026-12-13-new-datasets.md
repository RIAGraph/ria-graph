# RIAGraph: family offices, banks and trusts, endowments and foundations, small plans, insurance producers

Decided by Christian 2026-12-13: close the competitor coverage gaps (FINTRX, AdvizorPro, ISS) with free public
data. Website visitor tracking: not wanted. Leave and seller scores stay paid (not in the release).
Build in this order; each step ships on its own (script + tests + `TABLES` entries + README/AGENTS lines).

Conventions for every step (same as the existing pipeline):
- One script in `scripts/` with `fetch` and `build --out data/<name>/<date>` subcommands; docstring lists inputs and
  outputs. Raw files go to `fin-leads/data/raw/<name>/` (the monthly job links fin-leads `data/` into ria-graph).
- Tests first, on tiny fixtures in `tests/` (never real data). Gates: `.venv/bin/python -m pytest -q`, `ruff check .`.
- New release tables go in `TABLES` (`riagraph/release.py`), with column allowlists. No person emails/phones in the
  free release unless gated like `brochure_emails` (see step 5).
- Add each refresh to `fin-leads/scripts/riagraph_monthly.sh` (or its own launchd job when the source is quarterly
  or annual) and add the folder to the symlink loop there.
- MCP: extend `firm_profile` / `search_firms` only where it is one obvious join; otherwise `describe_tables` + `sql`
  covers it.

## 1. Family offices (about 1 day)

**Goal.** A `family_offices` table: every US family office we can see in public filings, with how we know, AUM
where filed, and named principals. Expect 1,500–2,500 of the ~4,500 competitors claim. No contacts.

**Sources (all already fetched):**
- Form ADV (SEC RIAs and exempt reporting advisers): multi-family offices by name ("family office", "family
  wealth", "family capital", "family partners"), plus a profile flag: few clients, high AUM per client, mostly HNW.
- 13F filers: single-family offices with $100M+ in 13(f) securities must file. **Change needed:**
  `scripts/thirteenf.py` keeps only RIA-matched filers today (`filers.csv` has 0 rows without a CRD). Add
  `all_filers.csv` (cik, name, address, latest period, value) for every filer.
- Form D: issuers and related persons sharing an address or principal with a 13F/ADV family office seed
  (co-investment vehicles, family funds).
- IRS 990-PF officers (from step 3): family foundations whose address matches a seed.

**Design.** `scripts/family_offices.py build`: name and profile rules → candidates; each row carries `evidence`
(adv_name | adv_profile | 13f_name | formd_link | foundation_link), `kind` (sfo | mfo | unknown), crd/cik, AUM or
13F value, city/state, principals (Form D related persons, ADV owners, 990-PF officers: name and role only).
Exclude known non-family-offices that match the name rules (a short denylist file).

**Tests first:** name rules (hits and the denylist), profile flag thresholds, address/principal linking, kind.

**Check before shipping:** hand-review 50 random rows; precision should be 90%+ or tighten the rules.

## 2. Banks and trust companies (1–2 days)

**Goal.** `banks_trust` (institutions with trust powers or fiduciary assets) and `bank_trust_quarters` (fiduciary
assets and accounts per quarter since 2001).

**Sources:**
- FFIEC CDR bulk Call Reports, Schedule RC-T (fiduciary assets managed / non-managed, accounts; small banks file
  RC-T only in Q4). cdr.ffiec.gov/public/PWS/DownloadBulkData.aspx. **Risk:** the download is an ASP.NET form, not
  a plain URL; if curl can't drive it, fetch once by hand per quarter (or via Chrome, as with brochures).
- FFIEC NIC (ffiec.gov/npw) attributes + relationships: entity type, parent holding company, mergers; it includes
  non-depository state trust companies that file no Call Report. Keyed by RSSD.
- FDIC BankFind API (no key): trust-powers flag, address, website.
- OCC national trust bank list (about 60).
- Form ADV: trust companies that also register as RIAs → link RSSD to CRD by name + city.

**Design.** `scripts/banks.py fetch|build`. Join on RSSD; `crd` when matched to an RIA. Columns: rssd, name,
charter (national bank | state bank | national trust | state trust | savings), regulator, parent, city, state,
website, fiduciary_assets_m (latest), managed_m, accounts, crd.

**Tests first:** RC-T parsing (Q4-only filers), NIC joins, charter classification, RIA match.

## 3. Endowments and foundations (1–2 days)

**Goal.** `nonprofits` (endowments and foundations above an asset floor) and `nonprofit_officers` (officers,
trustees, key staff with compensation) — investment committees and staff are the buyers.

**Sources:** IRS TEOS Form 990 / 990-PF XML monthly ZIPs (irs.gov bulk downloads; several GB per year, so fetch
only the latest 2 years and keep the parsed CSVs), IRS EO BMF (universe, foundation code, assets). **Do not use
ProPublica's API** (non-commercial licence).

**Design.** `scripts/nonprofits.py fetch|build`. Universe: private foundations (990-PF) and public charities whose
990 Schedule D reports endowment funds, with total assets ≥ $25M (flag; tune after a count). Columns: ein, name,
kind (private_foundation | endowment | other), city, state, total_assets, investments_public, investments_other,
endowment_eoy, tax_year; officers: ein, name, title, hours, compensation, tax_year. Name match to Form D related
persons and 13F filers where obvious (feeds step 1).

**Tests first:** 990 and 990-PF XML parsing across schema versions (two fixtures each), floor filter, officers.

## 4. Small 401(k) plans, Form 5500-SF (about half a day)

**Goal.** Extend `scripts/form5500.py` to load the 5500-SF files (same EFAST2 bulk site) into `f5500_plans` with a
`form` column (5500 | 5500-SF). Small plans name no advisor (no Schedule C); say so in the table description.

**Also:** full-5500 small plans that attach Schedule A → insurance broker names and commissions
(`f5500_ins_brokers`). 5500-SF line 10e (total broker fees and commissions) → `broker_comp` column as a "has an
insurance broker" signal.

**Tests first:** SF row mapping, `form` column, Schedule A broker parse. Check `release` row counts and the
hosted box's memory with the bigger table before deploying.

## 5. Insurance producers (1–2 days for FL + TX, more per state)

**Goal.** `producers` (one row per person by NPN: name, resident state, license states/lines, city/state) and
`producer_appointments` (carrier appointments, FL and TX), linked to IAPD reps where it's the same person.

**Sources:**
- **Florida (already fetched by fin-leads `scripts/fetch_free.py`, 2026-10-16):** all valid individual and business
  licenses (1.24M rows, includes nonresidents, so far more than Florida-based agents) with email, phone and
  address; active carrier appointments. `build_clean.py` already parses it.
- **Texas (already fetched):** agents (975k rows, NPN, lines, city/state/ZIP, no email), agencies, appointments,
  relationships.
- Next states: Iowa (data.gov CSV), Illinois (check the dead link), California (paid mailing list; price unknown).
  NIPR reseller agreement only if FL + TX + these prove the demand.

**Design.** Move the FL/TX fetch into `scripts/producers.py fetch` (reuse fin-leads URLs; daily files, so refresh
monthly). Merge by NPN across states. Link to IAPD by name + city/state (dual-registered reps: insurance-licensed
advisors are a useful filter for LYBD/EthicalMO). Lines normalized to life | health | annuity-capable | p&c |
adjuster; drop adjuster-only.

**Owner decisions before shipping:**
1. **Florida terms.** Read the DFS download page terms and Fla. Stat. 626 for any redistribution limit before the
   FL rows go into a public release. If restricted, keep FL private (paid tier / own use) and ship TX only.
2. **Florida contacts (decided 2026-12-13):** DFS sets no reuse limits ("for use in mailings, databases, etc.").
   Free release: work-domain emails (528,643 of 976,084 producers), business phone and business address, under the
   `brochure_emails` rules (`--ship-emails` gate, opt-outs). Free-mail (personal) emails (447,374) and mailing
   addresses: paid tier only. Gate stays off until the lawyer confirms regulator-filed emails (one line added to
   the data-broker question).

**Tests first:** NPN merge across states, line normalization, IAPD link, free-mail emails and mailing address never
in the release, email/phone gated.

## Not doing

- Website visitor identification (Christian, 2026-12-13).
- Embedded mobile numbers / emails from paid vendors (People Data Labs licence) — revisit with the paid tier.

## Status

- [x] 1 Family offices: done 2026-12-13. 234 offices (188 multi-family, 46 single-family; 128 high confidence),
  666 people. Public filings show far fewer than the 1,500–2,500 estimated: single-family offices that file 13F
  mostly file under entity names that can't be told from hedge funds. `thirteenf.py` was not changed: the script
  reads 13F cover, signature and summary pages itself.
- [x] 2 Banks and trust companies: done 2026-12-13. 1,719 US institutions (1,001 state banks, 248 national banks,
  102 savings, 65 national trusts, 303 state trust companies from NIC with no Call Report figures), 60,429 RC-T rows
  over 103 quarters (2001 Q1 to 2026 Q3). CDR downloads by script (ASP.NET form driven with urllib); NIC is fetched
  through a Chrome tab (ffiec.gov answers 403 to scripts), so refresh it by hand quarterly. No OCC list needed (NIC
  covers national trusts). Only 4 RIA matches: bank trust departments are exempt from RIA registration.
- [x] 3 Endowments and foundations: done 2026-12-13. `scripts/nonprofits.py fetch|build` -> 18,992 nonprofits at
  $25M+ (6,517 private foundations, 9,953 endowments, 2,522 other with $25M+ in securities; $7.3T total assets),
  375,105 officers/trustees, 42,670 contractors of which 4,300 are paid for investment services (1,717 matched to an
  RIA CRD; big banks and wirehouses stay unmatched because their RIA entities have other names). Source: the latest
  990/990-PF per EIN in the 2025-2026 TEOS indexes for 501(c)(3)/4947 orgs with BMF assets >= $20M (32,203
  filings, read by HTTP range request from 27 zips, ~1 h first run; 523 MB gz XML). Gotchas: the index omits some
  zips (05B), so fetch probes next letters; a third of the zips use Deflate64 (`inflate64` dependency); irs.gov
  cuts BMF downloads short, so each file is checked. Form D / 13F name links (feeds step 1) not done.
- [x] 3b Nonprofits linked to 13F filers and Form D (2026-12-13): by name + state only (address matches were noisy:
  law firms, banks, founders' firms). 73 nonprofits file 13F (`cik_13f`), 26 tied to 46 Form D offerings
  (`nonprofit_formd`: 9 issuer, 37 related_entity). Family offices hold no foundation 13F filers (the name rules
  exclude them; test added), so nothing to flag.
- [x] 4 Small plans (5500-SF), 2026-12-13: `form5500.py` reads F_5500_SF + Schedule A (fetch takes `--data`).
  `f5500_plans` 8.9M plan years (6.6M 5500-SF, pension only), `form`, `broker_comp` (SF line 10e / Schedule A
  total), `admin_fees`; new `f5500_ins_brokers` 4.2M rows (3.9M welfare, 0.37M pension; crd only for broker codes
  4/7, 17k rows). DOL redacts preparer and trustee names in the bulk files, so they aren't shipped. Fees over $100M
  are typos (one 2024 row said $563 trillion): blanked. Build peaks at ~40 GB RAM (fine on the Mac, not on the
  Hetzner box). Release grows 603 MB -> 1.39 GB (gz 345 -> 844 MB); queries stay in ms under 1 GB / 1 thread.
  Not checked: free disk on the hosted box before the 2027-01-03 release (needs ssh).
- [x] 5 Insurance producers (FL + TX), 2026-12-13: `scripts/producers.py fetch|build` -> `data/producers/<date>/`.
  1,100,915 producers (FL 423k, TX 353k, both 324k; adjuster-only people dropped), 7,559,681 carrier appointments
  (FL 3.04M, TX 4.52M), 747,559 FL contacts of which 362,861 have a work email (free-mail, ISP, government and
  misspelled webmail domains blanked), 129,262 linked to an IAPD rep (92,817 name + city, 36,445 name + state).
  Release tables `producers`, `producer_appointments` (free) and `producer_contacts` (gated by `--ship-contacts`,
  off until the lawyer clears regulator-filed emails); free-mail emails and mailing addresses stay in
  `contacts_private.csv.gz`, never shipped. Local release of the three tables: 190 MB, 116 MB gz. Gotchas: FL bulk
  files are dated and listed on the BulkDownload page; data.texas.gov's one-shot rows.csv export cuts off with a
  500 mid-file, so Texas is read page by page from the SODA API (retries, row total checked against count(*); the
  4.56M-row appointments file takes ~3.5 h); one FL appointment dated 1200 is blanked (dates before 1900).
