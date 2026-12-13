import csv
import gzip
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import banks  # noqa: E402

RCT1_COLS = ["IDRSSD", "RCONA345", "RCONA346", "RCONB867", "RCFDB894", "RCONB894", "RCONB895", "RCONB896",
             "RCONB897", "RCONB898", "RCONB868", "RCONB869", "RCONB872", "RCONB880", "RCONJ259", "RCONJ255"]
RCT2_COLS = ["IDRSSD", "RIAD4070"]


def tsv(cols, rows):
    """CDR layout: header, a description row, then data rows."""
    lines = ["\t".join(f'"{c}"' if c == "IDRSSD" else c for c in cols), "\t".join([""] + ["DESC"] * (len(cols) - 1))]
    lines += ["\t".join(str(r.get(c, "")) for c in cols) for r in rows]
    return "\n".join(lines) + "\n"


POR_COLS = ["IDRSSD", "FDIC Certificate Number", "Financial Institution Name", "Financial Institution City",
            "Financial Institution State"]


def por(rows):
    return "\n".join(["\t".join(f'"{c}"' if c == "IDRSSD" else c for c in POR_COLS)] +
                     ["\t".join(str(r.get(c, "")) for c in POR_COLS) for r in rows]) + "\n"


def test_cdr_periods():
    page = ('<select name="x" id="DatesDropDownList" class="valuelabel">\n'
            '<option selected="selected" value="154">09/30/2026</option>\n<option value="20">03/31/2001</option>\n'
            '</select><select id="other"><option value="9">12/31/1999</option></select>')
    assert banks.cdr_periods(page) == [("154", "20260930"), ("20", "20010331")]


def test_keep_rct_por():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("FFIEC CDR Call Bulk POR 09302026.txt", "por")
        z.writestr("FFIEC CDR Call Schedule RCT 09302026(2 of 2).txt", "b")
        z.writestr("FFIEC CDR Call Schedule RCT 09302026(1 of 2).txt", "a")
        z.writestr("FFIEC CDR Call Schedule RCA 09302026.txt", "x")
    assert banks.keep_rct_por(buf.getvalue()) == (["a", "b"], "por")


def test_parse_rct_joins_parts_prefers_rcfd_and_converts_to_millions():
    p1 = tsv(RCT1_COLS, [
        {"IDRSSD": 1, "RCONA345": "true", "RCONA346": "true", "RCONB867": "true", "RCFDB894": 900000,
         "RCONB894": 500000, "RCONB895": 250000, "RCONB896": 40, "RCONB897": 10, "RCONB898": 1000,
         "RCONB868": 300000, "RCONB869": 100, "RCONB872": 2000, "RCONB880": 500, "RCONJ259": 7000, "RCONJ255": 0},
        {"IDRSSD": 2, "RCONA345": "true", "RCONA346": "true", "RCONB867": "true"},   # Q4-only filer, mid-year
        {"IDRSSD": 3, "RCONA345": "false", "RCONA346": "false", "RCONB867": "false"},
    ])
    p2 = tsv(RCT2_COLS, [{"IDRSSD": 1, "RIAD4070": 12500}, {"IDRSSD": 2, "RIAD4070": 300}, {"IDRSSD": 3}])
    rows = banks.parse_rct([p1, p2])
    assert set(rows) == {"1", "2", "3"}
    a = rows["1"]
    assert a["powers"] == "true" and a["exercised"] == "true"
    assert a["managed_m"] == 900.0          # RCFD (consolidated) wins over RCON
    assert a["non_managed_m"] == 250.0
    assert a["fiduciary_assets_m"] == 1150.0
    assert a["managed_accounts"] == 40 and a["non_managed_accounts"] == 10
    assert a["custody_m"] == 1.0 and a["personal_trust_m"] == 300.1 and a["retirement_m"] == 2.5
    assert a["ira_m"] == 7.0 and a["foundation_endowment_m"] == 0.0 and a["fiduciary_income_m"] == 12.5
    assert rows["2"]["fiduciary_assets_m"] is None and rows["2"]["fiduciary_income_m"] == 0.3
    assert rows["3"]["powers"] == "false"


def test_charter():
    assert banks.charter({"CHTR_TYPE_CD": "200", "CHTR_AUTH_CD": "1"}) == "national bank"
    assert banks.charter({"CHTR_TYPE_CD": "200", "CHTR_AUTH_CD": "2"}) == "state bank"
    assert banks.charter({"CHTR_TYPE_CD": "250", "CHTR_AUTH_CD": "1"}) == "national trust"
    assert banks.charter({"CHTR_TYPE_CD": "250", "CHTR_AUTH_CD": "2"}) == "state trust"
    assert banks.charter({"CHTR_TYPE_CD": "300", "CHTR_AUTH_CD": "2"}) == "savings"
    assert banks.charter({"CHTR_TYPE_CD": "340", "CHTR_AUTH_CD": "2"}) == "state bank"   # industrial bank
    assert banks.charter({"CHTR_TYPE_CD": "330", "CHTR_AUTH_CD": "1"}) is None           # credit union
    assert banks.charter({"CHTR_TYPE_CD": "500", "CHTR_AUTH_CD": "0"}) is None           # holding company


def test_parents_current_controlling_highest_equity():
    rels = [
        {"#ID_RSSD_PARENT": "10", "ID_RSSD_OFFSPRING": "1", "RELN_LVL": "1", "CTRL_IND": "1", "PCT_EQUITY": "80.00",
         "DT_END": "99991231"},
        {"#ID_RSSD_PARENT": "11", "ID_RSSD_OFFSPRING": "1", "RELN_LVL": "1", "CTRL_IND": "1", "PCT_EQUITY": "100.00",
         "DT_END": "99991231"},
        {"#ID_RSSD_PARENT": "12", "ID_RSSD_OFFSPRING": "2", "RELN_LVL": "1", "CTRL_IND": "1", "PCT_EQUITY": "100.00",
         "DT_END": "20070629"},                               # ended
        {"#ID_RSSD_PARENT": "13", "ID_RSSD_OFFSPRING": "3", "RELN_LVL": "2", "CTRL_IND": "1", "PCT_EQUITY": "100.00",
         "DT_END": "99991231"},                               # indirect
    ]
    assert banks.parents(rels) == {"1": "11"}


def test_name_key_and_ria_match():
    assert banks.name_key("The Bryn Mawr Trust Company, N.A.") == banks.name_key("BRYN MAWR TRUST CO")
    assert banks.name_key("First National Bank of Omaha, National Association") == \
        banks.name_key("FIRST NATIONAL BANK OF OMAHA")
    firms = {"100": {"name": "BRYN MAWR TRUST CO", "city": "BRYN MAWR", "state": "PA"},
             "200": {"name": "ACME TRUST COMPANY", "city": "DALLAS", "state": "TX"},
             "201": {"name": "Acme Trust Co., LLC", "city": "AUSTIN", "state": "TX"},
             "300": {"name": "CHEVY CHASE TRUST CO", "city": "BETHESDA", "state": "MD"}}
    idx = banks.ria_index(firms)
    assert banks.match_ria(idx, "The Bryn Mawr Trust Company", "Bryn Mawr", "PA") == ("100", "name_state")
    assert banks.match_ria(idx, "ACME TRUST COMPANY", "AUSTIN", "TX") == ("201", "name_state_city")  # city breaks tie
    assert banks.match_ria(idx, "ACME TRUST COMPANY", "HOUSTON", "TX") == ("", "")                   # still ambiguous
    assert banks.match_ria(idx, "CHEVY CHASE TRUST CO", "BETHESDA", "VA") == ("", "")                # other state


def _zip(path, name, text):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(name, text)


NIC_COLS = ["#ID_RSSD", "CHTR_TYPE_CD", "CHTR_AUTH_CD", "ENTITY_TYPE", "NM_LGL", "CITY", "STATE_ABBR_NM", "URL",
            "PRIM_FED_REG", "ID_FDIC_CERT"]


def make_tree(tmp_path):
    data = tmp_path / "data"
    raw = data / "raw" / "banks"
    q4, q3 = raw / "cdr" / "20251231", raw / "cdr" / "20260930"
    for d in (q4, q3):
        d.mkdir(parents=True)
    big = {"RCONA345": "true", "RCONA346": "true", "RCONB867": "true"}
    with gzip.open(q4 / "rct1.tsv.gz", "wt") as fh:
        fh.write(tsv(RCT1_COLS, [{"IDRSSD": 1, **big, "RCONB894": 1000000, "RCONB895": 0},
                                 {"IDRSSD": 2, **big, "RCONB894": 50000, "RCONB895": 25000},
                                 {"IDRSSD": 4, "RCONA345": "false", "RCONA346": "false", "RCONB867": "false"}]))
    with gzip.open(q4 / "rct2.tsv.gz", "wt") as fh:
        fh.write(tsv(RCT2_COLS, [{"IDRSSD": 1, "RIAD4070": 8000}, {"IDRSSD": 2, "RIAD4070": 400}]))
    with gzip.open(q4 / "por.tsv.gz", "wt") as fh:
        fh.write(por([{"IDRSSD": 1, "Financial Institution Name": "BIG BANK"},
                      {"IDRSSD": 2, "Financial Institution Name": "SMALL BANK"},
                      {"IDRSSD": 4, "Financial Institution Name": "NO TRUST BANK"}]))
    with gzip.open(q3 / "rct1.tsv.gz", "wt") as fh:
        fh.write(tsv(RCT1_COLS, [{"IDRSSD": 1, **big, "RCONB894": 1200000, "RCONB895": 0},
                                 {"IDRSSD": 2, **big},          # Q4-only filer: no figures in Q3
                                 {"IDRSSD": 4, "RCONA345": "false", "RCONA346": "false", "RCONB867": "false"}]))
    with gzip.open(q3 / "rct2.tsv.gz", "wt") as fh:
        fh.write(tsv(RCT2_COLS, [{"IDRSSD": 1, "RIAD4070": 6000}, {"IDRSSD": 2, "RIAD4070": 300}]))
    with gzip.open(q3 / "por.tsv.gz", "wt") as fh:
        fh.write(por([{"IDRSSD": 1, "Financial Institution Name": "BIG BANK", "FDIC Certificate Number": "111"},
                      {"IDRSSD": 2, "Financial Institution Name": "SMALL BANK", "FDIC Certificate Number": "222"},
                      {"IDRSSD": 4, "Financial Institution Name": "NO TRUST BANK"}]))
    nic = raw / "nic" / "2026-12-11"
    nic.mkdir(parents=True)
    attrs = [
        {"#ID_RSSD": "1", "CHTR_TYPE_CD": "200", "CHTR_AUTH_CD": "1", "ENTITY_TYPE": "NAT",
         "NM_LGL": "BIG BANK, NATIONAL ASSOCIATION      ", "CITY": "CHARLOTTE", "STATE_ABBR_NM": "NC", "URL": "0",
         "PRIM_FED_REG": "OCC", "ID_FDIC_CERT": "111"},
        {"#ID_RSSD": "2", "CHTR_TYPE_CD": "200", "CHTR_AUTH_CD": "2", "ENTITY_TYPE": "NMB", "NM_LGL": "SMALL BANK",
         "CITY": "AMES", "STATE_ABBR_NM": "IA", "URL": "WWW.SMALLBANK.COM", "PRIM_FED_REG": "FDIC",
         "ID_FDIC_CERT": "222"},
        {"#ID_RSSD": "3", "CHTR_TYPE_CD": "250", "CHTR_AUTH_CD": "2", "ENTITY_TYPE": "NTC",
         "NM_LGL": "ACME TRUST COMPANY", "CITY": "AUSTIN", "STATE_ABBR_NM": "TX", "URL": "0", "PRIM_FED_REG": "0",
         "ID_FDIC_CERT": "0"},
        {"#ID_RSSD": "4", "CHTR_TYPE_CD": "200", "CHTR_AUTH_CD": "2", "ENTITY_TYPE": "NMB",
         "NM_LGL": "NO TRUST BANK", "CITY": "X", "STATE_ABBR_NM": "OH", "URL": "0", "PRIM_FED_REG": "FDIC",
         "ID_FDIC_CERT": "0"},
        {"#ID_RSSD": "5", "CHTR_TYPE_CD": "330", "CHTR_AUTH_CD": "1", "ENTITY_TYPE": "FCU",
         "NM_LGL": "SOME FCU", "CITY": "X", "STATE_ABBR_NM": "OH", "URL": "0", "PRIM_FED_REG": "NCUA",
         "ID_FDIC_CERT": "0"},
        {"#ID_RSSD": "6", "CHTR_TYPE_CD": "250", "CHTR_AUTH_CD": "0", "ENTITY_TYPE": "INB",
         "NM_LGL": "NORTHERN TRUST CAYMAN INTERNATIONAL, LTD.", "CITY": "GEORGE TOWN", "STATE_ABBR_NM": "0",
         "URL": "0", "PRIM_FED_REG": "0", "ID_FDIC_CERT": "0"},                  # foreign subsidiary
        {"#ID_RSSD": "10", "CHTR_TYPE_CD": "500", "CHTR_AUTH_CD": "0", "ENTITY_TYPE": "FHD",
         "NM_LGL": "BIG BANCORP", "CITY": "CHARLOTTE", "STATE_ABBR_NM": "NC", "URL": "0", "PRIM_FED_REG": "FRS",
         "ID_FDIC_CERT": "0"},
    ]
    buf = io.StringIO()
    w = csv.DictWriter(buf, NIC_COLS)
    w.writeheader()
    w.writerows(attrs)
    _zip(nic / "attributes_active.zip", "CSV_ATTRIBUTES_ACTIVE.CSV", buf.getvalue())
    _zip(nic / "relationships.zip", "CSV_RELATIONSHIPS.CSV",
         "#ID_RSSD_PARENT,ID_RSSD_OFFSPRING,RELN_LVL,CTRL_IND,PCT_EQUITY,DT_END\n10,1,1,1,100.00,99991231\n")
    fdic = raw / "fdic" / "2026-12-13"
    fdic.mkdir(parents=True)
    with gzip.open(fdic / "institutions.json.gz", "wt") as fh:
        json.dump([{"CERT": 111, "FED_RSSD": "1", "WEBADDR": "www.bigbank.com"},
                   {"CERT": 222, "FED_RSSD": "2", "WEBADDR": "www.other.com"}], fh)
    snap = data / "events" / "snapshot"
    snap.mkdir(parents=True)
    with gzip.open(snap / "firms.json.gz", "wt") as fh:
        json.dump({"900": {"name": "Acme Trust Co", "city": "AUSTIN", "state": "TX"}}, fh)
    return data


def _rows(path):
    with (gzip.open(path, "rt", newline="") if str(path).endswith(".gz") else open(path, newline="")) as fh:
        return list(csv.DictReader(fh))


def test_build(tmp_path):
    data = make_tree(tmp_path)
    out = tmp_path / "out"
    summary = banks.build(data, out)
    rows = {r["rssd"]: r for r in _rows(out / "banks_trust.csv")}
    assert set(rows) == {"1", "2", "3"}  # no-trust bank, credit union, holding company, foreign sub left out
    a, b, c = rows["1"], rows["2"], rows["3"]
    assert a["name"] == "BIG BANK, NATIONAL ASSOCIATION" and a["charter"] == "national bank"
    assert a["regulator"] == "OCC" and a["parent_rssd"] == "10" and a["parent"] == "BIG BANCORP"
    assert a["rct_period"] == "2026-09-30" and a["fiduciary_assets_m"] == "1200.0"
    assert a["fiduciary_income_m"] == "8.0"    # last full year (Q4 year-to-date), not Q3 year-to-date
    assert a["website"] == "www.bigbank.com"   # NIC has none -> FDIC
    assert a["fdic_cert"] == "111"
    assert b["rct_period"] == "2025-12-31" and b["fiduciary_assets_m"] == "75.0"   # Q4-only filer
    assert b["website"] == "www.smallbank.com"                                    # NIC first, lowercased
    assert c["charter"] == "state trust" and c["regulator"] == "state" and c["fiduciary_assets_m"] == ""
    assert c["crd"] == "900" and c["crd_match"] == "name_state"
    q = _rows(out / "bank_trust_quarters.csv.gz")
    assert [(r["rssd"], r["period"]) for r in q] == [("1", "2025-12-31"), ("1", "2026-09-30"), ("2", "2025-12-31")]
    assert summary["institutions"] == 3 and summary["quarters"] == 2 and summary["matched_ria"] == 1
