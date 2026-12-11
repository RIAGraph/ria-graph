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
