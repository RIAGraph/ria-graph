import csv
import gzip
import io
import json
from pathlib import Path

import pytest


def _csv(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    data = buf.getvalue().encode()
    path.write_bytes(gzip.compress(data) if path.suffix == ".gz" else data)


def _json_gz(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(obj).encode()))


def make_data_root(root: Path, enrich: bool = False) -> Path:
    """A tiny pipeline output tree: two firms, three reps, one move, one team.

    enrich=True adds reps for `riagraph enrich`: 4 BOB SMITH (ACME, brochure email in ACME's first.last format),
    5 CARL DUAL (open at ACME and BETA, brochure email at BETA), 6 DEE NOBODY (BETA, no website, no evidence)."""
    d = "2026-01-15"
    ev = root / "events"
    _json_gz(ev / "snapshot" / "firms.json.gz", {
        "100": {"name": "ACME WEALTH", "kind": "sec", "reg_dt": "2010-05-01", "filed": "2025-03-01",
                "aum_m": 1500.0, "staff": 40, "advisors": 12, "city": "DENVER", "state": "CO"},
        "200": {"name": "BETA ADVISORS", "kind": "state", "reg_dt": "2019-01-01", "filed": "2025-02-01",
                "aum_m": 80.0, "staff": 3, "advisors": 2, "city": "AUSTIN", "state": "TX"},
    })
    people = {
        "1": {"name": "JANE DOE", "cur": {"100": ["2025-06-01", "ACME WEALTH"]}},
        "2": {"name": "JOHN ROE", "cur": {"100": ["2025-06-20", "ACME WEALTH"]}},
        "3": {"name": "AMY POE", "cur": {"200": ["2019-01-01", "BETA ADVISORS"]}},
    }
    if enrich:
        people.update({
            "4": {"name": "BOB SMITH JR", "cur": {"100": ["2020-01-01", "ACME WEALTH"]}},
            "5": {"name": "CARL DUAL", "cur": {"100": ["2024-01-01", "ACME WEALTH"], "200": ["2018-01-01",
                                                                                         "BETA ADVISORS"]}},
            "6": {"name": "DEE NOBODY", "cur": {"200": ["2021-01-01", "BETA ADVISORS"]}},
        })
    _json_gz(ev / "snapshot" / "people.json.gz", people)
    (ev / "snapshot" / "date.txt").write_text(d)
    _csv(ev / "events_all.csv.gz",
         ["date", "type", "subject_crd", "subject_name", "firm_crd", "firm_name", "from_crd", "from_name", "city",
          "state", "detail"],
         [["2025-06-01", "advisor_move", "1", "JANE DOE", "100", "ACME WEALTH", "200", "BETA ADVISORS", "DENVER",
           "CO", ""],
          ["2026-01-10", "aum_change", "100", "ACME WEALTH", "100", "ACME WEALTH", "", "", "DENVER", "CO",
           "1200 -> 1500"]])
    rep = [{"crd": "1", "spells": [["200", "2015-01-01", "2025-05-30"], ["100", "2025-06-01", None]],
            "branch": {"100": ["DENVER", "CO"]}, "exams": ["S65"], "first": "2015-01-01"},
           {"crd": "2", "spells": [["100", "2025-06-20", None]], "branch": {}, "exams": [], "first": "2020-01-01"},
           {"crd": "3", "spells": [["200", "2019-01-01", None]], "branch": {"200": ["AUSTIN", "TX"]},
            "exams": ["S66"], "first": "2019-01-01"}]
    if enrich:
        rep += [{"crd": "4", "spells": [["100", "2020-01-01", None]], "branch": {}, "exams": [], "first": "2020-01-01"},
                {"crd": "5", "spells": [["200", "2018-01-01", None], ["100", "2024-01-01", None]], "branch": {},
                 "exams": [], "first": "2018-01-01"},
                {"crd": "6", "spells": [["200", "2021-01-01", None]], "branch": {}, "exams": [], "first": "2021-01-01"}]
    p = root / "iapd" / d / "reps.jsonl.gz"
    p.parent.mkdir(parents=True)
    p.write_bytes(gzip.compress("\n".join(json.dumps(r) for r in rep).encode()))

    adv = root / "adv" / d
    _csv(adv / "owners.csv.gz",
         ["crd", "year", "filed", "schedule", "name", "kind", "title", "entity", "acquired", "code", "control",
          "owner_crd", "secret"],
         [["100", "2024", "2024-03-01", "A", "DOE, JANE", "I", "CEO", "", "2010-05", "D", "Y", "1", "x"],
          ["100", "current", "2025-03-01", "A", "DOE, JANE", "I", "CEO", "", "2010-05", "E", "Y", "1", "x"]])
    _csv(adv / "roles.csv.gz",
         ["crd", "name", "firm_crd", "firm_name", "role", "title", "owner_code", "ownership", "yrs_at_firm",
          "book_owner"],
         [["1", "JANE DOE", "100", "ACME WEALTH", "owner", "CEO", "E", "75%+", "0.6", "Y"]])
    _csv(adv / "custodians.csv.gz", ["crd", "year", "filed", "custodian", "sec_number", "amount"],
         [["100", "current", "2025-03-01", "SCHWAB", "008-12345", "900000000"]])
    _csv(adv / "items.csv.gz",
         ["crd", "year", "filed", "services", "services_other", "client_types", "compensation", "other_business",
          "affiliations", "broker_dealer", "bd_affiliate", "bd_reps", "insurance", "wrap", "sma_equity_pct",
          "sma_fixed_income_pct", "sma_derivatives_pct", "sma_funds_pct", "sma_private_funds_pct", "sma_cash_pct",
          "sma_other_pct", "tags"],
         [["100", "2024", "2024-03-01", "financial planning", "", "individuals", "percent of AUM", "", "", "0", "0", "",
           "0", "0", "", "", "", "", "", "", "", "financial planning; aum fee"],
          ["100", "current", "2025-03-01", "financial planning; pension consulting", "", "individuals",
           "percent of AUM", "insurance broker or agent", "broker-dealer", "0", "1", "4", "1", "0", "70", "30", "", "",
           "", "", "", "financial planning; pension consulting; aum fee; hybrid; affiliated broker-dealer; insurance; "
           "equities; fixed income"],
          ["200", "2024", "2024-03-01", "portfolio management (institutions)", "", "pension and profit sharing plans",
           "percent of AUM", "", "", "0", "0", "", "0", "0", "", "", "", "", "", "", "",
           "institutional; aum fee; retirement plans"]])
    _csv(root / "aum" / d / "nowcast.csv",
         ["crd", "name", "state", "last_as_of", "last_filed", "last_aum_m", "months_since", "market_roll_m",
          "nowcast_m", "low_m", "high_m", "organic_rate_est", "last_organic_pct"],
         [["100", "ACME WEALTH", "CO", "2024-12-31", "2025-03-01", "1500", "12", "1650", "1700", "1600", "1800",
           "0.05", "0.04"]])
    _csv(root / "aum" / d / "industry.csv", ["year", "size_band", "firms"], [["2024", "100m-1b", "5000"]])
    _csv(root / "formd" / d / "recipients.csv.gz",
         ["accession", "offering_id", "filed", "cik", "issuer", "is_fund", "fund_type", "recipient", "rep_crd",
          "rep_in_iapd", "rep_firms_now", "bd_crd", "bd_name", "internal_flag", "city", "state", "states"],
         [["a1", "o1", "2024-01-01", "999", "FUND LP", "1", "PE", "JANE DOE", "1", "1", "100", "77", "BIG BD", "1",
           "DENVER", "CO", "CO"]])
    _csv(root / "formd" / d / "people.csv.gz",
         ["cik", "name", "is_entity", "roles", "clarification", "street", "city", "state", "zip", "first_seen",
          "last_seen", "filings"],
         [["999", "JANE DOE", "0", "Executive Officer", "", "1 HOME ST", "DENVER", "CO", "80202", "2024-01-01",
           "2024-01-01", "1"]])
    _csv(root / "teams" / d / "teams.csv",
         ["team_id", "from_crd", "from_name", "to_crd", "to_name", "first_move", "last_move", "size", "city", "state",
          "to_firm_size", "repeat"],
         [["T1", "200", "BETA ADVISORS", "100", "ACME WEALTH", "2025-06-01", "2025-06-20", "2", "DENVER", "CO", "40",
           "0"]])
    _csv(root / "teams" / d / "team_members.csv", ["team_id", "crd", "name", "moved"],
         [["T1", "1", "JANE DOE", "2025-06-01"], ["T1", "2", "JOHN ROE", "2025-06-20"]])
    ev = json.dumps({"direct indexing": "We offer direct indexing to taxable clients.",
                     "estate planning": "Our planning covers estate planning."})
    _csv(root / "brochure_themes" / d / "themes.csv.gz",
         ["crd", "firm_name", "year", "date", "brochures", "themes", "evidence"],
         [["100", "ACME WEALTH", "2026", "2026-03-01", "1", "direct indexing;estate planning", ev],
          ["200", "BETA ADVISORS", "2026", "2026-01-01", "2", "", "{}"]])
    _csv(root / "brochure_themes" / d / "firm_year.csv.gz",
         ["crd", "year", "date", "firm_name", "brochures", "themes"],
         [["100", "2024", "2024-03-01", "ACME WEALTH", "1", "estate planning"],
          ["100", "2026", "2026-03-01", "ACME WEALTH", "1", "direct indexing;estate planning"],
          ["200", "2026", "2026-01-01", "BETA ADVISORS", "2", ""]])
    _csv(root / "branch_teams" / d / "branch_teams.csv",
         ["team_id", "firm_crd", "firm_name", "branch_city", "branch_state", "size", "branch_reps", "score",
          "confidence", "signals", "together_since"],
         [["100-1", "100", "ACME WEALTH", "DENVER", "CO", "2", "2", "2", "medium", "moved_together 1", "2025-06-20"]])
    _csv(root / "branch_teams" / d / "branch_team_members.csv", ["team_id", "crd", "name", "start", "links"],
         [["100-1", "1", "JANE DOE", "2025-06-01", "1"], ["100-1", "2", "JOHN ROE", "2025-06-20", "1"]])
    _csv(root / "brochure_emails" / d / "emails.csv.gz",
         ["crd", "firm_name", "email", "kind", "rep_crd", "rep_name", "brochure_id", "brochure_date", "source_url"],
         [["100", "ACME WEALTH", e, k, rc, rn, "12", "2026-03-01", "https://x/?BRCHR_VRSN_ID=12"]
          for e, k, rc, rn in [("jane.doe@acmewealth.com", "person", "1", "JANE DOE"),
                               ("info@acmewealth.com", "role", "", ""),
                               ("jdoe@gmail.com", "person", "1", "JANE DOE"),
                               ("complaints@sec.gov", "role", "", ""),
                               ("ag@ag.state.nv.us", "other", "", ""),
                               ("bob@dinsmore.com", "other", "", ""),
                               ("pat@optdomain.com", "other", "", "")]]
         + [[c, "X", "bob@dinsmore.com", "other", "", "", "9", "2026-01-01", "u"] for c in ("200", "300")]
         + [["200", "BETA ADVISORS", e, "other", "", "", "21", "2026-01-01", "u"]
            for e in ("amy@betaadv.com", "gone@betaadv.com", "sam@consult.com")]
         + [["300", "X", "sam@consult.com", "other", "", "", "9", "2026-01-01", "u"]]
         + ([["100", "ACME WEALTH", "bob.smith@acmewealth.com", "person", "4", "BOB SMITH", "12", "2026-03-01",
              "https://x/?BRCHR_VRSN_ID=12"],
             ["200", "BETA ADVISORS", "carl@betaadv.com", "person", "5", "CARL DUAL", "21", "2026-01-01", "u21"]]
            if enrich else []))
    rd = root / "rep_details" / d
    _csv(rd / "disclosures.csv.gz",
         ["crd", "customer_complaint", "regulatory", "criminal", "civil", "termination", "bankruptcy", "bond",
          "judgment", "investigation", "types"],
         [["2", "true", "false", "false", "false", "true", "false", "false", "false", "false",
           "customer complaint; termination"]])
    _csv(rd / "designations.csv.gz", ["crd", "designation"],
         [["1", "Certified Financial Planner"], ["3", "Chartered Financial Analyst"]])
    _csv(rd / "outside_business.csv.gz", ["crd", "description"], [["1", "Licensed insurance agent"]])
    _csv(root / "firm_disclosures" / d / "firm_disclosures.csv.gz",
         ["crd", "as_of", "filed", "criminal", "regulatory_sec_cftc", "regulatory_other", "regulatory_sro",
          "authorization_revoked", "pending_proceeding", "civil", "pending_civil", "items", "types", "drp_filed",
          "drps_firm", "drps_affiliates", "drps_criminal", "drps_regulatory", "drps_civil"],
         [["100", d, "2025-03-01", "false", "true", "false", "true", "false", "false", "false", "false",
           "11C(4); 11E(2)", "SEC/CFTC regulatory; SRO regulatory", "2024-03-15", "1", "2", "0", "3", "0"]])
    sa = root / "sec_actions" / d
    _csv(sa / "sec_actions.csv.gz", ["release_no", "date", "kind", "title", "file_no", "advisers_act", "url", "has_text"],
         [["34-1, IA-9", "2024-05-01", "administrative", "Acme Wealth LLC", "3-1", "true", "https://x/ia-9.pdf", "true"],
          ["LR-7", "2023-02-01", "litigation", "John Roe", "", "false", "https://x/lr-7", "true"],
          ["LR-8", "2023-03-01", "litigation", "Someone Else", "", "false", "https://x/lr-8", "true"]])
    _csv(sa / "sec_action_matches.csv.gz", ["release_no", "date", "firm_crd", "crd", "method", "role"],
         [["34-1, IA-9", "2024-05-01", "100", "", "name_state", "respondent"],
          ["LR-7", "2023-02-01", "", "2", "crd_in_text", "respondent"],
          ["LR-8", "2023-03-01", "100", "", "crd_in_text", "mentioned"]])
    fid = root / "firm_ids" / d
    _csv(fid / "broker_dealers.csv",
         ["sec_number", "cik", "name", "street", "street2", "city", "state", "zip", "crd", "crd_match", "ria_crd",
          "affiliated_rias"],
         [["8-70001", "9000", "ACME SECURITIES, INC.", "1 MAIN ST", "", "DENVER", "CO", "80202", "77", "adv_related",
           "", "1"],
          ["8-70002", "0123", "BETA ADVISORS", "2 ELM", "", "AUSTIN", "TX", "73301", "200", "name_state", "200", "0"]])
    _csv(fid / "bd_affiliations.csv", ["ria_crd", "bd_sec_number", "bd_crd", "bd_name", "bd_active"],
         [["100", "8-70001", "77", "ACME SECURITIES, INC.", "true"]])
    _csv(fid / "firm_lei.csv",
         ["crd", "lei", "method", "gleif_name", "gleif_status", "entity_status", "gleif_city", "gleif_state"],
         [["100", "5493002789CX3L0CJP65", "adv_1p", "ACME WEALTH, LLC", "ISSUED", "ACTIVE", "DENVER", "CO"]])
    _csv(root / "deals" / d / "deals.csv",
         ["date", "year", "kind", "target_crd", "target_name", "target_aum_m", "aum_as_of", "acquirer_name",
          "acquirer_crd", "acquirer_deals", "pe_backed", "confidence", "adv_year", "evidence"],
         [["2025-06", "2025", "new_control_owner", "200", "BETA ADVISORS", "80", "2024-12", "ACME WEALTH", "100",
           "3", "false", "high", "current", "Form ADV current vs 2024: new owners ACME WEALTH (Schedule A, 75%+)"],
          ["2023-11-10", "2023", "absorbed", "300", "GAMMA LLC", "50.5", "2022-12", "ACME WEALTH", "100", "3",
           "false", "high", "", "Registration ended 2023-11-10; 2 of its last 2 advisors joined ACME WEALTH"],
          ["2012-01", "2012", "new_control_owner", "100", "ACME WEALTH", "", "", "DOE HOLDINGS LLC", "", "1",
           "false", "low", "2012", "late"]])
    _csv(root / "form_crs" / d / "form_crs.csv.gz",
         ["crd", "crs_url", "doc_date", "dual_registrant", "services", "account_minimum", "no_minimum",
          "fee_asset_based", "fee_hourly", "fee_fixed", "fee_commissions", "fee_wrap", "fee_performance",
          "conflict_proprietary", "conflict_revenue_sharing", "conflict_third_party_payments",
          "conflict_principal_trading", "disciplinary_history", "fetched"],
         [["100", "https://reports.adviserinfo.sec.gov/crs/crs_100.pdf", "2026-03-31", "false",
           "financial planning; portfolio management", "250000", "false", "true", "true", "false", "false",
           "false", "false", "false", "false", "true", "false", "false", "2026-12-17"]])
    ac = root / "raw" / "adv_current" / d / "100.txt.gz"
    ac.parent.mkdir(parents=True)
    ac.write_bytes(gzip.compress(b"Publicly Available Social Media Platform: www.linkedin.com/acme\n"
                                 b"Publicly Available Social Media Platform: www.acmewealth.com\n"))
    return root


@pytest.fixture
def data_root(tmp_path):
    return make_data_root(tmp_path / "data")


@pytest.fixture
def built_db(data_root, tmp_path):
    from riagraph import release
    out = tmp_path / "release"
    release.build(data_root, out)
    return out / "riagraph.duckdb"


@pytest.fixture(autouse=True)
def _no_auto_update(monkeypatch):
    """Tests never start a background download (test_autoupdate.py turns it back on with a fake spawn)."""
    monkeypatch.setenv("RIAGRAPH_NO_AUTO_UPDATE", "1")
