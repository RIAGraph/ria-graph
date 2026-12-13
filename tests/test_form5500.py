import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import form5500 as f5


def test_norm_name_strips_suffixes_and_unifies_spelling():
    assert f5.norm_name("Smith & Jones Advisers, L.L.C.") == "SMITH AND JONES ADVISORS"
    assert f5.norm_name("THE VANGUARD GROUP, INC.") == "VANGUARD GROUP"
    assert f5.norm_name("CapFinancial Partners LLC") == "CAPFINANCIAL PARTNERS"
    assert f5.norm_name("  ") == ""


def test_pension_codes_split_into_pairs():
    assert f5.pension_codes("2E2J2K3D") == ["2E", "2J", "2K", "3D"]
    assert f5.pension_codes("") == []
    assert f5.is_401k("2E2J") and not f5.is_401k("1A")


def test_role_from_codes():
    assert f5.role({"27", "50"}) == "advisor"
    assert f5.role({"26"}) == "advisor"
    assert f5.role({"15", "64"}) == "recordkeeper"
    assert f5.role({"15", "27"}) == "recordkeeper"  # bundled recordkeeper that also sells advice
    assert f5.role({"17"}) == "consultant"
    assert f5.role({"10"}) == ""


def test_managed_account_providers_are_flagged():
    assert f5.is_managed_account("STRATEGIC ADVISORS, INC.")
    assert f5.is_managed_account("MORNINGSTAR INVESTMENT MANAGEMENT L")
    assert f5.is_managed_account("EMPOWER ADVISORY GROUP, LLC")
    assert not f5.is_managed_account("CAPFINANCIAL PARTNERS LLC")


def make_index():
    return f5.FirmIndex([
        ("100", "CapFinancial Partners, LLC", "NC"),
        ("200", "Summit Wealth Advisors LLC", "CO"),
        ("201", "Summit Wealth Advisors, Inc.", "TX"),
        ("300", "Northwestern Retirement Plan Consultants Group LLC", "WI"),
        ("400", "Beta Capital", "NY"),
        ("400", "Beta Capital Management LLC", "NY"),  # legal name of the same firm
    ])


def test_firm_index_unique_name_matches():
    assert make_index().match("CAPFINANCIAL PARTNERS LLC", "NC") == ("100", "name")
    assert make_index().match("CAPFINANCIAL PARTNERS LLC", "") == ("100", "name")


def test_firm_index_uses_state_to_break_ties():
    idx = make_index()
    assert idx.match("SUMMIT WEALTH ADVISORS", "TX") == ("201", "name+state")
    assert idx.match("SUMMIT WEALTH ADVISORS", "FL") == (None, "ambiguous")


def test_firm_index_matches_names_truncated_at_35_chars():
    # Schedule C cuts names at 35 characters.
    truncated = "NORTHWESTERN RETIREMENT PLAN CONSUL"
    assert len(truncated) == 35
    assert make_index().match(truncated, "WI") == ("300", "truncated")


def test_firm_index_no_match():
    assert make_index().match("UNKNOWN PLANNERS", "CA") == (None, "")


def test_ein_propagation_only_when_matches_agree():
    rows = [
        {"ein": "111", "crd": "100"}, {"ein": "111", "crd": ""},
        {"ein": "222", "crd": "200"}, {"ein": "222", "crd": "201"}, {"ein": "222", "crd": ""},
        {"ein": "", "crd": ""},
    ]
    f5.propagate_by_ein(rows)
    assert rows[1]["crd"] == "100" and rows[1]["match"] == "ein"
    assert rows[4]["crd"] == ""  # conflicting CRDs for EIN 222
    assert rows[5]["crd"] == ""


def test_dedupe_filings_keeps_latest_received():
    rows = [
        {"ACK_ID": "a", "SPONS_DFE_EIN": "1", "SPONS_DFE_PN": "001", "FORM_PLAN_YEAR_BEGIN_DATE": "2023-01-01",
         "DATE_RECEIVED": "2024-07-01"},
        {"ACK_ID": "b", "SPONS_DFE_EIN": "1", "SPONS_DFE_PN": "001", "FORM_PLAN_YEAR_BEGIN_DATE": "2023-01-01",
         "DATE_RECEIVED": "2024-10-01"},
        {"ACK_ID": "c", "SPONS_DFE_EIN": "1", "SPONS_DFE_PN": "002", "FORM_PLAN_YEAR_BEGIN_DATE": "2023-01-01",
         "DATE_RECEIVED": "2024-07-01"},
    ]
    kept = f5.dedupe_filings(rows)
    assert sorted(r["ACK_ID"] for r in kept) == ["b", "c"]


def test_rk_family_ignores_entity_variants():
    assert f5.rk_family("EMPOWER ANNUITY INSURANCE COMPANY O") == f5.rk_family("Empower Retirement, LLC")
    assert f5.rk_family("THE VANGUARD GROUP, INC.") == "VANGUARD"
    assert f5.rk_family("AMERICAN UNITED LIFE INSURANCE CO") != f5.rk_family("AMERICAN FUNDS SERVICE COMPANY")


def py(advisors=(), rks=()):
    return {"advisors": set(advisors), "recordkeepers": set(rks)}


def test_find_switches():
    plans = {
        ("1", "001"): {2021: py(["crd:100"], ["FIDELITY"]), 2022: py(["crd:200"], ["FIDELITY"]),
                       2023: py(["crd:200", "crd:300"], ["EMPOWER"])},
        ("2", "001"): {2021: py(["crd:100"], ["ADP"]), 2023: py(["crd:400"], ["ADP"])},  # gap year: no compare
        ("3", "001"): {2022: py(["crd:100"], ["ADP"]), 2023: py([], ["ADP"])},
    }
    got = {(k, s["year"], s["kind"]) for k, rows in [(k, f5.find_switches({k: v})) for k, v in plans.items()]
           for s in rows}
    assert (("1", "001"), 2022, "advisor_replaced") in got
    assert (("1", "001"), 2023, "advisor_added") in got
    assert (("1", "001"), 2023, "recordkeeper_replaced") in got
    assert (("3", "001"), 2023, "advisor_dropped") in got
    assert not any(k == ("2", "001") for k, _, _ in got)
    rep = next(s for s in f5.find_switches({("1", "001"): plans[("1", "001")]}) if s["kind"] == "advisor_replaced")
    assert rep["from"] == "crd:100" and rep["to"] == "crd:200"


def test_ria_book_counts_wins_and_losses():
    plan_rows = [
        {"year": 2022, "advisor_crds": "100", "participants": 50, "assets": 1e6},
        {"year": 2022, "advisor_crds": "100;200", "participants": 10, "assets": 2e6},
    ]
    switches = [{"year": 2022, "kind": "advisor_replaced", "from": "crd:300", "to": "crd:100"}]
    book = {(r["crd"], r["year"]): r for r in f5.ria_book(plan_rows, switches)}
    assert book[("100", 2022)]["plans"] == 2 and book[("100", 2022)]["plan_assets"] == 3e6
    assert book[("100", 2022)]["plans_won"] == 1
    assert book[("300", 2022)]["plans_lost"] == 1 and book[("300", 2022)]["plans"] == 0


def test_year_files_do_not_match_longer_file_names(tmp_path, monkeypatch):
    monkeypatch.setattr(f5, "RAW", tmp_path)
    (tmp_path / "2023").mkdir()
    for n in ("F_SCH_C_PART1_ITEM2_2023_Latest.zip", "F_SCH_C_PART1_ITEM2_CODES_2023_Latest.zip",
              "F_5500_2023_Latest.zip", "F_5500_SF_2023_Latest.zip"):
        (tmp_path / "2023" / n).write_bytes(b"x")
    assert [p.name for p in f5.year_files("F_SCH_C_PART1_ITEM2")] == ["F_SCH_C_PART1_ITEM2_2023_Latest.zip"]
    assert [p.name for p in f5.year_files("F_5500")] == ["F_5500_2023_Latest.zip"]


def test_plan_consultants_are_not_managed_accounts():
    for name in ("NFP RETIREMENT INC", "MERCER INVESTMENTS LLC", "AON HEWITT", "LINCOLN INVESTMENT PLANNING",
                 "NEWPORT CAPITAL GROUP", "WILLIS TOWERS WATSON"):
        assert not f5.is_managed_account(name), name
    assert f5.is_managed_account("LINCOLN FINANCIAL GROUP")


def aum_index():
    return f5.FirmIndex([
        ("1", "CapFinancial Partners, LLC", "NC"), ("2", "CapFinancial Partners LLC", "NC"),
        ("3", "Merrill Lynch, Pierce, Fenner & Smith Incorporated", "NY"),
        ("4", "Raymond James & Associates, Inc.", "FL"), ("5", "Raymond James Financial Services Advisors", "FL"),
        ("6", "Gallagher Benefit Services, Inc.", "IL"),
        ("7", "Summit Advisors", "CO"), ("8", "Summit Advisors Group", "TX"),
    ], aum={"1": 100000.0, "2": 50.0, "3": 900000.0, "4": 400000.0, "5": 60000.0, "6": 5000.0, "7": 300.0,
            "8": 200.0})


def test_ambiguous_names_resolved_by_much_larger_aum():
    assert aum_index().match("CAPFINANCIAL PARTNERS LLC", "") == ("1", "name+aum")


def test_dba_suffix_is_dropped():
    assert aum_index().match("GALLAGHER BENEFIT SERVICES INC DBA", "IL") == ("6", "dba")
    assert aum_index().match("CAPFINANCIAL PARTNERS LLC DBA CAPTR", "NC") == ("1", "dba")


def test_prefix_match_needs_two_tokens_and_a_clear_aum_leader():
    assert aum_index().match("MERRILL LYNCH", "") == ("3", "prefix")
    assert aum_index().match("RAYMOND JAMES", "") == ("4", "prefix")
    assert aum_index().match("SUMMIT", "") == (None, "")  # one token: never prefix-matched
    assert aum_index().match("SUMMIT ADVISORS GR", "")[0] is None  # no clear leader (300 vs 200) -> no guess


def test_same_family_name_variants_are_not_switches():
    plans = {("1", "001"): {2021: py(["name:MORGAN STANLEY"], ["FIDELITY"]),
                            2022: py(["name:MORGAN STANLEY SMITH BARNEY"], ["FIDELITY"])}}
    fam = {"name:MORGAN STANLEY": "MORGAN STANLEY", "name:MORGAN STANLEY SMITH BARNEY": "MORGAN STANLEY"}
    assert f5.find_switches(plans, fam) == []
    assert f5.adv_family("Morgan Stanley Smith Barney LLC") == f5.adv_family("MORGAN STANLEY")


def test_mass_moves_are_tagged_as_migrations():
    # 40 of GREAT WEST's 50 plans "move" to EMPOWER in one year (a rebrand); 2 of FIDELITY's 100 move to VANGUARD.
    sw = ([{"year": 2022, "kind": "recordkeeper_replaced", "from": "GREAT WEST", "to": "EMPOWER"}] * 40
          + [{"year": 2022, "kind": "recordkeeper_replaced", "from": "FIDELITY", "to": "VANGUARD"}] * 2
          + [{"year": 2022, "kind": "advisor_replaced", "from": "crd:9", "to": "crd:8"}] * 12)
    sw = [dict(s) for s in sw]
    base = {("recordkeeper", 2021, "GREAT WEST"): 50, ("recordkeeper", 2021, "FIDELITY"): 100,
            ("advisor", 2021, "crd:9"): 20}
    f5.flag_migrations(sw, base)
    kinds = collections.Counter(s["kind"] for s in sw)
    assert kinds == {"recordkeeper_migrated": 40, "recordkeeper_replaced": 2, "advisor_migrated": 12}


def test_plan_counts_per_provider_and_year():
    plans = {("1", "001"): {2021: py(["crd:9"], ["FIDELITY"])}, ("2", "001"): {2021: py(["crd:9"], ["ADP"])}}
    base = f5.provider_plan_counts(plans)
    assert base[("advisor", 2021, "crd:9")] == 2 and base[("recordkeeper", 2021, "ADP")] == 1


def test_a_migration_pair_counts_in_every_year():
    sw = ([{"year": 2022, "kind": "recordkeeper_replaced", "from": "GREAT WEST", "to": "EMPOWER"}] * 40
          + [{"year": 2023, "kind": "recordkeeper_replaced", "from": "GREAT WEST", "to": "EMPOWER"}] * 3)
    sw = [dict(s) for s in sw]
    f5.flag_migrations(sw, {("recordkeeper", 2021, "GREAT WEST"): 50, ("recordkeeper", 2022, "GREAT WEST"): 60})
    assert all(s["kind"] == "recordkeeper_migrated" for s in sw)


# ---------- Form 5500-SF and Schedule A ----------

SF_ROW = {"ACK_ID": "sf1", "SF_PLAN_YEAR_BEGIN_DATE": "2024-01-01", "DATE_RECEIVED": "2025-01-03",
          "SF_SPONS_EIN": "470871940", "SF_PLAN_NUM": "001",
          "SF_PLAN_NAME": "NORTH TEXAS COMPRESSION, INC. 401(K) PROFIT SHARING AND TRUST",
          "SF_SPONSOR_NAME": "NORTH TEXAS COMPRESSION, INC.", "SF_SPONS_US_CITY": "BRIDGEPORT",
          "SF_SPONS_US_STATE": "TX", "SF_SPONS_US_ZIP": "76426", "SF_SPONS_PHONE_NUM": "9406835025",
          "SF_BUSINESS_CODE": "211120", "SF_TOT_PARTCP_BOY_CNT": "15", "SF_TYPE_PENSION_BNFT_CODE": "2E2J2K2F2G3D3H",
          "SF_NET_ASSETS_EOY_AMT": "352707", "SF_BROKER_FEES_PAID_AMT": "1200", "SF_ADMIN_SRVC_PROVIDERS_AMT": "1195",
          "SF_PREPARER_FIRM_NAME": "ACME PENSION SERVICES", "SF_FDCRY_TRUSTE_CUST_NAME": "CHARLES SCHWAB TRUST CO"}


def test_sf_filing_maps_to_the_5500_columns():
    f = f5.sf_filing(SF_ROW)
    assert f["ACK_ID"] == "sf1" and f["FORM"] == "5500-SF"
    assert f["FORM_PLAN_YEAR_BEGIN_DATE"] == "2024-01-01" and f["SPONS_DFE_EIN"] == "470871940"
    assert f["SPONS_DFE_PN"] == "001" and f["SPONSOR_DFE_NAME"] == "NORTH TEXAS COMPRESSION, INC."
    assert f["SPONS_DFE_MAIL_US_STATE"] == "TX" and f["TOT_PARTCP_BOY_CNT"] == "15"
    assert f["TYPE_PENSION_BNFT_CODE"] == "2E2J2K2F2G3D3H" and f["SCH_C_ATTACHED_IND"] == ""
    assert f["NET_ASSETS_EOY_AMT"] == "352707" and f["BROKER_FEES_PAID_AMT"] == "1200"
    assert f["ADMIN_FEES_AMT"] == "1195"
    assert f5.is_401k(f["TYPE_PENSION_BNFT_CODE"])


def test_sf_welfare_only_filings_are_skipped():
    assert f5.sf_filing({**SF_ROW, "SF_TYPE_PENSION_BNFT_CODE": "", "SF_TYPE_WELFARE_BNFT_CODE": "4A"}) is None


def test_full_5500_filing_reads_missing_columns_as_blank():
    r = {c: "x" for c in f5.FILING_COLS if c != "SCH_C_ATTACHED_IND"}
    f = f5.full_filing(r)
    assert f["FORM"] == "5500" and f["SCH_C_ATTACHED_IND"] == "" and f["ACK_ID"] == "x"


def test_amounts_over_100m_are_typos():
    assert f5.amount("22267") == 22267.0 and f5.amount("") is None
    assert f5.amount("563333333333333") is None and f5.amount("100000000") == 100000000.0


def test_dedupe_prefers_latest_across_forms():
    full = f5.full_filing({**{c: "" for c in f5.FILING_COLS}, "ACK_ID": "a", "SPONS_DFE_EIN": "1",
                           "SPONS_DFE_PN": "001", "FORM_PLAN_YEAR_BEGIN_DATE": "2024-01-01",
                           "DATE_RECEIVED": "2025-07-01"})
    sf = f5.sf_filing({**SF_ROW, "ACK_ID": "b", "SF_SPONS_EIN": "1", "DATE_RECEIVED": "2025-09-01"})
    assert [r["ACK_ID"] for r in f5.dedupe_filings([full, sf])] == ["b"]


SCH_A = [{"ACK_ID": "a1", "FORM_ID": "4", "INS_CARRIER_NAME": "BLUE CROSS AND BLUE SHIELD OF NORTH CAROLINA",
          "INS_CARRIER_NAIC_CODE": "54631", "INS_PRSN_COVERED_EOY_CNT": "873", "WLFR_BNFT_HEALTH_IND": "1",
          "PENSION_EOY_GEN_ACCT_AMT": ""},
         {"ACK_ID": "a1", "FORM_ID": "5", "INS_CARRIER_NAME": "PRINCIPAL LIFE INSURANCE CO",
          "INS_CARRIER_NAIC_CODE": "61271", "INS_PRSN_COVERED_EOY_CNT": "40", "WLFR_BNFT_HEALTH_IND": "0",
          "PENSION_EOY_GEN_ACCT_AMT": "125000"}]
SCH_A_P1 = [{"ACK_ID": "a1", "FORM_ID": "4", "ROW_ORDER": "1", "INS_BROKER_NAME": "SEUBERT & ASSOCIATES",
             "INS_BROKER_US_CITY": "PITTSBURGH", "INS_BROKER_US_STATE": "PA", "INS_BROKER_US_ZIP": "15212",
             "INS_BROKER_COMM_PD_AMT": "22267", "INS_BROKER_FEES_PD_AMT": "", "INS_BROKER_CODE": "3"},
            {"ACK_ID": "a1", "FORM_ID": "5", "ROW_ORDER": "1", "INS_BROKER_NAME": "ACME WEALTH ADVISORS LLC",
             "INS_BROKER_US_CITY": "DALLAS", "INS_BROKER_US_STATE": "TX", "INS_BROKER_US_ZIP": "75201",
             "INS_BROKER_COMM_PD_AMT": "1000", "INS_BROKER_FEES_PD_AMT": "250", "INS_BROKER_CODE": "7"},
            {"ACK_ID": "a1", "FORM_ID": "4", "ROW_ORDER": "2", "INS_BROKER_NAME": "TYPO AGENCY",
             "INS_BROKER_US_CITY": "", "INS_BROKER_US_STATE": "", "INS_BROKER_US_ZIP": "",
             "INS_BROKER_COMM_PD_AMT": "563333333333333", "INS_BROKER_FEES_PD_AMT": "", "INS_BROKER_CODE": "3"},
            {"ACK_ID": "zz", "FORM_ID": "1", "ROW_ORDER": "1", "INS_BROKER_NAME": "NOT OUR FILING",
             "INS_BROKER_US_CITY": "", "INS_BROKER_US_STATE": "", "INS_BROKER_US_ZIP": "",
             "INS_BROKER_COMM_PD_AMT": "5", "INS_BROKER_FEES_PD_AMT": "", "INS_BROKER_CODE": "3"}]


def test_schedule_a_brokers():
    by_ack = {"a1": {"ACK_ID": "a1", "SPONS_DFE_EIN": "251255405", "SPONS_DFE_PN": "526",
                     "FORM_PLAN_YEAR_BEGIN_DATE": "2016-01-01", "SPONSOR_DFE_NAME": "ACME HEALTH PLAN",
                     "SPONS_DFE_MAIL_US_STATE": "NC"}}
    index = f5.FirmIndex([("777", "Acme Wealth Advisors, LLC", "TX"), ("888", "Seubert & Associates", "PA")])
    rows = f5.schedule_a_brokers(SCH_A, SCH_A_P1, by_ack, index)
    assert [(r["broker"], r["benefit"], r["broker_type"], r["crd"]) for r in rows] == [
        ("SEUBERT & ASSOCIATES", "welfare", "insurance agent or broker", ""),     # insurance agents aren't matched
        ("ACME WEALTH ADVISORS LLC", "pension", "investment adviser", "777"),
        ("TYPO AGENCY", "welfare", "insurance agent or broker", "")]
    a = rows[0]
    assert a["year"] == 2016 and a["sponsor_ein"] == "251255405" and a["sponsor_name"] == "ACME HEALTH PLAN"
    assert a["carrier"] == "BLUE CROSS AND BLUE SHIELD OF NORTH CAROLINA" and a["covered"] == 873
    assert a["commissions"] == 22267.0 and a["fees"] is None and a["broker_state"] == "PA"
    assert rows[2]["commissions"] is None
    assert f5.broker_comp_by_ack(rows) == {"a1": 23517.0}
