import csv
import gzip
import io
import json
import sys
import zipfile
from pathlib import Path

import inflate64

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import nonprofits as np_  # noqa: E402

NS = 'xmlns="http://www.irs.gov/efile" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'


def header(ein, name, rtype, period, city="DENVER", state="CO", phone="3035550100", line2=""):
    l2 = f"<BusinessNameLine2Txt>{line2}</BusinessNameLine2Txt>" if line2 else ""
    return (f"<ReturnHeader><TaxPeriodEndDt>{period}</TaxPeriodEndDt><ReturnTypeCd>{rtype}</ReturnTypeCd>"
            f"<Filer><EIN>{ein}</EIN><BusinessName><BusinessNameLine1Txt>{name}</BusinessNameLine1Txt>{l2}"
            f"</BusinessName><PhoneNum>{phone}</PhoneNum><USAddress><AddressLine1Txt>1 MAIN ST</AddressLine1Txt>"
            f"<CityNm>{city}</CityNm><StateAbbreviationCd>{state}</StateAbbreviationCd><ZIPCd>80202</ZIPCd>"
            f"</USAddress></Filer></ReturnHeader>")


# 990-PF, 2024 schema: corporate trustee (BusinessName), a person with a referenceDocumentId attribute,
# an investment-advice contractor named as a business
PF_2024 = f"""<?xml version="1.0" encoding="utf-8"?>
<Return {NS} returnVersion="2024v5.2">{header("123456789", "SMITH FAMILY FOUNDATION", "990PF", "2024-12-31")}
<ReturnData><IRS990PF><FMVAssetsEOYAmt>107806104</FMVAssetsEOYAmt>
<AnalysisOfRevenueAndExpenses><ContriPaidRevAndExpnssAmt>9024361</ContriPaidRevAndExpnssAmt>
</AnalysisOfRevenueAndExpenses>
<Form990PFBalanceSheetsGrp><CorporateStockEOYFMVAmt>63940396</CorporateStockEOYFMVAmt>
<CorporateBondsEOYFMVAmt>5375319</CorporateBondsEOYFMVAmt><USGovernmentObligationsEOYFMVAmt>1000000
</USGovernmentObligationsEOYFMVAmt><OtherInvestmentsEOYFMVAmt>37377819</OtherInvestmentsEOYFMVAmt>
<TotalAssetsEOYAmt>74528387</TotalAssetsEOYAmt><TotalAssetsEOYFMVAmt>107806104</TotalAssetsEOYFMVAmt>
</Form990PFBalanceSheetsGrp>
<StatementsRegardingActyGrp><WebsiteAddressTxt>N/A</WebsiteAddressTxt></StatementsRegardingActyGrp>
<OfficerDirTrstKeyEmplInfoGrp>
<OfficerDirTrstKeyEmplGrp><PersonNm referenceDocumentId="X">JANE  SMITH</PersonNm>
<USAddress><AddressLine1Txt>9 HOME LANE</AddressLine1Txt><CityNm>VAIL</CityNm></USAddress>
<TitleTxt>PRESIDENT</TitleTxt><AverageHrsPerWkDevotedToPosRt>10.00</AverageHrsPerWkDevotedToPosRt>
<CompensationAmt>40000</CompensationAmt><EmployeeBenefitProgramAmt>5000</EmployeeBenefitProgramAmt>
</OfficerDirTrstKeyEmplGrp>
<OfficerDirTrstKeyEmplGrp><BusinessName><BusinessNameLine1Txt>FIRST BANK NA</BusinessNameLine1Txt></BusinessName>
<TitleTxt>TRUSTEE</TitleTxt><AverageHrsPerWkDevotedToPosRt>1</AverageHrsPerWkDevotedToPosRt>
<CompensationAmt>250000</CompensationAmt></OfficerDirTrstKeyEmplGrp>
<CompensationOfHghstPdCntrctGrp><BusinessName><BusinessNameLine1Txt>ACME CAPITAL LLC</BusinessNameLine1Txt>
</BusinessName><USAddress><CityNm>Laguna Niguel</CityNm><StateAbbreviationCd>CA</StateAbbreviationCd></USAddress>
<ServiceTypeTxt>Investment Advice</ServiceTypeTxt><CompensationAmt>69666</CompensationAmt>
</CompensationOfHghstPdCntrctGrp>
</OfficerDirTrstKeyEmplInfoGrp></IRS990PF></ReturnData></Return>"""

# 990-PF, 2025 schema: no FMVAssetsEOYAmt (only the balance-sheet FMV), a person contractor, a real website
PF_2025 = f"""<?xml version="1.0" encoding="utf-8"?>
<Return {NS} returnVersion="2025v4.1">{header("987654321", "MOCA FOUNDATION", "990PF", "2025-06-30", "GILROY", "CA")}
<ReturnData><IRS990PF>
<Form990PFBalanceSheetsGrp><CorporateStockEOYFMVAmt>24000000</CorporateStockEOYFMVAmt>
<TotalAssetsEOYAmt>20000000</TotalAssetsEOYAmt><TotalAssetsEOYFMVAmt>26000000</TotalAssetsEOYFMVAmt>
</Form990PFBalanceSheetsGrp>
<StatementsRegardingActyGrp><WebsiteAddressTxt>www.moca.org</WebsiteAddressTxt></StatementsRegardingActyGrp>
<OfficerDirTrstKeyEmplInfoGrp>
<OfficerDirTrstKeyEmplGrp><PersonNm>Mary Bianco</PersonNm><TitleTxt>Trustee/Pres</TitleTxt>
<AverageHrsPerWkDevotedToPosRt>12.00</AverageHrsPerWkDevotedToPosRt><CompensationAmt>0</CompensationAmt>
</OfficerDirTrstKeyEmplGrp>
<CompensationOfHghstPdCntrctGrp><PersonNm>BOB JONES</PersonNm><USAddress><CityNm>Gilroy</CityNm>
<StateAbbreviationCd>CA</StateAbbreviationCd></USAddress><ServiceTypeTxt>Bookkeeping</ServiceTypeTxt>
<CompensationAmt>51000</CompensationAmt></CompensationOfHghstPdCntrctGrp>
</OfficerDirTrstKeyEmplInfoGrp></IRS990PF></ReturnData></Return>"""

# 990, 2024 schema: university with a Schedule D endowment, investment-management contractor, entity officer
C990_2024 = f"""<?xml version="1.0" encoding="utf-8"?>
<Return {NS} returnVersion="2024v5.5">{header("951643389", "UNIVERSITY OF REDLANDS", "990", "2025-06-30",
                                               "REDLANDS", "CA")}
<ReturnData><IRS990><PrincipalOfficerNm>KRISTA NEWKIRK</PrincipalOfficerNm>
<WebsiteAddressTxt>WWW.REDLANDS.EDU</WebsiteAddressTxt><FormationYr>1907</FormationYr>
<TotalAssetsEOYAmt>550197139</TotalAssetsEOYAmt>
<Form990PartVIISectionAGrp><PersonNm>JAMISON ASHBY</PersonNm><TitleTxt>CHAIR - TRUSTEE</TitleTxt>
<AverageHoursPerWeekRt>6.00</AverageHoursPerWeekRt><IndividualTrusteeOrDirectorInd>X</IndividualTrusteeOrDirectorInd>
<OfficerInd>X</OfficerInd><ReportableCompFromOrgAmt>0</ReportableCompFromOrgAmt>
<ReportableCompFromRltdOrgAmt>0</ReportableCompFromRltdOrgAmt><OtherCompensationAmt>0</OtherCompensationAmt>
</Form990PartVIISectionAGrp>
<Form990PartVIISectionAGrp><PersonNm>PAT CFO</PersonNm><TitleTxt>VP FINANCE AND CFO</TitleTxt>
<AverageHoursPerWeekRt>40.00</AverageHoursPerWeekRt><OfficerInd>X</OfficerInd>
<ReportableCompFromOrgAmt>300000</ReportableCompFromOrgAmt><ReportableCompFromRltdOrgAmt>10000
</ReportableCompFromRltdOrgAmt><OtherCompensationAmt>25000</OtherCompensationAmt></Form990PartVIISectionAGrp>
<Form990PartVIISectionAGrp><PersonNm>OLD PROVOST</PersonNm><TitleTxt>FORMER PROVOST</TitleTxt>
<FormerOfcrDirectorTrusteeInd>X</FormerOfcrDirectorTrusteeInd><ReportableCompFromOrgAmt>200000
</ReportableCompFromOrgAmt></Form990PartVIISectionAGrp>
<ContractorCompensationGrp><ContractorName><BusinessName><BusinessNameLine1Txt>HARVEST TABLE CULINARY GROUP
</BusinessNameLine1Txt></BusinessName></ContractorName><ContractorAddress><USAddress><CityNm>PHILADELPHIA</CityNm>
<StateAbbreviationCd>PA</StateAbbreviationCd></USAddress></ContractorAddress><ServicesDesc>FOOD SERVICES
</ServicesDesc><CompensationAmt>4000000</CompensationAmt></ContractorCompensationGrp>
<ContractorCompensationGrp><ContractorName><BusinessName><BusinessNameLine1Txt>Commonfund Asset Mgmt
</BusinessNameLine1Txt></BusinessName></ContractorName><ContractorAddress><USAddress><CityNm>WILTON</CityNm>
<StateAbbreviationCd>CT</StateAbbreviationCd></USAddress></ContractorAddress><ServicesDesc>INVEST. MANAGEMENT
</ServicesDesc><CompensationAmt>900000</CompensationAmt></ContractorCompensationGrp>
<InvestmentsPubTradedSecGrp><BOYAmt>114712693</BOYAmt><EOYAmt>101561343</EOYAmt></InvestmentsPubTradedSecGrp>
<InvestmentsOtherSecuritiesGrp><BOYAmt>1</BOYAmt><EOYAmt>199017552</EOYAmt></InvestmentsOtherSecuritiesGrp>
</IRS990>
<IRS990ScheduleD><CYEndwmtFundGrp><BeginningYearBalanceAmt>268780323</BeginningYearBalanceAmt>
<EndYearBalanceAmt>290163396</EndYearBalanceAmt></CYEndwmtFundGrp>
<CYMinus1YrEndwmtFundGrp><EndYearBalanceAmt>268780323</EndYearBalanceAmt></CYMinus1YrEndwmtFundGrp>
</IRS990ScheduleD></ReturnData></Return>"""

# 990, 2023 schema: no Schedule D endowment; Part X total assets only (no Part I summary figure); entity officer
C990_2023 = f"""<?xml version="1.0" encoding="utf-8"?>
<Return {NS} returnVersion="2023v4.0">{header("111111111", "CITY HOSPITAL", "990", "2023-12-31", line2="INC")}
<ReturnData><IRS990><WebsiteAddressTxt>N/A</WebsiteAddressTxt>
<TotalAssetsGrp><BOYAmt>1</BOYAmt><EOYAmt>90000000</EOYAmt></TotalAssetsGrp>
<Form990PartVIISectionAGrp><BusinessName><BusinessNameLine1Txt>HOSPITAL HOLDINGS INC</BusinessNameLine1Txt>
</BusinessName><TitleTxt>MEMBER</TitleTxt><AverageHoursPerWeekRt>1.00</AverageHoursPerWeekRt>
<IndividualTrusteeOrDirectorInd>X</IndividualTrusteeOrDirectorInd></Form990PartVIISectionAGrp>
<InvestmentsPubTradedSecGrp><EOYAmt>30000000</EOYAmt></InvestmentsPubTradedSecGrp>
</IRS990></ReturnData></Return>"""


def test_parse_pf_2024():
    r = np_.parse(PF_2024.encode())
    o = r["org"]
    assert o["ein"] == "123456789" and o["name"] == "SMITH FAMILY FOUNDATION" and o["return_type"] == "990PF"
    assert o["tax_period"] == "2024-12" and o["city"] == "DENVER" and o["state"] == "CO"
    assert o["phone"] == "3035550100" and o["website"] == ""          # N/A dropped
    assert o["total_assets"] == 107806104                            # FMV for foundations
    assert o["book_assets"] == 74528387
    assert o["investments_public"] == 63940396 + 5375319 + 1000000
    assert o["investments_other"] == 37377819
    assert o["grants_paid"] == 9024361 and o["endowment_eoy"] is None
    assert o["schema"] == "2024v5.2"
    jane, bank = r["officers"]
    assert jane == {"name": "JANE SMITH", "title": "PRESIDENT", "hours": 10.0, "compensation": 45000,
                    "is_trustee": "", "is_officer": "", "is_key_employee": "", "is_former": "", "is_entity": ""}
    assert bank["name"] == "FIRST BANK NA" and bank["is_entity"] == "1" and bank["compensation"] == 250000
    (c,) = r["contractors"]
    assert c == {"name": "ACME CAPITAL LLC", "services": "Investment Advice", "compensation": 69666,
                 "city": "LAGUNA NIGUEL", "state": "CA", "is_investment": "1"}


def test_parse_pf_2025_without_header_fmv():
    r = np_.parse(PF_2025.encode())
    o = r["org"]
    assert o["total_assets"] == 26000000 and o["website"] == "www.moca.org" and o["tax_period"] == "2025-06"
    assert o["investments_other"] is None and o["grants_paid"] is None
    assert r["officers"][0]["compensation"] == 0 and r["officers"][0]["hours"] == 12.0
    assert r["contractors"][0]["is_investment"] == "" and r["contractors"][0]["name"] == "BOB JONES"


def test_parse_990_2024_with_endowment():
    r = np_.parse(C990_2024.encode())
    o = r["org"]
    assert o["return_type"] == "990" and o["total_assets"] == 550197139 and o["book_assets"] == 550197139
    assert o["endowment_eoy"] == 290163396 and o["endowment_boy"] == 268780323
    assert o["investments_public"] == 101561343 and o["investments_other"] == 199017552
    assert o["website"] == "www.redlands.edu" and o["principal_officer"] == "KRISTA NEWKIRK"
    chair, cfo, former = r["officers"]
    assert chair["is_trustee"] == "1" and chair["is_officer"] == "1" and chair["compensation"] == 0
    assert cfo["compensation"] == 335000 and cfo["hours"] == 40.0
    assert former["is_former"] == "1" and former["hours"] is None
    food, cf = r["contractors"]
    assert food["is_investment"] == "" and food["name"] == "HARVEST TABLE CULINARY GROUP"
    assert cf == {"name": "Commonfund Asset Mgmt", "services": "INVEST. MANAGEMENT", "compensation": 900000,
                  "city": "WILTON", "state": "CT", "is_investment": "1"}


def test_parse_990_2023_no_endowment():
    r = np_.parse(C990_2023.encode())
    o = r["org"]
    assert o["name"] == "CITY HOSPITAL INC" and o["total_assets"] == 90000000 and o["endowment_eoy"] is None
    assert o["investments_public"] == 30000000 and o["investments_other"] is None and o["website"] == ""
    assert r["officers"][0]["is_entity"] == "1" and r["officers"][0]["name"] == "HOSPITAL HOLDINGS INC"
    assert r["contractors"] == []


def test_is_investment_service():
    for s in ["INVEST. MANAGEMENT", "Investment Advice", "ADMIN & INV MGMT SVC", "INVESTMENT ADVISORY",
              "ASSET MANAGEMENT", "PORTFOLIO MGMT", "OCIO SERVICES", "WEALTH MANAGEMENT", "Investment Counsel",
              "INVESTMENT CONSULTANT", "INV ADVISOR", "Trustee fees"]:
        assert np_.is_investment_service(s), s
    for s in ["CONSTRUCTION", "FOOD SERVICES", "LEGAL SERVICES", "MARKETING", "INVESTIGATIONS", "Bookkeeping",
              "PROPERTY MANAGEMENT", ""]:
        assert not np_.is_investment_service(s), s


def test_kind_and_floor():
    def org(**kw):
        base = {"return_type": "990", "total_assets": None, "endowment_eoy": None, "investments_public": None,
                "investments_other": None}
        return {**base, **kw}
    f = 25_000_000
    assert np_.kind(org(return_type="990PF", total_assets=26e6), f) == "private_foundation"
    assert np_.kind(org(return_type="990PF", total_assets=24e6), f) is None
    assert np_.kind(org(total_assets=30e6, endowment_eoy=1e6), f) == "endowment"
    assert np_.kind(org(total_assets=24e6, endowment_eoy=20e6), f) is None
    assert np_.kind(org(total_assets=90e6, investments_public=20e6, investments_other=6e6), f) == "other"
    assert np_.kind(org(total_assets=900e6, investments_public=1e6), f) is None   # assets are buildings
    assert np_.kind(org(total_assets=30e6, endowment_eoy=0), f) is None


def test_latest_filings():
    rows = [
        {"EIN": "1", "TAX_PERIOD": "202312", "RETURN_TYPE": "990", "OBJECT_ID": "202400000000000001"},
        {"EIN": "1", "TAX_PERIOD": "202412", "RETURN_TYPE": "990", "OBJECT_ID": "202500000000000001"},
        {"EIN": "1", "TAX_PERIOD": "202412", "RETURN_TYPE": "990", "OBJECT_ID": "202500000000000009"},  # amended
        {"EIN": "2", "TAX_PERIOD": "202412", "RETURN_TYPE": "990T", "OBJECT_ID": "202500000000000002"},
        {"EIN": "2", "TAX_PERIOD": "202306", "RETURN_TYPE": "990PF", "OBJECT_ID": "202300000000000002"},
        {"EIN": "3", "TAX_PERIOD": "202412", "RETURN_TYPE": "990EZ", "OBJECT_ID": "202500000000000003"},
        {"EIN": "4", "TAX_PERIOD": "202412", "RETURN_TYPE": "990", "OBJECT_ID": "202500000000000004"},
    ]
    assert np_.latest_filings(rows, {"1", "2", "3"}) == {"1": "202500000000000009", "2": "202300000000000002"}


def test_candidates_from_bmf():
    bmf = [
        {"EIN": "1", "SUBSECTION": "03", "ASSET_AMT": "21000000"},
        {"EIN": "2", "SUBSECTION": "03", "ASSET_AMT": "19000000"},
        {"EIN": "3", "SUBSECTION": "92", "ASSET_AMT": "500000000"},   # 4947(a)(1) trust, files 990-PF
        {"EIN": "4", "SUBSECTION": "09", "ASSET_AMT": "900000000"},   # VEBA, not a charity
        {"EIN": "5", "SUBSECTION": "03", "ASSET_AMT": ""},
    ]
    assert np_.candidates(bmf, 20_000_000) == {"1", "3"}


def test_bmf_complete():
    head = ",".join(np_.BMF_COLS)
    row = ",".join(["1"] + [""] * (len(np_.BMF_COLS) - 1))
    assert np_.bmf_complete(f"{head}\n{row}\n")
    assert not np_.bmf_complete(f"{head}\n{row}\n1,CUT OFF")        # truncated mid-row
    assert not np_.bmf_complete("<html>error</html>\n")


def test_extra_batches():
    seen = {"2025_TEOS_XML_05A", "2025_TEOS_XML_11A"}
    exists = {"2025_TEOS_XML_05B", "2025_TEOS_XML_11B", "2025_TEOS_XML_11C"}
    assert np_.all_batches(seen, lambda b: b in exists) == [
        "2025_TEOS_XML_05A", "2025_TEOS_XML_05B", "2025_TEOS_XML_11A", "2025_TEOS_XML_11B", "2025_TEOS_XML_11C"]


def _zip_bytes(members, method):
    """A zip with stored local headers; method 8 via zipfile, method 9 (Deflate64) patched in by hand."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    if method == 8:
        return buf.getvalue()
    # rebuild with Deflate64 payloads: write each member raw, then a central directory
    out, cd = io.BytesIO(), io.BytesIO()
    import struct
    import zlib
    for name, data in members.items():
        comp = _d64(data)
        off = out.tell()
        nb = name.encode()
        crc = zlib.crc32(data)
        out.write(struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 9, 0, 0, crc, len(comp), len(data), len(nb), 0)
                  + nb + comp)
        cd.write(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 9, 0, 0, crc, len(comp), len(data),
                             len(nb), 0, 0, 0, 0, 0, off) + nb)
    cdb = cd.getvalue()
    start = out.tell()
    out.write(cdb + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(members), len(members), len(cdb), start, 0))
    return out.getvalue()


def _d64(data):
    d = inflate64.Deflater()
    return d.deflate(data) + d.flush()


def test_remote_zip_members_deflate_and_deflate64():
    for method in (8, 9):
        blob = _zip_bytes({"202500000000000001_public.xml": b"<a>one</a>" * 50,
                           "202500000000000002_public.xml": b"<b>two</b>"}, method)
        calls = []

        def fetch(start, end, blob=blob, calls=calls):
            calls.append((start, end))
            return blob[start:end + 1]

        rz = np_.RemoteZip(fetch, len(blob))
        members = rz.members()
        assert set(members) == {"202500000000000001", "202500000000000002"}
        calls.clear()
        assert rz.read(members["202500000000000001"]) == b"<a>one</a>" * 50
        assert len(calls) == 1                            # one range request per filing
        assert rz.read(members["202500000000000002"]) == b"<b>two</b>"


def test_match_ria():
    firms = {"1": {"name": "Acme Capital Management, LLC", "city": "BOSTON", "state": "MA"},
             "2": {"name": "Summit Advisors Inc", "city": "DENVER", "state": "CO"},
             "3": {"name": "Summit Advisers LLC", "city": "AUSTIN", "state": "TX"},
             "4": {"name": "Unique Wealth Partners", "city": "MIAMI", "state": "FL"}}
    idx = np_.ria_index(firms)
    assert np_.match_ria(idx, "ACME CAPITAL MGMT", "BOSTON", "MA") == ("1", "name_state")
    assert np_.match_ria(idx, "SUMMIT ADVISORS", "DALLAS", "TX") == ("3", "name_state")
    assert np_.match_ria(idx, "SUMMIT ADVISORS", "RENO", "NV") == ("", "")      # two firms by that name
    assert np_.match_ria(idx, "UNIQUE WEALTH PARTNERS LLC", "NEW YORK", "NY") == ("4", "name")
    assert np_.match_ria(idx, "", "NEW YORK", "NY") == ("", "")


def _write_gz_csv(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def make_tree(tmp_path):
    data = tmp_path / "data"
    raw = data / "raw" / "nonprofits"
    bmf = [{"EIN": "123456789", "NTEE_CD": "T20", "FOUNDATION": "04", "SUBSECTION": "03", "ASSET_AMT": "1"},
           {"EIN": "987654321", "NTEE_CD": "T20", "FOUNDATION": "04", "SUBSECTION": "03", "ASSET_AMT": "1"},
           {"EIN": "951643389", "NTEE_CD": "B43", "FOUNDATION": "11", "SUBSECTION": "03", "ASSET_AMT": "1"},
           {"EIN": "111111111", "NTEE_CD": "E22", "FOUNDATION": "12", "SUBSECTION": "03", "ASSET_AMT": "1"}]
    _write_gz_csv(raw / "bmf" / "2026-12-13" / "bmf.csv.gz", np_.BMF_COLS,
                  [[b.get(c, "") for c in np_.BMF_COLS] for b in bmf])
    xml = raw / "xml"
    xml.mkdir(parents=True)
    for oid, text in [("202500000000000001", PF_2024), ("202500000000000002", PF_2025),
                      ("202500000000000003", C990_2024), ("202400000000000004", C990_2023)]:
        (xml / f"{oid}.xml.gz").write_bytes(gzip.compress(text.encode()))
    (raw / "selected.json").write_text(json.dumps({"123456789": "202500000000000001",
                                                   "987654321": "202500000000000002",
                                                   "951643389": "202500000000000003",
                                                   "111111111": "202400000000000004"}))
    snap = data / "events" / "snapshot"
    snap.mkdir(parents=True)
    with gzip.open(snap / "firms.json.gz", "wt") as fh:
        json.dump({"700": {"name": "ACME CAPITAL, LLC", "city": "LAGUNA NIGUEL", "state": "CA"},
                   "800": {"name": "COMMONFUND ASSET MANAGEMENT COMPANY, INC.", "city": "WILTON", "state": "CT"}}, fh)
    return data


def _rows(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def test_build(tmp_path):
    data = make_tree(tmp_path)
    out = tmp_path / "out"
    summary = np_.build(data, out, floor=25_000_000)
    orgs = {r["ein"]: r for r in _rows(out / "nonprofits.csv")}
    assert set(orgs) == {"123456789", "987654321", "951643389", "111111111"}
    pf, moca, uni, hosp = orgs["123456789"], orgs["987654321"], orgs["951643389"], orgs["111111111"]
    assert pf["kind"] == "private_foundation" and pf["total_assets_m"] == "107.81" and pf["ntee"] == "T20"
    assert pf["investment_managers"] == "ACME CAPITAL LLC" and pf["officers"] == "2"
    assert moca["kind"] == "private_foundation" and moca["total_assets_m"] == "26.0"
    assert uni["kind"] == "endowment" and uni["endowment_eoy_m"] == "290.16" and uni["foundation_code"] == "11"
    assert uni["investment_managers"] == "Commonfund Asset Mgmt" and uni["website"] == "www.redlands.edu"
    assert hosp["kind"] == "other" and hosp["tax_period"] == "2023-12" and hosp["endowment_eoy_m"] == ""
    officers = _rows(out / "nonprofit_officers.csv")
    assert {o["name"] for o in officers if o["ein"] == "951643389"} == {"JAMISON ASHBY", "PAT CFO", "OLD PROVOST"}
    assert "9 HOME LANE" not in (out / "nonprofit_officers.csv").read_text()   # no home addresses
    contractors = {(c["ein"], c["name"]): c for c in _rows(out / "nonprofit_contractors.csv")}
    assert contractors[("123456789", "ACME CAPITAL LLC")]["crd"] == "700"
    assert contractors[("951643389", "Commonfund Asset Mgmt")]["crd"] == "800"   # MGMT, COMPANY, INC
    assert contractors[("123456789", "ACME CAPITAL LLC")]["crd_match"] == "name_state"
    assert contractors[("951643389", "HARVEST TABLE CULINARY GROUP")]["is_investment"] == ""
    assert summary["nonprofits"] == 4 and summary["by_kind"]["private_foundation"] == 2
    assert summary["investment_contractors"] == 2 and summary["matched_ria"] == 2


def test_build_floor_drops_small(tmp_path):
    data = make_tree(tmp_path)
    out = tmp_path / "out"
    np_.build(data, out, floor=50_000_000)
    assert {r["ein"] for r in _rows(out / "nonprofits.csv")} == {"123456789", "951643389"}
    assert {r["ein"] for r in _rows(out / "nonprofit_officers.csv")} == {"123456789", "951643389"}


# ---------- links to 13F filers and Form D ----------

def _org(ein, name, state):
    return {"ein": ein, "name": name, "state": state}


def test_link_13f():
    f13 = {"10": {"name": "LILLY ENDOWMENT INC", "state": "IN", "period": "2026-06-30", "value_m": 108400.9},
           "11": {"name": "KELLOGG W K FOUNDATION TRUST", "state": "MI", "period": "2026-06-30", "value_m": 5.0},
           "12": {"name": "S&G Foundation", "state": "WY", "period": "2026-06-30", "value_m": 2145.2},
           "13": {"name": "Ford Foundation", "state": "NY", "period": "2022-09-30", "value_m": 0.0},
           "14": {"name": "FORD FOUNDATION", "state": "NY", "period": "2026-06-30", "value_m": 7.0},
           "15": {"name": "PATH", "state": "CA", "period": "2026-06-30", "value_m": 1.0},
           "16": {"name": "Roberts Foundation", "state": "TX", "period": "2026-06-30", "value_m": 1.0},
           "17": {"name": "Roberts Foundation", "state": "OH", "period": "2026-06-30", "value_m": 1.0}}
    orgs = [_org("1", "Lilly Endowment Inc.", "IN"),             # exact name, same state
            _org("2", "W K KELLOGG FOUNDATION TRUST", "MI"),     # same words, other order, same state
            _org("3", "S AND G FOUNDATION INC", "NY"),           # other state, but the only filer by that name
            _org("4", "THE FORD FOUNDATION", "NY"),              # two filers: newest period wins
            _org("5", "PATH", "WA"),                             # one-word name in another state: no
            _org("6", "The Roberts Foundation", "CA"),           # two filers elsewhere: ambiguous
            _org("7", "W K KELLOGG FOUNDATION TRUST", "OH")]     # reordered words need the same state
    links = np_.link_13f(orgs, f13)
    assert links["1"] == {"cik_13f": "10", "f13_match": "name_state", "f13_period": "2026-06-30",
                          "f13_value_m": 108400.9}
    assert links["2"]["cik_13f"] == "11" and links["2"]["f13_match"] == "words_state"
    assert links["3"]["cik_13f"] == "12" and links["3"]["f13_match"] == "name"
    assert links["4"]["cik_13f"] == "14"
    assert set(links) == {"1", "2", "3", "4"}


def test_link_formd():
    orgs = [_org("1", "President and Fellows of Harvard College", "MA"),
            _org("2", "CINNAIRE CORPORATION", "MI"),
            _org("3", "SERVICE MANAGEMENT GROUP INC", "MN"),
            _org("4", "UCAN", "CT")]
    offerings = [
        {"cik": "900", "issuer": "PRESIDENT & FELLOWS OF HARVARD COLLEGE", "state": "MA", "first_filed": "2020-01-02",
         "last_filed": "2021-03-04", "is_fund": "0", "fund_type": "", "amount_sold": "1000000.0"},
        {"cik": "900", "issuer": "PRESIDENT & FELLOWS OF HARVARD COLLEGE", "state": "MA", "first_filed": "2023-01-02",
         "last_filed": "2023-01-02", "is_fund": "0", "fund_type": "", "amount_sold": "500000.0"},
        {"cik": "901", "issuer": "Great Lakes Capital Fund 30", "state": "MI", "first_filed": "2024-05-01",
         "last_filed": "2025-05-01", "is_fund": "1", "fund_type": "Other Investment Fund", "amount_sold": ""},
        {"cik": "902", "issuer": "Service Management Group Inc", "state": "MS", "first_filed": "2019-01-01",
         "last_filed": "2019-01-01", "is_fund": "0", "fund_type": "", "amount_sold": "1"},
        {"cik": "903", "issuer": "UCAN Co", "state": "CT", "first_filed": "2019-01-01",
         "last_filed": "2019-01-01", "is_fund": "0", "fund_type": "", "amount_sold": "1"}]
    people = [{"cik": "901", "name": "Cinnaire Corporation", "is_entity": "1", "roles": "Director;Executive Officer",
               "state": "MI"},
              {"cik": "901", "name": "Cinnaire Corporation", "is_entity": "0", "roles": "Promoter", "state": "MI"},
              {"cik": "902", "name": "Cinnaire Corporation", "is_entity": "1", "roles": "Promoter", "state": "OH"}]
    rows = sorted(np_.link_formd(orgs, offerings, people), key=lambda r: r["ein"])
    assert rows == [
        {"ein": "1", "cik": "900", "issuer": "PRESIDENT & FELLOWS OF HARVARD COLLEGE", "link": "issuer", "roles": "",
         "offerings": 2, "first_filed": "2020-01-02", "last_filed": "2023-01-02", "is_fund": "0", "fund_type": "",
         "amount_sold_m": 1.5},
        {"ein": "2", "cik": "901", "issuer": "Great Lakes Capital Fund 30", "link": "related_entity",
         "roles": "Director;Executive Officer", "offerings": 1, "first_filed": "2024-05-01",
         "last_filed": "2025-05-01", "is_fund": "1", "fund_type": "Other Investment Fund", "amount_sold_m": ""}]


def test_build_links(tmp_path, monkeypatch):
    data = make_tree(tmp_path)
    _write_gz_csv(data / "formd" / "2026-12-10" / "offerings.csv.gz",
                  ["cik", "issuer", "state", "first_filed", "last_filed", "is_fund", "fund_type", "amount_sold"],
                  [["901", "Smith Family Foundation Investors LP", "CO", "2024-01-01", "2024-01-01", "1",
                    "Private Equity Fund", "2000000"]])
    _write_gz_csv(data / "formd" / "2026-12-10" / "people.csv.gz", ["cik", "name", "is_entity", "roles", "state"],
                  [["901", "SMITH FAMILY FOUNDATION", "1", "Promoter", "CO"]])
    monkeypatch.setattr(np_, "load_13f", lambda d: {
        "55": {"name": "MOCA FOUNDATION", "state": "CA", "period": "2026-06-30", "value_m": 30.5}})
    out = tmp_path / "out"
    summary = np_.build(data, out, floor=25_000_000)
    orgs = {r["ein"]: r for r in _rows(out / "nonprofits.csv")}
    assert orgs["987654321"]["cik_13f"] == "55" and orgs["987654321"]["f13_value_m"] == "30.5"
    assert orgs["123456789"]["cik_13f"] == "" and orgs["123456789"]["formd_vehicles"] == "1"
    fd = _rows(out / "nonprofit_formd.csv")
    assert [(r["ein"], r["cik"], r["link"]) for r in fd] == [("123456789", "901", "related_entity")]
    assert summary["with_13f"] == 1 and summary["with_formd"] == 1 and summary["formd_links"] == 1


def test_build_without_13f_or_formd(tmp_path):
    data = make_tree(tmp_path)
    out = tmp_path / "out"
    summary = np_.build(data, out, floor=25_000_000)
    assert summary["with_13f"] == 0 and summary["formd_links"] == 0
    assert _rows(out / "nonprofit_formd.csv") == []
