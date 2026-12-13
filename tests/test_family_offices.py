import csv
import gzip
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import family_offices as fo


def test_family_name():
    for n in ["WELLSPRING FAMILY OFFICE", "BT FAMILY OFFICE, LLC", "QTR FAMILY WEALTH, LLC",
              "GRIFFIN FAMILY PARTNERS, LLC", "ACME MULTI-FAMILY OFFICE", "SMITH FAMILY CAPITAL",
              "RPG FAMILY WEALTH ADVISORY, LLC", "Jones Family Holdings LLC"]:
        assert fo.family_name(n), n
    for n in ["FAMILY FIRST WEALTH MANAGEMENT", "FAMILY TREE WEALTH ADVISORS, LLC", "VANGUARD GROUP INC",
              "FAMILY DOLLAR STORES"]:
        assert not fo.family_name(n), n


def test_person_name():
    for n in ["BASS SID R", "Moreno Evelyn V", "GATES WILLIAM H III", "Smith John"]:
        assert fo.person_name(n), n
    for n in ["SIG North Trading, ULC", "AIP, LLC", "ALLSTATE CORP", "Ebor Charitable Trust", "Gilfoyle & Co LLC",
              "Paragon Capital Management LLC", "SEI INVESTMENTS CO", "Unison Advisors", "Yorktown Energy Partners X",
              "Norwood Financial Corp", "Madrone Advisors", "Swedbank AB", "BARCLAYS PLC", "SIEMENS AG",
              "KLP KAPITALFORVALTNING AS", "Kentucky Retirement Systems", "Bpifrance SA", "Pensionfund PDN",
              "Brown University", "Hingham Institution for Savings", "Associated Banc-Corp", "BNP PARIBAS",
              "State of Wyoming", "CHRISTINE MESSMER PC", "MASSACHUSETTS INSTITUTE OF TECHNOLOGY"]:
        assert not fo.person_name(n), n


def test_confidence_and_denylist():
    assert fo.confidence("adv_name", "BT FAMILY OFFICE, LLC") == "high"
    assert fo.confidence("adv_name", "ACME MULTI-FAMILY WEALTH") == "high"
    assert fo.confidence("adv_name", "QTR FAMILY WEALTH, LLC") == "medium"
    assert fo.confidence("13f_person", "BASS SID R") == "high"
    assert fo.confidence("adv_profile", "TALLWOODS PARTNERS") == "medium"
    assert not fo.family_name("American Family Investments, Inc.")
    assert not fo.family_name("FAMILY OFFICE VENTURE CAPITAL LLC")


def test_same_person():
    assert fo.person_key("Raymond J. Desrocher, Jr.") == fo.person_key("RAYMOND DESROCHER")
    assert fo.person_key("DOE, JOHN") == fo.person_key("John Doe")
    assert fo.person_key("Jane Doe") != fo.person_key("John Doe")


def test_mfo_profile():
    assert fo.mfo_profile({"hnw_client_share": "1.0", "clients": "9", "aum_m": "1350"})
    assert not fo.mfo_profile({"hnw_client_share": "0.5", "clients": "9", "aum_m": "1350"})   # not HNW
    assert not fo.mfo_profile({"hnw_client_share": "1.0", "clients": "400", "aum_m": "50000"})  # too many clients
    assert not fo.mfo_profile({"hnw_client_share": "1.0", "clients": "40", "aum_m": "200"})     # $5M per client
    assert not fo.mfo_profile({"hnw_client_share": "", "clients": "", "aum_m": ""})


def test_addr_key():
    a = fo.addr_key("2501 Twentieth Place South, Suite 275", "35223-1234")
    assert a == fo.addr_key("2501 TWENTIETH PL S STE 275", "35223")
    assert a != fo.addr_key("2501 Twentieth Place South", "35224")
    assert fo.addr_key("", "35223") == ""
    assert fo.addr_key("PO Box 1", "") == ""


# --- end to end on a fixture tree --------------------------------------------------------------------------------

COV = ["ACCESSION_NUMBER", "REPORTCALENDARORQUARTER", "FILINGMANAGER_NAME", "FILINGMANAGER_STREET1",
       "FILINGMANAGER_STREET2", "FILINGMANAGER_CITY", "FILINGMANAGER_STATEORCOUNTRY", "FILINGMANAGER_ZIPCODE",
       "REPORTTYPE", "CRDNUMBER", "SECFILENUMBER"]
SUB = ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK", "PERIODOFREPORT"]
SIG = ["ACCESSION_NUMBER", "NAME", "TITLE", "PHONE", "SIGNATURE", "CITY", "STATEORCOUNTRY", "SIGNATUREDATE"]
SUM = ["ACCESSION_NUMBER", "OTHERINCLUDEDMANAGERSCOUNT", "TABLEENTRYTOTAL", "TABLEVALUETOTAL", "ISCONFIDENTIALOMITTED"]


def tsv(cols, rows):
    return "\t".join(cols) + "\n" + "".join("\t".join(r.get(c, "") for c in cols) + "\n" for r in rows)


def write_csv(path, rows, gz=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    op = gzip.open if gz else open
    with op(path, "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def make_tree(root):
    raw = root / "raw" / "13f"
    raw.mkdir(parents=True)
    filings = [  # (acc, cik, name, street, zip, period, filed, value)
        ("a1", "100", "BASS SID R", "201 Main St Suite 2300", "76102", "30-SEP-2026", "10-NOV-2026", "900000000"),
        ("a2", "200", "Paragon Capital Management LLC", "1 Elm St", "66210", "30-SEP-2026", "10-NOV-2026", "5"),
        ("a3", "300", "Jones Family Holdings LLC", "9 Oak Ave", "10001", "30-SEP-2026", "10-NOV-2026", "300000000"),
        ("a4", "400", "WELLSPRING FAMILY OFFICE", "5 Pine Rd", "60601", "30-SEP-2026", "10-NOV-2026", "700000000"),
        ("a5", "500", "OLD SMITH ANNA", "7 Gone St", "02108", "31-MAR-2022", "10-MAY-2022", "100000000"),
        ("a7", "600", "Swedbank AB", "1 Bank St", "10001", "30-SEP-2026", "10-NOV-2026", "9"),
        ("a8", "700", "GENDELL JEFFREY L", "9 Rd", "06830", "30-SEP-2026", "10-NOV-2026", "9"),
        ("a6", "300", "Jones Family Holdings LLC", "9 Oak Ave", "10001", "30-JUN-2026", "10-AUG-2026", "1"),
    ]
    with zipfile.ZipFile(raw / "2026q4_form13f.zip", "w") as z:
        z.writestr("COVERPAGE.tsv", tsv(COV, [
            {"ACCESSION_NUMBER": a, "REPORTCALENDARORQUARTER": p, "FILINGMANAGER_NAME": n, "FILINGMANAGER_STREET1": s,
             "FILINGMANAGER_CITY": "TOWN",
             "FILINGMANAGER_STATEORCOUNTRY": "V7" if c == "600" else "TX", "FILINGMANAGER_ZIPCODE": zp,
             "REPORTTYPE": "13F HOLDINGS REPORT"} for a, c, n, s, zp, p, f, v in filings]))
        z.writestr("SUBMISSION.tsv", tsv(SUB, [
            {"ACCESSION_NUMBER": a, "FILING_DATE": f, "SUBMISSIONTYPE": "13F-HR", "CIK": c.zfill(10),
             "PERIODOFREPORT": p} for a, c, n, s, zp, p, f, v in filings]))
        z.writestr("SIGNATURE.tsv", tsv(SIG, [
            {"ACCESSION_NUMBER": "a1", "NAME": "Jane Roe", "TITLE": "CFO", "PHONE": "817-555-0100"},
            {"ACCESSION_NUMBER": "a3", "NAME": "Tom Jones", "TITLE": "Managing Member", "PHONE": "212-555-0100"}]))
        z.writestr("SUMMARYPAGE.tsv", tsv(SUM, [{"ACCESSION_NUMBER": a, "TABLEVALUETOTAL": v}
                                                for a, c, n, s, zp, p, f, v in filings]))
    snap = root / "events" / "snapshot"
    snap.mkdir(parents=True)
    firms = {"400": {"name": "WELLSPRING FAMILY OFFICE", "kind": "sec", "city": "CHICAGO", "state": "IL"},
             "401": {"name": "FIFTH AVENUE PARTNERS", "kind": "sec", "city": "NEW YORK", "state": "NY"},
             "402": {"name": "FAMILY FIRST WEALTH MANAGEMENT", "kind": "state", "city": "AUSTIN", "state": "TX"},
             "403": {"name": "LMB FAMILY OFFICE, LLC", "kind": "era", "city": "MIAMI", "state": "FL"},
             "404": {"name": "BIG RETAIL ADVISORS", "kind": "sec", "city": "BOSTON", "state": "MA"},
             "405": {"name": "WERKLUND FAMILY OFFICE INC.", "kind": "era", "city": "CALGARY", "state": "",
                     "country": "Canada"}}
    with gzip.open(snap / "firms.json.gz", "wt") as fh:
        json.dump(firms, fh)
    write_csv(root / "aum" / "2026-12-10" / "ratios.csv", [
        {"crd": "400", "name": "WELLSPRING FAMILY OFFICE", "aum_m": "5055", "clients": "120",
         "hnw_client_share": "0.8"},
        {"crd": "401", "name": "FIFTH AVENUE PARTNERS", "aum_m": "1350", "clients": "9", "hnw_client_share": "1.0"},
        {"crd": "404", "name": "BIG RETAIL ADVISORS", "aum_m": "900", "clients": "3000", "hnw_client_share": "0.3"}])
    write_csv(root / "13f" / "2026-12-10" / "filers.csv",
              [{"cik": "400", "crd": "400", "how": "adv_cik", "name": "WELLSPRING FAMILY OFFICE"}])
    write_csv(root / "adv" / "2026-12-10" / "owners.csv.gz", [
        {"crd": "401", "year": "current", "schedule": "A", "name": "DOE, JOHN", "kind": "I",
         "title": "MANAGING MEMBER", "code": "E"},
        {"crd": "401", "year": "current", "schedule": "A", "name": "FAP HOLDINGS LLC", "kind": "E",
         "title": "OWNER", "code": "C"},
        {"crd": "401", "year": "2019", "schedule": "A", "name": "OLD, OWNER", "kind": "I", "title": "CEO",
         "code": "E"}], gz=True)
    write_csv(root / "formd" / "2026-12-10" / "offerings.csv.gz", [
        {"offering_id": "o1", "cik": "900", "issuer": "BASS CO-INVEST I LP", "street": "201 MAIN STREET STE 2300",
         "city": "FORT WORTH", "state": "TX", "zip": "76102"},
        {"offering_id": "o2", "cik": "901", "issuer": "UNRELATED FUND LP", "street": "1 Other St",
         "city": "X", "state": "TX", "zip": "76102"}], gz=True)
    write_csv(root / "formd" / "2026-12-10" / "people.csv.gz", [
        {"cik": "900", "name": "Sid R Bass", "is_entity": "0", "roles": "Executive Officer", "city": "Fort Worth",
         "state": "TX"},
        {"cik": "900", "name": "SID BASS", "is_entity": "0", "roles": "Director", "city": "Fort Worth",
         "state": "TX"},
        {"cik": "900", "name": "Bass GP LLC", "is_entity": "1", "roles": "Promoter", "city": "Fort Worth",
         "state": "TX"},
        {"cik": "901", "name": "Someone Else", "is_entity": "0", "roles": "Director", "city": "X", "state": "TX"}],
              gz=True)


def read(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def test_build(tmp_path):
    make_tree(tmp_path / "data")
    out = tmp_path / "out"
    s = fo.build(tmp_path / "data", out, today="2026-12-13")
    offices = {r["fo_id"]: r for r in read(out / "family_offices.csv")}
    assert set(offices) == {"cik:100", "cik:300", "cik:700", "crd:400", "crd:401", "crd:403"}  # US only
    sid = offices["cik:100"]
    assert sid["kind"] == "sfo" and sid["evidence"] == "13f_person;formd_link" and sid["f13_value_m"] == "900.0"
    assert sid["confidence"] == "high" and offices["cik:300"]["confidence"] == "medium"
    assert sid["f13_period"] == "2026-09-30" and sid["formd_vehicles"] == "1" and sid["state"] == "TX"
    jones = offices["cik:300"]
    assert jones["evidence"] == "13f_name" and jones["f13_value_m"] == "300.0"  # newest quarter wins
    well = offices["crd:400"]
    assert well["kind"] == "mfo" and well["evidence"] == "adv_name" and well["cik"] == "400"
    assert well["aum_m"] == "5055" and well["f13_value_m"] == "700.0"
    assert offices["crd:401"]["evidence"] == "adv_profile"
    assert offices["crd:403"]["kind"] == "sfo"  # exempt reporting adviser named family office
    assert "cik:500" not in offices  # stopped filing 13F more than two years ago
    people = read(out / "family_office_people.csv")
    got = {(p["fo_id"], p["name"], p["source"]) for p in people}
    assert ("cik:100", "Jane Roe", "13f_signer") in got
    assert ("cik:100", "Sid R Bass", "formd") in got
    assert ("crd:401", "DOE, JOHN", "adv_owner") in got
    assert sum(p["fo_id"] == "cik:100" and p["source"] == "formd" for p in people) == 1  # SID BASS = Sid R Bass
    assert not any(p["name"] in ("Bass GP LLC", "Someone Else", "FAP HOLDINGS LLC", "OLD, OWNER") for p in people)
    assert s["offices"] == 6 and s["by_kind"] == {"sfo": 4, "mfo": 2}


def test_foundations_are_not_family_offices():
    # a foundation's 13F (Kaiser Family Foundation, Gates Foundation Trust) belongs in nonprofits, not here
    for name in ("George Kaiser Family Foundation", "GATES FOUNDATION TRUST", "Smith Family Charitable Trust"):
        assert not fo.family_name(name) and not fo.person_name(name)
