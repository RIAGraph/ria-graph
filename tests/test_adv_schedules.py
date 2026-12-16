import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import adv_schedules as ad

# Layout copied from real `pdftotext -layout` output of IAPD Form ADV PDFs (2026-12-10).
TEXT = """SECTION 1.F. Other Offices
 Complete the following information for each office, other than your principal office and place of business.
 Number and Street 1:                                                           Number and Street 2:
 1166 AVENUE OF THE AMERICAS
 City:                                                 State:                   Country:                           ZIP+4/Postal Code:
 NEW YORK                                              New York                 United States                      10036
 How many employees perform investment advisory functions from this office location?
 10
SECTION 1.I. Website Addresses
SECTION 5.I.(2) Wrap Fee Programs
 If you are a portfolio manager for one or more wrap fee programs, list the name of each program and its sponsor.
 Name of Wrap Fee Program
 LOREM SECURITIES INC
 Name of Sponsor
 LOREM SECURITIES, INC.
 Sponsor's SEC File Number (if any) (e.g., 801-, 8-, 866-, 802-):
 801 - 110085
 Sponsor's CRD Number (if any):
 10091
SECTION 5.K.(1) Separately Managed Accounts
SECTION 5.K.(3) Custodians for Separately Managed Accounts
 (a)          Legal name of custodian:
              NATIONAL FINANCIAL SERVICES LLC
 (b)          Primary business name of custodian:
              NATIONAL FINANCIAL SERVICES LLC
 (e)          If the custodian is a broker-dealer, provide its SEC registration number (if any)
              8 - 26740
 (g)          What amount of your regulatory assets under management attributable to separately managed accounts is held at the custodian?
              $ 51,519,620,266
SECTION 7.A. Financial Industry Affiliations
SECTION 7.B.(1) Private Fund Reporting
  1.   (a) Name of the private fund:
           WILLIAM BLAIR MB INVESTMENTS, L.P. - ITYC 2022 SERIES
       (b) Private fund identification number:
           (include the "805-" prefix also)
           805-1234567890
11. Current gross asset value of the private fund:
     $ 2,501,000
            (b) Name of the auditing firm:
                  PRICEWATERHOUES COOPERS LLP
            (b) Name of administrator:
                  STANDISH MANAGEMENT LLC
           (b) Legal name of custodian:
               STATE STREET BANK AND TRUST COMPANY
           (c) Name of the marketer:
               J.P. MORGAN INSTITUTIONAL INVESTMENTS INC.
  1.   (a) Name of the private fund:
           SECOND FUND LP
       (b) Private fund identification number:
           (include the "805-" prefix also)
           805-1111111111
11. Current gross asset value of the private fund:
     $ 10,000
SECTION 7.B.(2) Private Fund Reporting
Schedule A
Direct Owners and Executive Officers
3. Do you have any indirect owners to be reported on Schedule B?           Yes      No
FULL LEGAL NAME (Individuals: Last       DE/FE/I Title or Status           Date Title or Status Ownership Control PR CRD No. If None: S.S. No. and Date
Name, First Name, Middle Name)                                             Acquired MM/YYYY Code          Person     of Birth, IRS Tax No. or Employer ID
                                                                                                                     No.
WBC HOLDINGS, L.P.                       DE        HOLDING COMPANY         11/2008                E           Y        N
BRIGHTON INVESTMENTS HOLDING             DE        MEMBER ORCHARD          01/2021                E           Y        N
CO., LLC                                           PARTNERS
HOLLOWAY, GRANT WILKES                   I         PRESIDENT, CEO          03/2009                NA          Y        N   1000001
BRADSHAWLEY, WILLIAM B                   I         CHIEF COMPLIANCE        12/2019                NA          Y        N   1000002
                                                   OFFICER
ROSENTHAL, MARK ALAN                      I        PRESIDENT/CHIEF        01/2011                 B           Y        N   1000003
MCPHERSON, JAMES CARLTON I                CHIEF OPERATIONS OFFICER                               11/2021           NA          Y       N   1000004
PRATT, MARCIA GRACE                     I         MANAGING DIRECTOR;         04/2000                NA          N        N   xxx-xx-xxxx
Schedule B
Indirect Owners
FULL LEGAL NAME (Individuals: Last DE/FE/I Entity in Which                 Status           Date Status    Ownership Control PR CRD No. If None: S.S. No.
Name, First Name, Middle Name)             Interest is Owned                                Acquired       Code      Person     and Date of Birth, IRS Tax
SMITH, JOHN                        I       WBC HOLDINGS, L.P.              PARTNER          01/2010        C         Y        N   1234567
WALKER, DEAN                       I       BRIGHTON                        MEMBER           04/2019        E         Y        N   1000005
                                           INVESTMENTS CO., LLC
Schedule D - Miscellaneous
"""


def test_parse_owners_a_and_b_with_wrapped_titles():
    rows = ad.parse_owners(TEXT)
    assert [(r["schedule"], r["name"], r["code"]) for r in rows] == [
        ("A", "WBC HOLDINGS, L.P.", "E"), ("A", "BRIGHTON INVESTMENTS HOLDING CO., LLC", "E"), ("A", "HOLLOWAY, GRANT WILKES", "NA"),
        ("A", "BRADSHAWLEY, WILLIAM B", "NA"), ("A", "ROSENTHAL, MARK ALAN", "B"),
        ("A", "MCPHERSON, JAMES CARLTON", "NA"), ("A", "PRATT, MARCIA GRACE", "NA"), ("B", "SMITH, JOHN", "C"),
        ("B", "WALKER, DEAN", "E")]
    rows = [r for r in rows if r["name"] != "BRIGHTON INVESTMENTS HOLDING CO., LLC"] + [
        r for r in rows if r["name"] == "BRIGHTON INVESTMENTS HOLDING CO., LLC"]
    assert rows[-1]["title"] == "MEMBER ORCHARD PARTNERS"
    assert rows[-2]["entity"] == "BRIGHTON INVESTMENTS CO., LLC" and rows[-2]["title"] == "MEMBER"
    assert rows[0]["kind"] == "DE" and rows[0]["owner_crd"] == ""
    assert rows[2]["title"] == "CHIEF COMPLIANCE OFFICER" and rows[2]["owner_crd"] == "1000002"
    assert rows[4]["owner_crd"] == "1000004" and rows[5]["owner_crd"] == ""
    assert rows[6]["entity"] == "WBC HOLDINGS, L.P." and rows[6]["title"] == "PARTNER"
    assert rows[1]["entity"] == "" and rows[1]["title"] == "PRESIDENT, CEO"


def test_parse_custodians_wrap_offices():
    assert ad.parse_custodians(TEXT) == [{"custodian": "NATIONAL FINANCIAL SERVICES LLC", "sec_number": "8-26740",
                                          "amount": 51519620266.0}]
    assert ad.parse_wrap(TEXT) == [{"program": "LOREM SECURITIES INC", "sponsor": "LOREM SECURITIES, INC.",
                                    "sponsor_crd": "10091"}]
    assert ad.parse_offices(TEXT) == [{"city": "NEW YORK", "state": "New York", "country": "United States",
                                       "zip": "10036", "employees": 10}]


def test_parse_funds_with_providers():
    f = ad.parse_funds(TEXT)
    assert len(f) == 2
    assert f[0]["fund"] == "WILLIAM BLAIR MB INVESTMENTS, L.P. - ITYC 2022 SERIES"
    assert f[0]["fund_id"] == "805-1234567890" and f[0]["gav"] == 2501000.0
    assert f[0]["auditors"] == ["PRICEWATERHOUES COOPERS LLP"]
    assert f[0]["administrators"] == ["STANDISH MANAGEMENT LLC"]
    assert f[0]["custodians"] == ["STATE STREET BANK AND TRUST COMPANY"]
    assert f[0]["marketers"] == ["J.P. MORGAN INSTITUTIONAL INVESTMENTS INC."]
    assert f[1]["fund_id"] == "805-1111111111" and f[1]["auditors"] == []


def test_latest_filing_per_firm_year():
    base = [{"FilingID": "1", "1E1": "100", "DateSubmitted": "03/01/2023 10:00:00 AM"},
            {"FilingID": "2", "1E1": "100", "DateSubmitted": "09/01/2023 10:00:00 AM"},
            {"FilingID": "3", "1E1": "100", "DateSubmitted": "03/01/2024 10:00:00 AM"},
            {"FilingID": "4", "1E1": "", "DateSubmitted": "03/01/2024 10:00:00 AM"}]
    assert ad.latest_filings(base) == {"2": ("100", "2023", "2023-09-01"), "3": ("100", "2024", "2024-03-01")}


def test_owner_changes_by_crd_or_name():
    def o(year, name, code, crd="", kind="I"):
        return {"crd": "100", "year": year, "name": name, "code": code, "owner_crd": crd, "kind": kind}
    rows = [o("2023", "DOE, JANE", "E", "1"), o("2023", "WBC HOLDINGS LP", "C", "999", "DE"),
            o("2024", "DOE, JANE", "C", "1"), o("2024", "WBC HOLDINGS, LP", "C", "", "DE"),
            o("current", "DOE, JANE", "C", "1"), o("current", "PE BUYER LLC", "D", "", "DE"),
            o("current", "CCO PERSON", "NA", "2")]
    ch = sorted((c["year"], c["change"], c["name"]) for c in ad.owner_changes(rows))
    assert ch == [("current", "added", "PE BUYER LLC"), ("current", "removed", "WBC HOLDINGS, LP")]


def test_roles():
    people = {"1": {"name": "JANE DOE", "cur": {"100": ["2010-01-01", "ACME"]}},
              "2": {"name": "CCO GUY", "cur": {"100": ["2010-01-01", "ACME"]}},
              "3": {"name": "NEW HIRE", "cur": {"100": ["2026-01-01", "ACME"]}},
              "4": {"name": "VET", "cur": {"100": ["2015-01-01", "ACME"], "200": ["2015-01-01", "FUND"]}}}
    firms = {"100": {"name": "ACME WEALTH", "kind": "sec"}, "200": {"name": "FUND", "kind": "era"}}
    owners = [{"crd": "100", "owner_crd": "1", "kind": "I", "code": "E", "title": "CEO"},
              {"crd": "100", "owner_crd": "2", "kind": "I", "code": "NA", "title": "CHIEF COMPLIANCE OFFICER"}]
    r = {x["crd"]: x for x in ad.roles(people, firms, owners, today="2026-12-10")}
    assert (r["1"]["role"], r["1"]["book_owner"], r["1"]["ownership"]) == ("owner", 1, "75%+")
    assert (r["2"]["role"], r["2"]["book_owner"]) == ("officer", 0)
    assert (r["3"]["role"], r["3"]["book_owner"]) == ("advisor", 0)
    assert (r["4"]["role"], r["4"]["book_owner"], r["4"]["firm_crd"]) == ("advisor", 1, "100")  # ERA firm skipped
    assert len(r) == 4 and sum(1 for x in ad.roles(people, firms, owners, today="2026-12-10")) == 4


# --- Items 5/6/7 (firm tags) --------------------------------------------------------------------------------------

BULK_BASE = {"FilingID": "7", "5G1": "Y", "5G2": "Y", "5G3": "N", "5G6": "Y", "5G12": "Y",
             "5G12-Other": "401K PLAN REVIEW", "5E1": "Y", "5E2": "N", "5E4": "Y", "5E6": "Y",
             "5D1a": "992", "5D3a": "1228073786", "5D1b": "", "5D2b": "Y", "5D1g": "0", "5D2g": "N", "5D3g": "0",
             "6A1": "N", "6A2": "N", "6A6": "Y", "7A1": "Y", "7A12": "N", "7A16": "Y", "5I1": "Y"}
BULK_5K1 = {"FilingID": "7", "5K(1)(b)(i)": "60", "5K(1)(b)(vi)": "15", "5K(1)(b)(ix)": "20",
            "5K(1)(b)(xi)": "5"}
MONTHLY = {"Organization CRD#": "147662", "Latest ADV Filing Date": "03/18/2026", "5G(1)": "Y", "5G(2)": "Y",
           "5G(3)": "N", "5G(6)": "Y", "5G(12)": "Y", "5G(12)-Other": "401K PLAN REVIEW", "5E(1)": "Y",
           "5E(2)": "N", "5E(4)": "Y", "5E(6)": "Y", "5D(a)(1)": "992", "5D(a)(3)": "  1,228,073,786.00",
           "5D(b)(2)": "Fewer than 5 clients", "5D(g)(1)": "0", "6A(1)": "N", "6A(6)": "Y", "7A(1)": "Y",
           "7A(16)": "Y", "5I(1)": "Y", "5.K.(1)(b)(i) end year percentage": "60",
           "5.K.(1)(b)(vi) end year percentage": "15", "5.K.(1)(b)(ix) end year percentage": "20",
           "5.K.(1)(b)(xi) end year percentage": "5"}
EXPECT = {"services": "financial planning; portfolio management (individuals); pension consulting; other",
          "services_other": "401K PLAN REVIEW",
          "client_types": "individuals; high net worth individuals",
          "compensation": "percent of AUM; fixed fees; performance fees",
          "other_business": "insurance broker or agent",
          "affiliations": "broker-dealer; sponsor of pooled investment vehicles",
          "broker_dealer": 0, "bd_affiliate": 1, "bd_reps": None, "insurance": 1, "wrap": 1,
          "sma_equity_pct": 60.0, "sma_fixed_income_pct": 15.0, "sma_funds_pct": 20.0, "sma_cash_pct": 5.0,
          "sma_private_funds_pct": None, "sma_derivatives_pct": None, "sma_other_pct": None}


def test_items_from_bulk_row():
    r = ad.items_row(ad.bulk_getter(BULK_BASE, BULK_5K1))
    assert {k: r[k] for k in EXPECT} == EXPECT
    tags = r["tags"].split("; ")
    for t in ("financial planning", "portfolio management", "pension consulting", "aum fee", "flat fee",
              "performance fee", "high net worth", "affiliated broker-dealer", "insurance", "private funds", "wrap programs",
              "equities", "fixed income", "mutual funds/etfs"):
        assert t in tags, t
    assert "cash" not in tags  # under 10%
    assert "hybrid" not in tags  # an affiliated broker-dealer (7A1) alone is not hybrid


def test_hybrid_means_the_firm_or_its_employees_sell_as_bd_reps():
    for base in ({**BULK_BASE, "5B2": "3"}, {**BULK_BASE, "6A1": "Y"}, {**BULK_BASE, "6A2": "Y"}):
        assert "hybrid" in ad.items_row(ad.bulk_getter(base, None))["tags"].split("; "), base
    assert ad.items_row(ad.bulk_getter({**BULK_BASE, "5B2": "3"}, None))["bd_reps"] == 3
    assert "hybrid" not in ad.items_row(ad.bulk_getter({**BULK_BASE, "5B2": "0"}, None))["tags"]
    # BD reps at a firm that advises no individuals are fund wholesalers, not hybrid advisors
    fund = {**BULK_BASE, "5B2": "30", "5G1": "N", "5G2": "N"}
    assert "hybrid" not in ad.items_row(ad.bulk_getter(fund, None))["tags"]
    assert "hybrid" in ad.items_row(ad.bulk_getter({**fund, "6A1": "Y"}, None))["tags"]  # the firm is a BD
    m = ad.items_row(ad.monthly_getter({**MONTHLY, "5B(2)": "12"}))
    assert m["bd_reps"] == 12 and "hybrid" in m["tags"] and "affiliated broker-dealer" in m["tags"]


def test_items_from_monthly_row_match_bulk():
    r = ad.items_row(ad.monthly_getter(MONTHLY))
    assert {k: r[k] for k in EXPECT} == EXPECT


def test_items_empty_row_has_no_tags():
    r = ad.items_row(ad.bulk_getter({"FilingID": "1"}, None))
    assert r["tags"] == "" and r["services"] == "" and r["broker_dealer"] == 0 and r["sma_equity_pct"] is None


def test_bulk_items_use_picked_filings():
    picks = {"7": ("100", "2024", "2024-03-01")}
    rows = ad.bulk_items([BULK_BASE, {**BULK_BASE, "FilingID": "8"}], [BULK_5K1], picks)
    assert [(r["crd"], r["year"], r["filed"]) for r in rows] == [("100", "2024", "2024-03-01")]
    assert rows[0]["sma_equity_pct"] == 60.0


def test_monthly_items_from_zip(tmp_path):
    import csv as _csv
    import io as _io
    import zipfile as _zf
    head = list(MONTHLY) + ["Primary Business Name"]
    buf = _io.StringIO()
    w = _csv.DictWriter(buf, head)
    w.writeheader()
    w.writerow({**MONTHLY, "Primary Business Name": "CAFÉ CAPITAL"})
    w.writerow({"Organization CRD#": "", "Primary Business Name": "NO CRD"})
    d = tmp_path / "sec_ria_history"
    d.mkdir()
    for name in ("ia070126.zip", "ia100226.zip", "ia100226-exempt.zip"):
        with _zf.ZipFile(d / name, "w") as z:
            z.writestr(name.replace(".zip", ".csv"), buf.getvalue().encode("latin-1"))
    assert ad.latest_monthly(d).name == "ia100226.zip"
    rows = ad.monthly_items(d / "ia100226.zip")
    assert len(rows) == 1
    assert (rows[0]["crd"], rows[0]["year"], rows[0]["filed"]) == ("147662", "current", "2026-03-18")
    assert rows[0]["services"] == EXPECT["services"]
