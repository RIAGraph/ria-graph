"""Build the release file: one DuckDB database from the pipeline outputs in data/.

Only the tables and columns listed in TABLES ship. Anything else in data/ (crawled emails, enrichment output,
private lists, raw text) never reaches the release, so this list is the privacy boundary as well as the schema docs.
The one email table, brochure_emails (emails firms print in their own SEC brochures), is gated: it ships only with
--ship-emails, and riagraph/emails.py decides which rows may ship (free-mail, regulators, third parties and opt-outs
in riagraph/data/email_optout.txt are dropped).

producer_contacts (agent contacts Florida, Iowa and Nevada publish) has its own gate, --ship-contacts.

  riagraph release build [--data data] [--out data/release/<date>] [--ship-emails] [--ship-contacts]
  -> riagraph.duckdb, riagraph.duckdb.gz (what gets uploaded), manifest.json
"""

import csv
import gzip
import json
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb

from riagraph import emails
from riagraph.data import sha256_file
from riagraph.websites import adv_websites, pick_website

ID_RE = re.compile(r"(^|_)(crd|cik|zip|ein|cusip|phone|accession|ack_id|plan_num|sec_number|fund_id|team_id|"
                   r"offering_id|code|rssd|cert|naic|npn)($|_)")


@dataclass
class Table:
    name: str
    desc: str
    src: str = ""  # "<dir>/<file>": newest data/<dir>/20*/<file>; no "20*" step when <dir> holds <file> itself
    cols: list[str] = field(default_factory=list)  # allowlist, in output order
    gated: bool = False  # ships only when build(ship_emails=True), or build(ship_contacts=True) for gate="contacts"
    gate: str = "emails"


TABLES = [
    Table("firms", "Every firm in today's IAPD feeds (SEC, state and exempt reporting advisers): name, kind "
          "(sec|state|era), registration date, last ADV filing, AUM ($M, as last filed), staff, advisors, main office "
          "city/state/country, state_source (main_office, or when IAPD withholds a home office, first found of: "
          "state_regulator = its only state registration, adv_filing = latest ADV filing, advisor_branches = most "
          "reps' branch state, mailing_address; empty state = foreign or unknown), website (the firm's own site from its current Form ADV), websites (every site listed there, "
          "space-separated; often includes affiliates)."),
    Table("people", "Every registered representative in the IAPD feeds: CRD, name, exams, first registration date, "
          "current firms."),
    Table("employment", "Job history per rep: one row per registration spell (firm_crd, start, end; end empty = "
          "current). branch_city/branch_state only for current jobs."),
    Table("rep_disclosures", "Reps with at least one disclosure on IAPD, one row per rep: true/false per kind "
          "(customer_complaint, regulatory, criminal, civil, termination, bankruptcy, bond, judgment, investigation) "
          "and types (the set ones, as text). Flags as the SEC's IAPD feed reports them (the IAPD page can leave some "
          "customer complaints off); details are at https://adviserinfo.sec.gov/individual/summary/<crd>.", "rep_details/disclosures.csv.gz",
          ["crd", "customer_complaint", "regulatory", "criminal", "civil", "termination", "bankruptcy", "bond",
           "judgment", "investigation", "types"]),
    Table("rep_designations", "Professional designations reps list on IAPD (Certified Financial Planner, Chartered "
          "Financial Consultant, Chartered Financial Analyst, Personal Financial Specialist, Chartered Investment "
          "Counselor), one row per rep and designation.", "rep_details/designations.csv.gz", ["crd", "designation"]),
    Table("rep_outside_business", "Outside business activities reps report on IAPD (insurance agency, real estate, "
          "tax prep...), free text, one row per activity; emails and phone numbers removed.",
          "rep_details/outside_business.csv.gz", ["crd", "description"]),
    Table("firm_disclosures", "Firms whose live Form ADV answers yes to an Item 11 disclosure question, one row per "
          "firm. Item 11 covers the firm AND its advisory affiliates (officers, employees, related companies), and a "
          "yes means a Disclosure Reporting Page is on file, not a finding of wrongdoing. true/false per kind: criminal "
          "(11A-B), regulatory_sec_cftc (11C), regulatory_other (11D: other federal, state or foreign regulator), "
          "regulatory_sro (11E: FINRA etc.), authorization_revoked (11F), pending_proceeding (11G), civil (11H(1)), "
          "pending_civil (11H(2)); items = the questions answered yes; as_of = IAPD feed date, filed = ADV filing date. "
          "drps_* = DRP counts on the firm's last filing in the SEC bulk data (drp_filed, through 2024-12-31; SEC and "
          "exempt reporting advisers only, blank for others): drps_firm = DRPs naming the firm itself, drps_affiliates "
          "= affiliates only; by kind drps_criminal/_regulatory/_civil. Details at "
          "https://adviserinfo.sec.gov/firm/summary/<crd>.", "firm_disclosures/firm_disclosures.csv.gz",
          ["crd", "as_of", "filed", "criminal", "regulatory_sec_cftc", "regulatory_other", "regulatory_sro",
           "authorization_revoked", "pending_proceeding", "civil", "pending_civil", "items", "types", "drp_filed",
           "drps_firm", "drps_affiliates", "drps_criminal", "drps_regulatory", "drps_civil"]),
    Table("sec_actions", "SEC enforcement releases since 2015, one row per release: kind (litigation = litigation "
          "release about a federal court case; administrative = administrative proceeding order), release_no (e.g. "
          "LR-26000, or '34-99999, IA-6500'), date, title (the respondents as the SEC lists them), file_no, "
          "advisers_act (an IA- release: a proceeding under the Investment Advisers Act), url (the release or order), "
          "has_text (its text was read for matching: every litigation release; administrative orders only when "
          "advisers_act or a respondent has a registered firm's exact name). Charges and settlements, often without "
          "admitting or denying; read the release.", "sec_actions/sec_actions.csv.gz",
          ["release_no", "date", "kind", "title", "file_no", "advisers_act", "url", "has_text"]),
    Table("sec_action_matches", "SEC releases in `sec_actions` matched to a firm (firm_crd) or a rep (crd). Matching "
          "is conservative, so most releases have no match: method crd_in_text = the release gives the CRD number "
          "next to the registered name; name_state = a respondent has exactly the name of one registered firm (current "
          "or in Form ADV filings since 2011) and the release names its home state. A match says the release names "
          "this firm or rep, not what the outcome was. role: respondent = named in the SEC's title of the release "
          "(the parties charged); mentioned = only in the text with its CRD (e.g. a barred rep's former employer, "
          "not charged).", "sec_actions/sec_action_matches.csv.gz",
          ["release_no", "date", "firm_crd", "crd", "method", "role"]),
    Table("events", "Dated changes found in the daily IAPD feeds: new_registration, advisor_move (subject moved from "
          "from_crd to firm_crd), advisor_join, advisor_departure, withdrawal, switch_to_sec, switch_to_state, "
          "era_to_ria, name_change, aum_change (25%+), left_industry. date = the day the change showed up in the feed; "
          "an aum_change's detail ends with the date its Form ADV was filed (since 2026-12). The free release is "
          "refreshed monthly.",
          "events/events_all.csv.gz",
          ["date", "type", "subject_crd", "subject_name", "firm_crd", "firm_name", "from_crd", "from_name", "city",
           "state", "detail"]),
    Table("teams", "Groups of 2+ advisors who moved between the same two firms within weeks of each other.",
          "teams/teams.csv",
          ["team_id", "from_crd", "from_name", "to_crd", "to_name", "first_move", "last_move", "size", "city", "state",
           "to_firm_size", "repeat"]),
    Table("team_members", "Members of each team in `teams` (crd = the rep, moved = date of their move).",
          "teams/team_members.csv", ["team_id", "crd", "name", "moved"]),
    Table("branch_teams", "ESTIMATE, not filed data: likely advisor teams inside broker-dealers, wirehouses and "
          "large RIAs (firms with 50+ current reps). No filing names teams; scripts/branch_teams.py infers them from "
          "IAPD job history. Reps at the same current firm and branch (city + state) are linked when they moved "
          "between the same two firms within 31 days (moved_together, per route), or share an uncommon last name "
          "(surname: family teams); starting at the firm within 31 days of each other (joined_together) only adds "
          "weight. size 2-15 (bigger groups are branches, not teams, and are left out). branch_reps = current reps "
          "at that firm and branch. score = sum of link scores; signals = links of each kind inside the team. "
          "confidence: high (a pair has two signals, e.g. moved together twice) | medium (moved together once, or "
          "family that joined together); surname-only teams (low) are left out of the release. together_since = when the last member "
          "started at the firm. Covers IAPD-registered reps only (BD-only reps are not in the feed).",
          "branch_teams/branch_teams.csv",
          ["team_id", "firm_crd", "firm_name", "branch_city", "branch_state", "size", "branch_reps", "score",
           "confidence", "signals", "together_since"]),
    Table("branch_team_members", "Members of each estimated team in `branch_teams` (crd = the rep, start = when "
          "they started at the firm, links = how many teammates they are linked to). An estimate, not filed data.",
          "branch_teams/branch_team_members.csv", ["team_id", "crd", "name", "start", "links"]),
    Table("adv_owners", "Form ADV Schedule A (direct owners, executive officers) and B (indirect owners), one row per "
          "firm, year and person/entity. year='current' is the live filing. code = ownership band (NA <5%, A 5-10%, "
          "B 10-25%, C 25-50%, D 50-75%, E 75%+; F = general partner, trustee or elected manager, Schedule B).", "adv/owners.csv.gz",
          ["crd", "year", "filed", "schedule", "name", "kind", "title", "entity", "acquired", "code", "control",
           "owner_crd"]),
    Table("adv_owner_changes", "5%+ owners added or removed between a firm's consecutive yearly filings.",
          "adv/owner_changes.csv", ["crd", "year", "change", "name", "code"]),
    Table("adv_roles", "Every IAPD rep at a registered firm with their role there: owner | officer | advisor. "
          "crd = the rep, firm_crd = the firm. book_owner = estimate of whether they own their book.",
          "adv/roles.csv.gz",
          ["crd", "name", "firm_crd", "firm_name", "role", "title", "owner_code", "ownership", "yrs_at_firm",
           "book_owner"]),
    Table("adv_custodians", "Form ADV 5.K.(3): custodians holding 10%+ of separately managed account assets "
          "(amount in $).", "adv/custodians.csv.gz", ["crd", "year", "filed", "custodian", "sec_number", "amount"]),
    Table("adv_private_funds", "Form ADV 7.B.(1) private funds: gross asset value ($), auditors, administrators, "
          "custodians, prime brokers, marketers.", "adv/private_funds.csv.gz",
          ["crd", "year", "filed", "fund", "fund_id", "fund_type", "gav", "auditors", "administrators", "custodians",
           "prime_brokers", "marketers"]),
    Table("adv_wrap_programs", "Form ADV 5.I.(2) wrap programs the firm manages money in, with sponsor.",
          "adv/wrap_programs.csv.gz", ["crd", "year", "filed", "program", "sponsor", "sponsor_crd"]),
    Table("adv_offices", "Form ADV 1.F other offices, with advisory headcount.", "adv/offices.csv.gz",
          ["crd", "year", "filed", "city", "state", "country", "zip", "employees"]),
    Table("adv_successions", "Form ADV Section 4 (2011-2024): firms that took over another adviser's business.",
          "adv/successions.csv", ["crd", "year", "filed", "acquired_firm", "acquired_crd"]),
    Table("adv_items", "Form ADV Items 5-7 per firm and year: services (5G), client types (5D), compensation (5E), "
          "other businesses (6A), affiliated financial firms (7A), wrap (5I), separately managed account asset mix "
          "in % (5K(1)), flags broker_dealer / bd_affiliate / insurance (1 = yes), bd_reps (5B(2): employees who are "
          "broker-dealer reps) and short search tags (hybrid = broker_dealer, or bd_reps > 0 and the firm advises individuals). "
          "year='current' is the firm's live filing: the latest SEC monthly file for SEC-registered firms, the IAPD Form ADV "
          "PDF (checkboxes read from the page) for state-registered firms; filed = that filing's date.", "adv/items.csv.gz",
          ["crd", "year", "filed", "services", "services_other", "client_types", "compensation", "other_business",
           "affiliations", "broker_dealer", "bd_affiliate", "bd_reps", "insurance", "wrap", "sma_equity_pct",
           "sma_fixed_income_pct", "sma_derivatives_pct", "sma_funds_pct", "sma_private_funds_pct", "sma_cash_pct",
           "sma_other_pct", "tags"]),
    Table("aum_reports", "Every AUM figure a firm reported to the SEC ($M), with accounts, clients and the share of "
          "AUM from individuals, funds, discretionary accounts.", "aum/reports.csv.gz",
          ["crd", "name", "state", "as_of", "filed", "aum_m", "accounts", "clients", "indiv_share", "fund_share",
           "disc_share"]),
    Table("aum_growth", "Organic growth between consecutive AUM reports: market growth taken out (55/45 benchmark), "
          "organic_pct and organic_m, plus percentile among peers of similar size.", "aum/growth.csv.gz",
          ["crd", "name", "from", "to", "start_aum_m", "end_aum_m", "market_growth", "organic_pct", "organic_m",
           "account_growth", "client_growth", "organic_pctile", "peer_n"]),
    Table("aum_nowcast", "Today's AUM estimate per SEC RIA ($M): last report rolled forward with the market and a "
          "learned organic rate, with a low/high range.", "aum/nowcast.csv",
          ["crd", "name", "state", "last_as_of", "last_filed", "last_aum_m", "months_since", "market_roll_m",
           "nowcast_m", "low_m", "high_m", "organic_rate_est", "last_organic_pct"]),
    Table("aum_ratios", "Per firm, latest report: AUM per advisor, clients per advisor, average account ($K), "
          "high-net-worth shares, latest organic growth percentile.", "aum/ratios.csv",
          ["crd", "name", "state", "as_of", "aum_m", "advisors", "clients", "accounts", "aum_per_advisor_m",
           "clients_per_advisor", "avg_account_k", "hnw_client_share", "hnw_aum_share", "organic_pctile_last",
           "organic_pctile_as_of"]),
    Table("aum_industry", "Industry organic growth by year and firm size band.", "aum/industry.csv",
          ["year", "size_band", "firms", "start_aum_b", "end_aum_b", "market_growth", "organic_pct_asset_weighted",
           "organic_pct_median", "share_positive_organic", "account_growth_median"]),
    Table("f13_quarters", "13F per RIA per quarter: value ($M), positions, ETF/stock/option/bond shares, top ETF "
          "families and holdings, new/closed positions.", "13f/ria_quarters.csv.gz",
          ["crd", "period", "value_m", "positions", "etf_share", "stock_share", "option_share", "bond_share",
           "top_families", "top_holdings", "value_change_pct", "new_positions", "closed_positions"]),
    Table("f13_positions", "Every 13F position of each RIA in its latest quarter, one row per CUSIP and kind (value "
          "in $), with ticker (from SEC fails-to-deliver data; blank when unknown), the value and shares in the RIA's "
          "previous filed quarter (prev_period) and status: new | increased | decreased | unchanged (by shares, so "
          "price moves don't count) | closed (held in prev_period, gone now; value 0).",
          "13f/positions.csv.gz", ["crd", "period", "prev_period", "issuer", "class", "cusip", "ticker", "kind",
                                   "family", "value", "shares", "prev_value", "prev_shares", "status"]),
    Table("f13_families", "ETF family by quarter: RIAs holding it and their total value ($M).", "13f/families.csv",
          ["family", "period", "rias", "value_m"]),
    Table("f13_filers", "13F filer (CIK) to RIA CRD, and how it was matched.", "13f/filers.csv",
          ["cik", "crd", "how", "name"]),
    Table("formd_offerings", "SEC Form D private offerings since 2008 (mostly funds), chained across amendments: "
          "issuer, fund type, amounts ($), investors, sales commissions.", "formd/offerings.csv.gz",
          ["offering_id", "first_filed", "last_filed", "n_filings", "ever_recipients", "cik", "issuer", "street",
           "city", "state", "zip", "phone", "entity_type", "industry", "is_fund", "fund_type", "rule", "sale_date",
           "offering_amount", "amount_sold", "min_investment", "investors", "nonaccredited", "sales_comm",
           "finders_fee"]),
    Table("formd_offering_years", "Per offering and year: amount sold, new money raised, new investors.",
          "formd/offering_years.csv.gz",
          ["offering_id", "year", "amount_sold_end", "raised", "new_investors", "is_fund", "fund_type"]),
    Table("formd_recipients", "Broker-dealers and reps paid to sell each Form D offering. rep_crd links to people; "
          "rep_firms_now = the rep's current firms.", "formd/recipients.csv.gz",
          ["accession", "offering_id", "filed", "cik", "issuer", "is_fund", "fund_type", "recipient", "rep_crd",
           "rep_in_iapd", "rep_firms_now", "bd_crd", "bd_name", "city", "state", "states"]),
    Table("formd_issuer_ria", "Form D issuers (funds) matched to the RIA that runs them.", "formd/issuer_ria.csv",
          ["cik", "issuer", "ria_crd", "match_how", "matched_name"]),
    Table("family_offices", "US family offices seen in public filings (most single-family offices file nothing, so "
          "this is not complete). kind: mfo (registered multi-family office) | sfo (single-family: a person or "
          "family-named 13F filer, or an exempt reporting adviser named a family office). confidence: high (named "
          "family office / multi-family, or a person filing 13F) | medium (other family names, or the profile rule: "
          "90%+ high-net-worth clients, at most 50 clients, $25M+ per client). evidence: adv_name | adv_profile | "
          "13f_person | 13f_name | formd_link (Form D vehicles at the office's 13F address; formd_vehicles = how "
          "many). fo_id = crd:<crd> or cik:<cik>. aum_m from Form ADV, f13_value_m = latest 13F total ($M).",
          "family_offices/family_offices.csv",
          ["fo_id", "name", "kind", "confidence", "evidence", "crd", "cik", "city", "state", "aum_m", "f13_value_m",
           "f13_period", "formd_vehicles"]),
    Table("family_office_people", "People named for each family office: adv_owner (Form ADV Schedule A owners and "
          "officers), 13f_signer (who signed the latest 13F; phone is the number on that filing), formd (executives "
          "and directors on its Form D vehicles).", "family_offices/family_office_people.csv",
          ["fo_id", "name", "role", "source", "phone"]),
    Table("banks_trust", "US banks and trust companies with trust powers (from the latest Call Report, RC-T item 1) "
          "plus every non-depository trust company in the FFIEC NIC (state trust companies file no Call Report, so "
          "their figures are blank). charter: national bank | state bank | national trust | state trust | savings. "
          "regulator: OCC | FDIC | FRS | state. rssd = Federal Reserve ID; parent = direct controlling holding "
          "company. fiduciary_assets_m = managed + non-managed fiduciary assets ($M) in rct_period, the latest "
          "quarter with figures (banks under $250M fiduciary assets report them only at Q4). fiduciary_income_m = "
          "income from fiduciary activities, last full year. crd = the same firm registered as an RIA (name + "
          "state match; crd_match says how).", "banks/banks_trust.csv",
          ["rssd", "name", "charter", "regulator", "entity_type", "parent_rssd", "parent", "city", "state", "website",
           "fdic_cert", "fiduciary_powers", "rct_period", "fiduciary_assets_m", "managed_m", "non_managed_m",
           "managed_accounts", "non_managed_accounts", "custody_m", "fiduciary_income_m", "crd", "crd_match"]),
    Table("bank_trust_quarters", "Call Report Schedule RC-T per bank per quarter since 2001 ($M): fiduciary assets "
          "(managed, non-managed), accounts, custody and safekeeping, personal trust, retirement (defined "
          "contribution, defined benefit, other), IRA/HSA, foundation and endowment; fiduciary_income_m is "
          "year-to-date. Smaller trust departments report only at Q4. Figures are as filed: non-managed assets include "
          "very large custody-like totals (Depository Trust Co. 2013-2015, State Street from 2023), so exclude them "
          "before summing across banks.", "banks/bank_trust_quarters.csv.gz",
          ["rssd", "period", "fiduciary_assets_m", "managed_m", "non_managed_m", "managed_accounts",
           "non_managed_accounts", "custody_m", "personal_trust_m", "retirement_m", "ira_m", "foundation_endowment_m",
           "fiduciary_income_m"]),
    Table("nonprofits", "US private foundations and endowed charities from their latest e-filed Form 990 / 990-PF "
          "(IRS TEOS, the two newest index years). kind: private_foundation (990-PF; total_assets_m = fair market "
          "value) | endowment (990 with a Schedule D endowment fund) | other (990, $25M+ in securities). Floor: $25M "
          "(total assets; securities for other). Money in $M: investments_public_m = listed stocks and bonds, "
          "investments_other_m = other securities and funds, endowment_eoy_m / endowment_boy_m = Schedule D "
          "endowment at year end / start, grants_paid_m (990-PF). investment_managers = contractors paid for "
          "investment services (see nonprofit_contractors), investment_fees_m = what they were paid. ntee and "
          "foundation_code come from the IRS Business Master File. tax_period = YYYY-MM the return covers. "
          "cik_13f = the nonprofit's own Form 13F filer CIK (f13_period, f13_value_m = its newest 13F; f13_match: "
          "name_state | words_state | name). formd_vehicles = Form D offerings linked in nonprofit_formd.",
          "nonprofits/nonprofits.csv",
          ["ein", "name", "kind", "ntee", "foundation_code", "city", "state", "phone", "website", "principal_officer",
           "return_type", "tax_period", "total_assets_m", "book_assets_m", "investments_public_m",
           "investments_other_m", "endowment_eoy_m", "endowment_boy_m", "grants_paid_m", "officers",
           "investment_managers", "investment_fees_m", "cik_13f", "f13_match", "f13_period", "f13_value_m",
           "formd_vehicles", "object_id"]),
    Table("nonprofit_formd", "Form D offerings tied to a nonprofit by name and state: link = issuer (the nonprofit "
          "filed the Form D itself) or related_entity (it is named on the filing as director, executive officer or "
          "promoter: its funds, housing and venture vehicles; roles says which). cik joins formd_offerings and "
          "formd_people. offerings, first_filed, last_filed, amount_sold_m ($M) summarize that issuer's Form D "
          "filings.", "nonprofits/nonprofit_formd.csv",
          ["ein", "cik", "issuer", "link", "roles", "offerings", "first_filed", "last_filed", "is_fund", "fund_type",
           "amount_sold_m"]),
    Table("nonprofit_officers", "Officers, trustees, directors and key employees listed on each nonprofit's latest "
          "990 (Part VII) or 990-PF (Part VIII), with average weekly hours and total compensation ($: reportable "
          "pay from the organization and related organizations plus other compensation; on the 990-PF, pay plus "
          "benefits and expense allowances). The is_* flags come from the 990 checkboxes (blank on the 990-PF); "
          "is_entity = a company, e.g. a bank serving as trustee. No addresses.",
          "nonprofits/nonprofit_officers.csv",
          ["ein", "name", "title", "hours", "compensation", "is_trustee", "is_officer", "is_key_employee",
           "is_former", "is_entity", "tax_period"]),
    Table("nonprofit_contractors", "The highest-paid independent contractors on each nonprofit's latest 990 / 990-PF "
          "(over $100K on the 990, over $50K on the 990-PF), with services and compensation ($). is_investment = "
          "investment management, advice, OCIO or trustee services. crd = the RIA with that name (same state, or "
          "the only one by that name; crd_match says how), set for investment contractors only.",
          "nonprofits/nonprofit_contractors.csv",
          ["ein", "name", "services", "compensation", "city", "state", "is_investment", "crd", "crd_match",
           "tax_period"]),
    Table("formd_people", "Executives, directors and promoters named on Form D filings (city/state only).",
          "formd/people.csv.gz",
          ["cik", "name", "is_entity", "roles", "clarification", "city", "state", "first_seen", "last_seen",
           "filings"]),
    Table("f5500_plans", "DOL Form 5500 plans by year: sponsor, participants, assets ($), 401(k) flag, advisors "
          "(with RIA CRDs) and recordkeepers. form = 5500 (large plans, 100+ participants, and small plans that "
          "don't qualify for the short form) or 5500-SF (small retirement plans). Only large plans file Schedule C, "
          "so advisors, advisor_crds and recordkeepers are blank on every 5500-SF row: no small-plan advisor is "
          "named anywhere in the filings. broker_comp ($) = insurance broker commissions and fees (5500-SF line 10e; "
          "on the 5500, the Schedule A total, see f5500_ins_brokers): above 0 means the plan has an insurance "
          "broker. admin_fees ($, 5500-SF only) = paid to administrative service providers. Fees over $100M are "
          "filing typos and left blank.", "form5500/plans.csv.gz",
          ["year", "ack_id", "form", "sponsor_ein", "plan_num", "plan_name", "sponsor_name", "city", "state", "zip",
           "phone", "business_code", "participants", "assets", "is_401k", "pension_codes", "sch_c", "advisors",
           "advisor_crds", "advisor_comp", "managed_account", "recordkeepers", "broker_comp", "admin_fees"]),
    Table("f5500_ins_brokers", "Insurance agents and brokers paid through a plan's insurance contracts (Form 5500 "
          "Schedule A), per plan year, contract and broker. benefit = welfare (health, dental, life, disability ...) "
          "or pension (annuity and other pension contracts). carrier = the insurer (carrier_naic its NAIC code), "
          "covered = people covered at year end. broker_type is the Schedule A organization code (insurance agent "
          "or broker, agent or broker, third party administrator, investment adviser ...). commissions and fees in "
          "$ (blank when over $100M: filing typos). crd = the RIA by that name, set only for agent/broker and investment adviser codes.",
          "form5500/ins_brokers.csv.gz",
          ["year", "ack_id", "sponsor_ein", "plan_num", "sponsor_name", "sponsor_state", "benefit", "carrier",
           "carrier_naic", "covered", "broker", "broker_type", "broker_city", "broker_state", "broker_zip",
           "commissions", "fees", "crd"]),
    Table("f5500_providers", "Form 5500 Schedule C service providers per plan year, with compensation ($) and "
          "matched RIA CRD.", "form5500/providers.csv.gz",
          ["ack_id", "sponsor_ein", "plan_num", "year", "name", "ein", "city", "state", "codes", "role", "relation",
           "direct_comp", "indirect_comp", "managed_account", "crd", "match"]),
    Table("f5500_switches", "Plan advisor added/dropped/replaced and recordkeeper replaced between plan years.",
          "form5500/switches.csv",
          ["year", "kind", "sponsor_ein", "plan_num", "sponsor_name", "plan_name", "state", "participants", "assets",
           "is_401k", "from", "from_name", "to", "to_name"]),
    Table("f5500_ria_plans", "Per RIA and plan year: plans advised, participants, plan assets ($), plans won/lost.",
          "form5500/ria_plans.csv", ["crd", "year", "plans", "participants", "plan_assets", "plans_won", "plans_lost"]),
    Table("broker_dealers", "Every active SEC-registered broker-dealer (the SEC's monthly list of active "
          "broker-dealers): sec_number (8- file number), cik, name, address. crd = its FINRA CRD, found by crd_match: "
          "adv_related (RIAs list that 8- number with this CRD on Form ADV Schedule D 7.A) | cik (its CIK is on one "
          "RIA's Form ADV Item 1.D) | name_state (same name and state as one IAPD firm) | formd (same name as a Form D "
          "selling broker with one CRD); blank when not found. ria_crd = crd when that firm is also a registered "
          "adviser (dual registrant). affiliated_rias = other RIAs that list it as a related person.",
          "firm_ids/broker_dealers.csv",
          ["sec_number", "cik", "name", "street", "street2", "city", "state", "zip", "crd", "crd_match", "ria_crd",
           "affiliated_rias"]),
    Table("bd_affiliations", "Broker-dealers each RIA names as related persons on its current Form ADV (Schedule D "
          "7.A, 8- file numbers only): ria_crd, bd_sec_number, bd_crd, bd_name; bd_active = on the SEC's current "
          "active list.", "firm_ids/bd_affiliations.csv",
          ["ria_crd", "bd_sec_number", "bd_crd", "bd_name", "bd_active"]),
    Table("firm_lei", "Legal Entity Identifier (LEI) per RIA, checked against the GLEIF golden copy (CC0). method: "
          "adv_1p (the firm's own Form ADV Item 1.P) | name_city (no 1.P: GLEIF has exactly one entity with the same "
          "legal name in the same city and state, and no other firm matches it). gleif_status = LEI registration "
          "status (ISSUED, LAPSED ...; a lapsed LEI still identifies the entity), entity_status = ACTIVE | INACTIVE.",
          "firm_ids/firm_lei.csv",
          ["crd", "lei", "method", "gleif_name", "gleif_status", "entity_status", "gleif_city", "gleif_state"]),
    Table("deals", "RIA deals derived from filings (no deal database): one row per target and deal. kind: "
          "new_control_owner (an entity newly owns 25%+ on Schedule A) | new_parent (the direct owner is unchanged, "
          "a new 25%+ owner above it on Schedule B: the parent was sold or recapitalized) | succession (Form ADV "
          "Section 4, 2011-2024) | absorbed (the firm's registration ended and most of its last advisors, 2+, joined "
          "acquirer_crd: the footprint of a tuck-in, sometimes a team lift-out). date = YYYY-MM when the owner says "
          "it acquired its stake, else the filing or end date (YYYY-MM-DD). adv_year = the Form ADV year it first "
          "shows ('current' = since the 2024 filing). acquirer_deals = targets where that acquirer shows up. "
          "target_aum_m = the target's last reported AUM before the deal ($M, as of aum_as_of). pe_backed = a "
          "numbered fund or LP fund vehicle among the new owners (heuristic). confidence: high (repeat acquirer, a "
          "registered firm as buyer, or Section 4) | medium | low (the new owner is named like the firm, e.g. the "
          "founders' holding company, or its stake predates the previous filing): leave low out unless asked.",
          "deals/deals.csv",
          ["date", "year", "kind", "target_crd", "target_name", "target_aum_m", "aum_as_of", "acquirer_name",
           "acquirer_crd", "acquirer_deals", "pe_backed", "confidence", "adv_year", "evidence"]),
    Table("form_crs", "Form CRS (client relationship summary, Form ADV Part 3) per adviser, read from the current "
          "PDF on IAPD (crs_url). Form CRS is an SEC rule for firms with retail clients, so nearly every row is an "
          "SEC-registered adviser; a missing firm filed none. Parsed from free text, so treat flags as 'the CRS "
          "says so', with misses possible. doc_date = the date printed on it (YYYY-MM when only month/year); "
          "dual_registrant = also a broker-dealer; services = semicolon list (brokerage, digital advice, financial "
          "planning, portfolio management, retirement plan services, third-party managers, wrap program); "
          "account_minimum = smallest stated account/investment minimum in dollars (0 = none required; empty = not "
          "stated); no_minimum = some service has none; fee_* = fee types it says clients pay (fee_commissions "
          "only for firms that act as a broker); conflict_* = conflicts it names; disciplinary_history = its Yes (true) / No "
          "(false) answer to 'Do you or your financial professionals have legal or disciplinary history?' (true when "
          "the firm or any professional has one; empty = answer not readable). A Yes is a disclosure, not a finding "
          "of wrongdoing. fetched = day of the download.",
          "form_crs/form_crs.csv.gz",
          ["crd", "crs_url", "doc_date", "dual_registrant", "services", "account_minimum", "no_minimum",
           "fee_asset_based", "fee_hourly", "fee_fixed", "fee_commissions", "fee_wrap", "fee_performance",
           "conflict_proprietary", "conflict_revenue_sharing", "conflict_third_party_payments",
           "conflict_principal_trading", "disciplinary_history", "fetched"]),
    Table("brochure_firm_year", "Fields from Form ADV Part 2A brochures per firm and year: custodians, tech stack, "
          "fee types, account minimum, annuity/alts platforms, succession plan.", "brochures/firm_year.csv.gz",
          ["crd", "year", "date", "firm_name", "brochures", "min_account", "custodians", "tech", "annuity_platforms",
           "alts_platforms", "fee_aum", "fee_flat", "fee_hourly", "fee_only", "commissions", "succession"]),
    Table("brochure_themes", "Investment themes and services a firm's own Form ADV Part 2A brochure says it offers, "
          "from its newest brochure year (all that year's brochures): direct indexing, tax-loss harvesting, private "
          "credit, private equity, real estate investments, alternatives, crypto, esg, annuities, insurance planning, "
          "estate planning, tax planning, tax preparation, 401(k) consulting, options strategies, separately managed "
          "accounts, model portfolios, and client niches physicians, athletes, business owners. themes is "
          "';'-separated. Text-derived (not a Form ADV check box): a theme needs an affirmative sentence with the "
          "firm as subject; negations, risk disclosures and boilerplate asset lists don't count, so a missing theme "
          "is not proof the firm doesn't do it. evidence is JSON: theme -> the brochure sentence that triggered it.",
          "brochure_themes/themes.csv.gz", ["crd", "firm_name", "year", "date", "brochures", "themes", "evidence"]),
    Table("brochure_themes_year", "brochure_themes per firm and brochure year (2007-today), for when a firm started "
          "or stopped describing a theme.", "brochure_themes/firm_year.csv.gz",
          ["crd", "year", "date", "firm_name", "brochures", "themes"]),
    Table("brochure_switches", "Custodian and tech additions/drops between a firm's consecutive brochure years.",
          "brochures/switches.csv", ["crd", "date", "field", "added", "dropped"]),
    Table("producers", "Licensed insurance producers (agents) in Florida, Texas, Iowa and Nevada, one row per person "
          "by NPN (national producer number), from the state insurance regulators' public files (FL and TX daily, IA "
          "weekly, NV on request). Florida, Iowa and Nevada list every agent licensed there, residents and "
          "non-residents, so agents from every state appear. license_states = which of these four states license the "
          "person (FL, IA, NV, TX); fl_residency = resident | nonresident in Florida. lines (comma-separated): life, "
          "annuity (any life license may sell fixed annuities), variable_annuity, health, pc (property and casualty), "
          "other (title, credit, travel, crop, preneed ...), adjuster; people licensed only as adjusters are left "
          "out. Nevada has no variable annuity line, and Nevada-only agents without a listed qualification get "
          "other. licenses lists the state license names (FL:..., IA:Life, NV:Health ...). city/state: the address "
          "of a state where the person is a resident, else the Florida business address, Texas, Iowa, Nevada. "
          "first_licensed = earliest issue date in any of the four states. carriers = number of distinct carriers "
          "appointing the person in Florida and Texas (see producer_appointments; Iowa and Nevada publish no "
          "appointments). crd = the IAPD rep with the same first and last name "
          "in the same state (unique on both sides; crd_match = name_city when a current branch is in the same "
          "city, else name_state): insurance-licensed investment advisers. Estimated from the license mix of matched "
          "agents, name_city links are about 99% right and name_state about 85%.",
          "producers/producers.csv.gz",
          ["npn", "name", "first_name", "last_name", "city", "state", "license_states", "fl_residency", "lines",
           "licenses", "first_licensed", "carriers", "crd", "crd_match"]),
    Table("producer_appointments", "Active carrier appointments of the producers in Florida and Texas (the only two "
          "states here that publish them): one row per "
          "person, state and carrier. carrier_code = Florida's own company code (FL) or the NAIC code (TX); "
          "carrier_naic = the NAIC code (Florida rows get it when the carrier name matches a Texas carrier). "
          "lines as in producers; since = earliest appointment date. Adjuster appointments left out.",
          "producers/appointments.csv.gz",
          ["npn", "state", "carrier", "carrier_code", "carrier_naic", "lines", "since"]),
    Table("producer_contacts", "Business contact details the state regulators publish for each producer they "
          "license: Florida (Department of Financial Services licensee files; DFS sets no reuse limits), else Iowa "
          "(Insurance Division on data.iowa.gov, CC BY 4.0: credit the Iowa Insurance Division), else Nevada "
          "(Division of Insurance producer lists, public records). source_state says which. Work email, business "
          "phone and, for Florida, business address (Iowa and Nevada do not say whether the street address is a "
          "business one, so address1/address2 are blank for them; city/state/zip are kept). email is blank unless "
          "it is on a work domain: free-mail (gmail, yahoo ...) and government addresses are never shipped, nor are "
          "mailing addresses, and anyone who opted out is left out. source_date = the day of the state files.",
          "producers/contacts.csv.gz",
          ["npn", "email", "phone", "address1", "address2", "city", "state", "zip", "source_date", "source_state"],
          gated=True, gate="contacts"),
    Table("brochure_emails", "Emails firms publish in their Form ADV Part 2A brochures (public SEC filings), from "
          "the newest brochure that lists each one. kind: person (local part matches a current rep at the firm: "
          "rep_crd, rep_name) | role (info@, compliance@ ...) | other. domain_match = the domain is on the firm's "
          "own Form ADV website. source_url opens the brochure. Free-mail, regulator and third-party addresses "
          "(e.g. compliance consultants) are left out, and so is anyone who opted out.",
          "brochure_emails/emails.csv.gz",
          ["crd", "firm_name", "email", "kind", "rep_crd", "rep_name", "brochure_id", "brochure_date", "source_url"],
          gated=True),
]
BY_NAME = {t.name: t for t in TABLES}
OPTOUT = emails.OPTOUT
optout_hash = emails.optout_hash


def find_source(data_root, src):
    """Newest data/<dir>/20*/<file>, or data/<dir>/<file> when it sits there directly."""
    d, f = Path(data_root) / Path(src).parent, Path(src).name
    if (d / f).exists():
        return d / f
    cands = sorted(p / f for p in d.glob("20*") if (p / f).exists())
    return cands[-1] if cands else None


def _header(path):
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", newline="") as fh:
        return next(csv.reader(fh))


def _load_csv(con, t, path):
    have = _header(path)
    cols = [c for c in t.cols if c in have]
    types = {c: "VARCHAR" for c in have if ID_RE.search(c)}
    opts, params = "", [str(path)]
    if types:  # DuckDB rejects an empty types map
        opts, params = ", types=?", params + [types]
    con.execute(f"create table {t.name} as select {', '.join(_q(c) for c in cols)} from "
                f"read_csv(?, header=true, sample_size=-1{opts})", params)


def _q(c):
    return '"' + c.replace('"', '""') + '"'


def _gz_json(path):
    with gzip.open(path, "rt") as fh:
        return json.load(fh)


def _websites(data_root, names):
    """crd -> (best website, every non-social URL on the current Form ADV)."""
    dirs = sorted(p for p in (Path(data_root) / "raw" / "adv_current").glob("20*") if p.is_dir())
    out = {}
    if not dirs:
        return out
    for p in dirs[-1].glob("*.txt.gz"):
        crd = p.name.split(".")[0]
        with gzip.open(p, "rt", errors="replace") as fh:
            text = fh.read()
        if urls := adv_websites(text):
            out[crd] = (pick_website(text, names.get(crd)), " ".join(urls))
    return out


def _write_rows(con, name, cols, rows, types):
    """Bulk load through a temp CSV: far faster than executemany for 100k+ rows."""
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerows(rows)
    try:
        sel = ", ".join(f"cast({_q(c)} as {types.get(c, 'VARCHAR')}) as {_q(c)}" for c in cols)
        con.execute(f"create table {name} as select {sel} from read_csv(?, header=true, all_varchar=true)",
                    [fh.name])
    finally:
        Path(fh.name).unlink()


def _build_core(con, data_root):
    snap = Path(data_root) / "events" / "snapshot"
    if not (snap / "firms.json.gz").exists():
        return []
    firms = _gz_json(snap / "firms.json.gz")
    web = _websites(data_root, {crd: f.get("name") for crd, f in firms.items()})
    _write_rows(con, "firms", ["crd", "name", "kind", "registered", "last_filed", "aum_m", "staff", "advisors", "city",
                               "state", "country", "website", "websites"],
                ([crd, f.get("name"), f.get("kind"), f.get("reg_dt"), f.get("filed"), f.get("aum_m"), f.get("staff"),
                  f.get("advisors"), f.get("city"), f.get("state"), f.get("country"), *web.get(crd, (None, None))]
                 for crd, f in firms.items()),
                {"aum_m": "DOUBLE", "staff": "INTEGER", "advisors": "INTEGER"})
    regs = {crd: f.get("reg_states") or [] for crd, f in firms.items()}
    _write_rows(con, "_firm_addr", ["crd", "mail_state", "reg_state"],
                ([crd, f.get("mail_state"), regs[crd][0] if f.get("kind") == "state" and len(regs[crd]) == 1 else None]
                 for crd, f in firms.items()), {})
    built = ["firms"]
    if not (snap / "people.json.gz").exists():
        return built
    people = _gz_json(snap / "people.json.gz")
    reps = {}
    rp = find_source(data_root, "iapd/reps.jsonl.gz")
    if rp:
        with gzip.open(rp, "rt") as fh:
            for line in fh:
                r = json.loads(line)
                reps[r["crd"]] = r
    names = {crd: f.get("name") for crd, f in firms.items()}
    for p in people.values():
        for fc, (_, fname) in p.get("cur", {}).items():
            names.setdefault(fc, fname)

    def person_rows():
        for crd, p in people.items():
            r = reps.get(crd, {})
            cur = p.get("cur", {})
            yield [crd, p.get("name"), ",".join(r.get("exams", [])), r.get("first"), ";".join(sorted(cur)),
                   "; ".join(v[1] for _, v in sorted(cur.items()))]

    def job_rows():
        for crd, p in people.items():
            r = reps.get(crd)
            branch = (r or {}).get("branch", {})
            spells = r["spells"] if r else [[fc, v[0], None] for fc, v in p.get("cur", {}).items()]
            for fc, start, end in spells:
                b = branch.get(fc) if end is None else None
                yield [crd, fc, names.get(fc), start, end, b[0] if b else None, b[1] if b else None]

    _write_rows(con, "people", ["crd", "name", "exams", "first_registered", "current_firm_crds", "current_firms"],
                person_rows(), {})
    _write_rows(con, "employment", ["crd", "firm_crd", "firm_name", "start", "end", "branch_city", "branch_state"],
                job_rows(), {})
    return built + ["people", "employment"]


def _fill_state(con):
    have = {r[0] for r in con.execute("select table_name from information_schema.tables").fetchall()}
    con.execute("alter table firms add column state_source varchar")
    con.execute("update firms set state = nullif(trim(state), ''), country = nullif(trim(country), '')")
    con.execute("update firms set state_source = 'main_office' where state is not null")
    # most accurate first, as measured against firms whose main office is known: regulator 99.3%, ADV filing 99.2%,
    # reps' branches 97.3%, mailing address 87.8%
    fills = [("state_regulator", "select crd, reg_state st from _firm_addr where reg_state is not null")]
    if "aum_reports" in have:
        fills.append(("adv_filing", "select crd, first(state order by as_of desc, filed desc) st from aum_reports "
                                    "where coalesce(state, '') <> '' group by crd"))
    fills += [("advisor_branches",
               "select crd, first(st order by n desc, st) st from (select firm_crd crd, branch_state st, count(*) n "
               "from employment where \"end\" is null and coalesce(branch_state, '') <> '' group by all) group by crd"),
              ("mailing_address", "select crd, mail_state st from _firm_addr where coalesce(mail_state, '') <> ''")]
    for source, sql in fills:
        con.execute(f"update firms set state = s.st, state_source = '{source}' from ({sql}) s "
                    "where s.crd = firms.crd and firms.state is null "
                    "and coalesce(firms.country, 'United States') = 'United States'")
    con.execute("update firms set country = 'United States' where country is null and state is not null")
    con.execute("drop table _firm_addr")


def _apply_email_policy(con, t, optout):
    """Replace the loaded brochure_emails table with only the rows riagraph/emails.py lets ship."""
    have = {r[0] for r in con.execute("select table_name from information_schema.tables").fetchall()}
    websites = dict(con.execute("select crd, websites from firms").fetchall()) if "firms" in have else {}
    cur = con.execute(f"select * from {t.name}")
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    cols = t.cols[:t.cols.index("rep_name") + 1] + ["domain_match"] + t.cols[t.cols.index("rep_name") + 1:]
    con.execute(f"drop table {t.name}")
    _write_rows(con, t.name, cols, ([r.get(c) for c in cols] for r in emails.shippable(rows, websites, optout)),
                {"domain_match": "BOOLEAN", "brochure_id": "BIGINT"})


def _apply_contact_policy(con, t, optout):
    """Gated contact tables: drop opted-out people, blank any email riagraph/emails.py would not ship."""
    cur = con.execute(f"select * from {t.name}")
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r)) for r in cur.fetchall()]
    con.execute(f"drop table {t.name}")

    def keep():
        for r in rows:
            if emails.is_opted_out(r.get("email"), optout):
                continue
            yield [r.get(c) if c != "email" else emails.contact_email(r.get("email")) for c in names]

    _write_rows(con, t.name, names, keep(), {})


def build(data_root, out_dir, log=print, ship_emails=False, optout=OPTOUT, ship_contacts=False):
    data_root, out_dir = Path(data_root), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db = out_dir / "riagraph.duckdb"
    db.unlink(missing_ok=True)
    as_of_p = data_root / "events" / "snapshot" / "date.txt"
    as_of = as_of_p.read_text().strip() if as_of_p.exists() else date.today().isoformat()
    con = duckdb.connect(str(db))
    sources, skipped, withheld = {}, [], []
    optout_set = emails.read_optout(Path(optout) if optout else None)
    try:
        for name in _build_core(con, data_root):
            sources[name] = "events/snapshot + iapd"
        for t in TABLES:
            if not t.src or t.name in sources:
                if not t.src and t.name not in sources:
                    skipped.append(t.name)
                continue
            p = find_source(data_root, t.src)
            if p and t.gated and not (ship_contacts if t.gate == "contacts" else ship_emails):
                withheld.append(t.name)
                log(f"withheld {t.name}: pass --ship-{t.gate} to include it")
                continue
            if not p:
                skipped.append(t.name)
                log(f"skip {t.name}: no {t.src}")
                continue
            _load_csv(con, t, p)
            if t.name == "brochure_emails":
                _apply_email_policy(con, t, optout_set)
            elif t.gated:
                _apply_contact_policy(con, t, optout_set)
            sources[t.name] = str(p.relative_to(data_root))
            log(f"{t.name}: {p.relative_to(data_root)}")
        if "firms" in sources:
            _fill_state(con)
            if not con.execute("select count(website) from firms").fetchone()[0]:
                skipped.append("firms.website")
                log("skip firms.website: no raw/adv_current/<date>/*.txt.gz (Form ADV text), websites are empty")
        counts = {n: con.execute(f"select count(*) from {n}").fetchone()[0] for n in sources}
        con.execute("create table _tables(name varchar, rows bigint, description varchar, source varchar)")
        con.executemany("insert into _tables values (?, ?, ?, ?)",
                        [[t.name, counts[t.name], t.desc, sources[t.name]] for t in TABLES if t.name in sources])
        con.execute("create table _meta(key varchar, value varchar)")
        con.executemany("insert into _meta values (?, ?)", [["as_of", as_of], ["built", _now()]])
        con.execute("checkpoint")
    finally:
        con.close()
    with open(db, "rb") as src, gzip.open(out_dir / "riagraph.duckdb.gz", "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    manifest = {"as_of": as_of, "built": _now(), "size_bytes": db.stat().st_size,
                "sha256_gz": sha256_file(out_dir / "riagraph.duckdb.gz"),
                "tables": {n: {"rows": counts[n], "source": sources[n]} for n in sources}, "skipped": skipped,
                "withheld": withheld, "optout_entries": len(optout_set)}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def scrub(db, hashes):
    """Delete opted-out rows from a built release in place: every table with an email column, where the address or
    its @domain hashes into `hashes` (see emails.optout_hash). Returns {table: rows deleted}; keeps _tables in step."""
    if not hashes:
        return {}
    con = duckdb.connect(str(db))
    try:
        con.execute("create temp table _optout(h varchar)")
        con.executemany("insert into _optout values (?)", [[h] for h in hashes])
        tables = [r[0] for r in con.execute(
            "select table_name from information_schema.columns where column_name = 'email' "
            "and table_schema = 'main' and table_name not like '\\_%' escape '\\' order by table_name").fetchall()]
        e = "lower(trim(email))"
        out = {}
        for t in tables:
            out[t] = con.execute(
                f"delete from {_q(t)} where email is not null and (sha256({e}) in (select h from _optout) "
                f"or sha256('@' || split_part({e}, '@', 2)) in (select h from _optout))").fetchone()[0]
            if out[t] and con.execute("select count(*) from information_schema.tables "
                                      "where table_name = '_tables'").fetchone()[0]:
                con.execute(f"update _tables set rows = (select count(*) from {_q(t)}) where name = ?", [t])
        con.execute("checkpoint")
        return out
    finally:
        con.close()


MAX_DROP = 0.2  # a table losing more rows than this since the last release means a source broke


def check(new, old, max_drop=MAX_DROP):
    """Problems that should stop `new` (a manifest) from replacing `old` (the published one, or None)."""
    problems = [f"{s} was skipped (its source is missing)" for s in new.get("skipped", [])]
    if not old:
        return problems
    if (new.get("built") or "") <= (old.get("built") or ""):
        problems.append(f"build {new.get('built')} is not newer than the published {old.get('built')}")
    tables = new.get("tables", {})
    for name, t in old.get("tables", {}).items():
        if name not in tables:
            problems.append(f"{name} is missing (had {t['rows']:,} rows)")
            continue
        before, now = t["rows"], tables[name]["rows"]
        if name == "events" and now < before:
            problems.append(f"events shrank from {before:,} to {now:,} rows (it only ever grows)")
        elif before and (before - now) / before > max_drop:
            problems.append(f"{name} dropped {round(100 * (before - now) / before)}% ({before:,} to {now:,} rows)")
    return problems


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
