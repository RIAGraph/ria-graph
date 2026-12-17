import csv
import gzip
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import firm_ids as fi

ADV = """                                                                           FORM ADV
Primary Business Name: ACME WEALTH                                                         CRD Number: 111
Item 1 Identifying Information

A.   Your full legal name (if you are a sole proprietor, your last, first, and middle names):
     ACME WEALTH, LLC


B.   (1) Name under which you primarily conduct your advisory business, if different from Item 1.A.
     ACME WEALTH

D.   (1) If you are registered with the SEC as an investment adviser, your SEC file number: 801-12345
     (2) If you report to the SEC as an exempt reporting adviser, your SEC file number:
     (3) If you have one or more Central Index Key numbers assigned by the SEC ("CIK Numbers"), all of your CIK numbers:
     CIK Number
     5550
     5551



E.   (1) If you have a number ("CRD Number") assigned by the FINRA's CRD system or by the IARD system, your CRD number: 111

P.   Provide your Legal Entity Identifier if you have one:
     5493002789CX3L0CJP65

     A legal entity identifier is a unique number that companies use to identify each other in the financial marketplace.

SECTION 7.A. Financial Industry Affiliations

Complete a separate Schedule D Section 7.A. for each related person listed in Item 7.A.


1.   Legal Name of Related Person:
     ACME SECURITIES, INC.


2.   Primary Business Name of Related Person:
     ACME SECURITIES


3.   Related Person's SEC File Number (if any) (e.g., 801-, 8-, 866-, 802-)
     8 - 70001
     or
     Other


4.   Related Person's
     (a)   CRD Number (if any):
           222
     (b)   CIK Number(s) (if any):
                                                                               No Information Filed



5.   Related Person is: (check all that apply)

1.   Legal Name of Related Person:
     ACME TRUST CO


3.   Related Person's SEC File Number (if any) (e.g., 801-, 8-, 866-, 802-)
     -
     or
     Other


4.   Related Person's
     (a)   CRD Number (if any):


     (b)   CIK Number(s) (if any):
                                                                               No Information Filed

Item 7 Private Fund Reporting
"""

ADV_NONE = """A.   Your full legal name (if you are a sole proprietor, your last, first, and middle names):
     SMALL SHOP LLC

D.   (1) If you are registered with the SEC as an investment adviser, your SEC file number:
     (2) If you report to the SEC as an exempt reporting adviser, your SEC file number:
     (3) If you have one or more Central Index Key numbers assigned by the SEC ("CIK Numbers"), all of your CIK numbers:
                                                                              No Information Filed

E.   (1) If you have a number ("CRD Number") assigned by the FINRA's CRD system or by the IARD system, your CRD number: 333

P.   Provide your Legal Entity Identifier if you have one:


     A legal entity identifier is a unique number
"""

# SEC monthly broker-dealer list: UTF-16 LE, tab separated, no header
BD_ROWS = [
    ["0000005550", "ACME WEALTH, LLC", "00870000", "1 MAIN ST", "", "DENVER", "CO", "80202"],  # cik -> ria 111
    ["0000009000", "ACME SECURITIES, INC.", "00870001", "1 MAIN ST", "", "DENVER", "CO", "80202"],  # 7.A -> 222
    ["0000009001", "BIG BROKER LLC", "00800759", "2 ELM", "STE 5", "ST. LOUIS", "MO", "63131"],  # name -> 444
    ["0000009002", "FORMD SELLER INC", "00812345", "3 OAK", "", "AUSTIN", "TX", "73301"],  # formd -> 555
    ["0000009003", "NOBODY LLC", "00899999", "4 PINE", "", "MIAMI", "FL", "33101"],
]


def _bd_file(tmp_path):
    p = tmp_path / "bd120126.txt"
    body = "\r\n".join("\t".join(r) + "\t" for r in BD_ROWS) + "\r\n"
    p.write_bytes(("\ufeff" + body).encode("utf-16-le"))
    return p


def _adv_dir(tmp_path):
    d = tmp_path / "adv_current" / "2026-12-10"
    d.mkdir(parents=True)
    for crd, text in (("111", ADV), ("333", ADV_NONE)):
        with gzip.open(d / f"{crd}.txt.gz", "wt") as fh:
            fh.write(text)
    return d


def _read(path):
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def test_parse_adv_ids():
    ids = fi.parse_adv_ids(ADV)
    assert ids == {"legal_name": "ACME WEALTH, LLC", "sec_number": "801-12345", "ciks": ["5550", "5551"],
                   "lei": "5493002789CX3L0CJP65"}
    assert fi.parse_adv_ids(ADV_NONE) == {"legal_name": "SMALL SHOP LLC", "sec_number": "", "ciks": [], "lei": ""}


def test_parse_related_keeps_broker_dealer_file_numbers_only():
    assert fi.parse_related(ADV) == [{"name": "ACME SECURITIES, INC.", "sec_number": "8-70001", "crd": "222"}]


def test_read_bd_list(tmp_path):
    rows = fi.read_bd_list(_bd_file(tmp_path))
    assert len(rows) == 5
    assert rows[2] == {"cik": "9001", "sec_number": "8-759", "name": "BIG BROKER LLC", "street": "2 ELM",
                       "street2": "STE 5", "city": "ST. LOUIS", "state": "MO", "zip": "63131"}


def test_norm_name():
    assert fi.norm_name("Acme Wealth, L.L.C.") == fi.norm_name("ACME WEALTH LLC") == "ACME WEALTH"
    assert fi.norm_name("The Smith Group, Inc.") == "SMITH GROUP"
    assert fi.norm_name("Edward D. Jones & Co., L.P.") == "EDWARD D JONES"


def test_match_broker_dealers(tmp_path):
    bds = fi.read_bd_list(_bd_file(tmp_path))
    adv = {"111": {**fi.parse_adv_ids(ADV), "related": fi.parse_related(ADV)},
           "333": {**fi.parse_adv_ids(ADV_NONE), "related": []}}
    firms = {"111": {"name": "ACME WEALTH", "state": "CO"}, "444": {"name": "BIG BROKER, L.L.C.", "state": "MO"},
             "445": {"name": "BIG BROKER LLC", "state": "NY"}, "333": {"name": "SMALL SHOP LLC", "state": "CO"}}
    formd = [{"bd_crd": "555", "bd_name": "Formd Seller, Inc."}, {"bd_crd": "556", "bd_name": "NOBODY"},
             {"bd_crd": "557", "bd_name": "NOBODY"}]
    out, aff = fi.match_broker_dealers(bds, adv, firms, formd)
    by = {r["sec_number"]: r for r in out}
    assert (by["8-70000"]["crd"], by["8-70000"]["crd_match"], by["8-70000"]["ria_crd"]) == ("111", "cik", "111")
    assert (by["8-70001"]["crd"], by["8-70001"]["crd_match"], by["8-70001"]["ria_crd"]) == ("222", "adv_related", "")
    assert by["8-70001"]["affiliated_rias"] == 1
    assert (by["8-759"]["crd"], by["8-759"]["crd_match"], by["8-759"]["ria_crd"]) == ("444", "name_state", "444")
    assert (by["8-12345"]["crd"], by["8-12345"]["crd_match"]) == ("555", "formd")
    assert (by["8-99999"]["crd"], by["8-99999"]["crd_match"]) == ("", "")  # NOBODY: two formd CRDs, ambiguous
    assert aff == [{"ria_crd": "111", "bd_sec_number": "8-70001", "bd_crd": "222", "bd_name": "ACME SECURITIES, INC.",
                    "bd_active": "true"}]


# --- LEI ----------------------------------------------------------------------------------------------------------

GLEIF_HEADER = ["LEI", "Entity.LegalName", "Entity.LegalAddress.City", "Entity.LegalAddress.Region",
                "Entity.LegalAddress.Country", "Entity.HeadquartersAddress.City", "Entity.HeadquartersAddress.Region",
                "Entity.HeadquartersAddress.Country", "Entity.EntityStatus", "Registration.RegistrationStatus"]
GLEIF_ROWS = [
    ["5493002789CX3L0CJP65", "ACME WEALTH, LLC", "WILMINGTON", "US-DE", "US", "DENVER", "US-CO", "US", "ACTIVE",
     "ISSUED"],
    ["LEI0000000000000SMAL", "Small Shop L.L.C.", "Boulder", "US-CO", "US", "Boulder", "US-CO", "US", "ACTIVE",
     "LAPSED"],
    ["LEI0000000000000TWIN", "TWIN LLC", "AUSTIN", "US-TX", "US", "AUSTIN", "US-TX", "US", "ACTIVE", "ISSUED"],
    ["LEI0000000000001TWIN", "TWIN, LLC", "AUSTIN", "US-TX", "US", "AUSTIN", "US-TX", "US", "ACTIVE", "ISSUED"],
    ["LEI0000000000000FRGN", "FAR AWAY GMBH", "BERLIN", "", "DE", "BERLIN", "", "DE", "ACTIVE", "ISSUED"],
]


def _gleif_zip(tmp_path):
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL)
    w.writerow(GLEIF_HEADER + ["Extra"])
    for r in GLEIF_ROWS:
        w.writerow(r + ["x"])
    z = tmp_path / "gleif.csv.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("gleif.csv", buf.getvalue())
    return z


def test_read_gleif_keeps_us_and_wanted(tmp_path):
    rows = fi.read_gleif(_gleif_zip(tmp_path), want={"LEI0000000000000FRGN"})
    assert {r["lei"] for r in rows} == {r[0] for r in GLEIF_ROWS}
    rows = fi.read_gleif(_gleif_zip(tmp_path), want=set())
    assert "LEI0000000000000FRGN" not in {r["lei"] for r in rows}
    small = next(r for r in rows if r["lei"] == "LEI0000000000000SMAL")
    assert small == {"lei": "LEI0000000000000SMAL", "name": "Small Shop L.L.C.", "city": "BOULDER", "state": "CO",
                     "hq_city": "BOULDER", "hq_state": "CO", "entity_status": "ACTIVE", "status": "LAPSED"}


def test_match_lei(tmp_path):
    gleif = fi.read_gleif(_gleif_zip(tmp_path), want=set())
    adv = {"111": fi.parse_adv_ids(ADV), "333": fi.parse_adv_ids(ADV_NONE),
           "777": {"legal_name": "TWIN LLC", "sec_number": "", "ciks": [], "lei": ""},
           "888": {"legal_name": "GHOST", "sec_number": "", "ciks": [], "lei": "NOTINGLEIF000000000X"}}
    firms = {"111": {"city": "DENVER", "state": "CO"}, "333": {"city": "BOULDER", "state": "CO"},
             "777": {"city": "AUSTIN", "state": "TX"}, "888": {"city": "X", "state": "CO"}}
    out = {r["crd"]: r for r in fi.match_lei(adv, firms, gleif)}
    assert out["111"]["lei"] == "5493002789CX3L0CJP65" and out["111"]["method"] == "adv_1p"
    assert out["111"]["gleif_status"] == "ISSUED"
    assert out["333"]["lei"] == "LEI0000000000000SMAL" and out["333"]["method"] == "name_city"
    assert "777" not in out  # two LEIs share the name and city: not safe
    assert "888" not in out  # self-reported but not a real LEI


def test_build(tmp_path):
    adv_dir = _adv_dir(tmp_path)
    snap = tmp_path / "firms.json.gz"
    with gzip.open(snap, "wt") as fh:
        json.dump({"111": {"name": "ACME WEALTH", "city": "DENVER", "state": "CO"},
                   "333": {"name": "SMALL SHOP LLC", "city": "BOULDER", "state": "CO"}}, fh)
    out = fi.build(adv_dir, _bd_file(tmp_path), _gleif_zip(tmp_path), snap, None, tmp_path / "firm_ids", "2026-12-17")
    assert out.name == "2026-12-17"
    assert len(_read(out / "broker_dealers.csv")) == 5
    assert len(_read(out / "bd_affiliations.csv")) == 1
    assert {r["crd"] for r in _read(out / "firm_lei.csv")} == {"111", "333"}
    assert json.loads((out / "summary.json").read_text())["firm_lei"] == 2
