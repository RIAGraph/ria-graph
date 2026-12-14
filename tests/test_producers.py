import csv
import gzip
import http.client
import io
import json
import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import producers  # noqa: E402
from riagraph import emails, release  # noqa: E402

FL_LIC = ["License Number", "Full Name", "First Name", "Middle Name", "Last Name", "NPN Number", "Residency Type",
          "License TYCL", "License TYCL Desc", "License Status", "License Issue Date", "Email Address",
          "Business Phone", "Business Address1", "Business Address2", "Business City", "Business State",
          "Business Zip", "Business County", "Mailing Address", "Mailing Address2", "Mailing City", "Mailing State",
          "Mailing Zip"]
FL_APPT = ["License Number", "Full Name", "First Name", "Middle Name", "Last Name", "NPN Number", "Residency Type",
           "Appointing Entity Number", "Appointing Entity Name", "Appointment TYCL", "Appointment TYCL Desc",
           "Appointment Status", "Appointment Issue Date", "Appointment Expiration Date", "Email Address",
           "Business Phone", "Business Address1", "Business Address2", "Business City", "Business State",
           "Business Zip", "Business County", "Mailing Address", "Mailing Address2", "Mailing City", "Mailing State",
           "Mailing Zip"]
TX_AGENTS = ["NPN", "License number", "Name", "License type", "Qualification", "Issue date", "Expiration date", "City",
             "State", "Postal code", "Province"]
TX_APPT = ["NAIC ID", "Insurance company name", "Appointment active date", "Appointment type", "Agent NPN",
           "Agent name", "City", "State", "Postal code"]


def w(v):
    return f'="{v}"'


def fl_lic(npn, first, last, res, code, desc, issued, email="", phone="", city="TAMPA", state="FL", zip_="33602",
           mail_city="TAMPA"):
    return {"License Number": "W1", "Full Name": f"{last}, {first}", "First Name": first, "Middle Name": "",
            "Last Name": last, "NPN Number": w(npn), "Residency Type": res, "License TYCL": w(code),
            "License TYCL Desc": desc, "License Status": "VALID", "License Issue Date": f"{issued} 12:00:00 AM",
            "Email Address": email, "Business Phone": w(phone) if phone else "", "Business Address1": "1 MAIN ST",
            "Business Address2": "STE 2", "Business City": city, "Business State": state, "Business Zip": w(zip_),
            "Business County": "", "Mailing Address": "PO BOX 9", "Mailing Address2": "", "Mailing City": mail_city,
            "Mailing State": state, "Mailing Zip": w(zip_)}


def fl_appt(npn, code, name, desc, issued):
    return {"NPN Number": w(npn), "Appointing Entity Number": w(code), "Appointing Entity Name": name,
            "Appointment TYCL Desc": desc, "Appointment Status": "ACTIVE",
            "Appointment Issue Date": f"{issued} 12:00:00 AM"}


def write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    wr = csv.DictWriter(buf, fieldnames=header, restval="")
    wr.writeheader()
    wr.writerows(rows)
    path.write_bytes(gzip.compress(buf.getvalue().encode("utf-8-sig")))


def raw_tree(data):
    raw = data / "raw" / "producers" / "2026-12-13"
    write(raw / "fl_AllValidLicensesIndividual(A-K).csv.gz", FL_LIC, [
        # 111: FL resident life/VA agent, work email, in TX too
        fl_lic("111", "JANE", "DOE", "Resident", "0214", "LIFE INCL VARIABLE ANNUITY", "3/1/2010",
               email="Jane@DoeInsurance.com", phone="8135551212"),
        fl_lic("111", "JANE", "DOE", "Resident", "0240", "HEALTH", "5/2/2012", email="Jane@DoeInsurance.com"),
        # 222: nonresident P&C agent with a personal email
        fl_lic("222", "BOB", "ROE", "Non-Resident", "0920", "NONRES GEN LINES (PROP & CAS)", "1/5/2020",
               email="bobroe@yahoo.co.uk", city="ATLANTA", state="GA", zip_="30301"),
        # 333: adjuster only: dropped
        fl_lic("333", "ADA", "ADJ", "Resident", "0620", "ADJUSTER - ALL LINES", "1/1/2015", email="ada@adjco.com"),
    ])
    write(raw / "fl_AllValidLicensesIndividual(L-Z).csv.gz", FL_LIC, [
        fl_lic("444", "MARK", "SMITH", "Resident", "0218", "LIFE & HEALTH", "7/7/2018", email="mark@flgov.state.fl.us",
               city="ORLANDO"),
    ])
    write(raw / "fl_AllActiveAppointmentsIndividual(A-C).csv.gz", FL_APPT, [
        fl_appt("111", "05052", "AMERICAN GENERAL LIFE INSURANCE COMPANY", "LIFE INCL VARIABLE ANNUITY", "4/1/2011"),
        fl_appt("111", "05052", "AMERICAN GENERAL LIFE INSURANCE COMPANY", "HEALTH", "6/1/2012"),
        fl_appt("111", "87024", "AETNA HEALTH INC.", "HEALTH", "6/1/2013"),
        fl_appt("333", "20593", "ADJCO", "ADJUSTER - ALL LINES", "1/1/2016"),
    ])
    write(raw / "tx_agents.csv.gz", TX_AGENTS, [
        {"NPN": "111", "Name": "JANE DOE", "License type": "General Lines Agent",
         "Qualification": "Life, Accident, Health & HMO", "Issue date": "02/01/2009", "City": "TAMPA",
         "State": "FL", "Postal code": "33602"},
        {"NPN": "555", "Name": "TOM TEX", "License type": "General Lines Agent", "Qualification": "Property and Casualty",
         "Issue date": "01/15/2001", "City": "AUSTIN", "State": "TX", "Postal code": "78701"},
        {"NPN": "555", "Name": "TOM TEX", "License type": "Life Agent", "Qualification": "Life Agent/Agency",
         "Issue date": "03/15/2003", "City": "AUSTIN", "State": "TX", "Postal code": "78701"},
        {"NPN": "666", "Name": "AL ADJUSTER", "License type": "Adjuster", "Qualification": "Adjuster - P&C",
         "Issue date": "01/01/2020", "City": "DALLAS", "State": "TX", "Postal code": "75201"},
    ])
    write(raw / "tx_appointments.csv.gz", TX_APPT, [
        {"NAIC ID": "60488", "Insurance company name": "American General Life Insurance Company",
         "Appointment active date": "08/29/2016", "Appointment type": "Life", "Agent NPN": "555"},
        {"NAIC ID": "95490", "Insurance company name": "Aetna Health Inc.", "Appointment active date": "01/02/2017",
         "Appointment type": "Life, Accident, Health and HMO", "Agent NPN": "111"},
        {"NAIC ID": "60488", "Insurance company name": "American General Life Insurance Company",
         "Appointment active date": "08/29/2016", "Appointment type": "Life", "Agent NPN": "666"},
    ])
    # IAPD: Jane Doe has a branch in Tampa; two Tom Texes in Texas -> ambiguous, no link
    iapd = data / "iapd" / "2026-12-04"
    iapd.mkdir(parents=True)
    reps = [{"crd": "9001", "spells": [], "branch": {"100": ["TAMPA", "FL"]}, "exams": ["S65"], "first": "2009-01-01"},
            {"crd": "9002", "spells": [], "branch": {"100": ["AUSTIN", "TX"]}, "exams": [], "first": ""},
            {"crd": "9003", "spells": [], "branch": {"200": ["HOUSTON", "TX"]}, "exams": [], "first": ""},
            {"crd": "9004", "spells": [], "branch": {"200": ["MIAMI", "FL"]}, "exams": [], "first": ""}]
    (iapd / "reps.jsonl.gz").write_bytes(gzip.compress("\n".join(json.dumps(r) for r in reps).encode()))
    snap = data / "events" / "snapshot"
    snap.mkdir(parents=True)
    people = {"9001": {"name": "JANE A. DOE"}, "9002": {"name": "TOM TEX"}, "9003": {"name": "TOM TEX"},
              "9004": {"name": "MARK SMITH"}}
    (snap / "people.json.gz").write_bytes(gzip.compress(json.dumps(people).encode()))
    return raw


def read_gz(path):
    with gzip.open(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


# ---------- unit rules ----------

def test_lines_from_license_text():
    L = producers.lines_for
    assert L("LIFE INCL VARIABLE ANNUITY") == {"life", "annuity", "variable_annuity"}
    assert L("NONRES LIFE, HEALTH, & VAR ANN") == {"life", "annuity", "variable_annuity", "health"}
    assert L("VARIABLE ANNUITY") == {"annuity", "variable_annuity"}
    assert L("HEALTH") == {"health"}
    assert L("NONRES GEN LINES (PROP & CAS)") == {"pc"}
    assert L("NONRES PERSONAL LINES AGENT") == {"pc"}
    assert L("ADJUSTER - ALL LINES") == {"adjuster"}
    assert L("NONRES PUBLIC ADJ - PROPERTY & CASUALTY") == {"adjuster"}
    assert L("TITLE") == {"other"}
    assert L("CUSTOMER REPRESENTATIVE") == {"other"}
    # Texas: license type + qualification
    assert L("General Lines Agent Life, Accident, Health & HMO") == {"life", "annuity", "health"}
    assert L("General Lines Agent Property and Casualty") == {"pc"}
    assert L("Life Agent Life Agent/Agency") == {"life", "annuity"}
    assert L("Life Agt Not Exceeding $25,000 Life Ins Not Exceeding $25,000") == {"life"}
    assert L("Pers Lines Prop and Cas Agent Personal Lines Prop and Cas") == {"pc"}
    assert L("Adjuster - DHS Texas Adjuster - All Lines DHS TX") == {"adjuster"}
    assert L("Life Stlmnt Broker") == {"other"}
    assert L("Escrow Officer") == {"other"}


def test_free_mail_covers_country_tlds_and_isp_subdomains():
    f = emails.is_free_mail
    for d in ["gmail.com", "yahoo.co.uk", "hotmail.es", "cfl.rr.com", "tampabay.rr.com", "outlook.com", "aol.com",
              "bellsouth.net", "icloud.com"]:
        assert f(d), d
    for d in ["gmail.con", "gmail.com.com", "gmail.com.tpusa", "yahoo.ocm", "gmail.vom", "myyahoo.com", "gmaill.com",
              "yahooo.com", "gmailc.om"]:  # typos agents filed
        assert f(d), d
    for d in ["doeinsurance.com", "statefarm.com", "liveoak.com", "yahooinsurance.com", "live.acme-ins.com", "wfgmail.com",
              "outlook.acme-ins.com"]:
        assert not f(d), d


def test_dates_and_unwrap():
    assert producers.iso("7/18/1990 12:00:00 AM") == "1990-07-18"
    assert producers.iso("08/29/2016") == "2016-08-29"
    assert producers.iso("2016-08-29T00:00:00.000") == "2016-08-29"
    assert producers.iso("") == ""
    assert producers.iso("12/04/1200") == ""  # one FL appointment carries this typo
    assert producers.unwrap('="0814"') == "0814"


# ---------- build ----------

def test_build_merges_states_and_drops_adjusters(tmp_path):
    data = tmp_path / "data"
    raw_tree(data)
    out = tmp_path / "out"
    summary = producers.build(data, out)
    rows = {r["npn"]: r for r in read_gz(out / "producers.csv.gz")}
    assert set(rows) == {"111", "222", "444", "555"}  # 333 and 666 are adjusters only
    jane = rows["111"]
    assert jane["license_states"] == "FL,TX"
    assert jane["fl_residency"] == "resident"
    assert jane["lines"] == "life,annuity,variable_annuity,health"
    assert jane["first_licensed"] == "2009-02-01"
    assert (jane["city"], jane["state"]) == ("TAMPA", "FL")
    assert jane["carriers"] == "2"  # American General + Aetna (FL and TX Aetna count once)
    assert jane["crd"] == "9001" and jane["crd_match"] == "name_city"
    tom = rows["555"]
    assert tom["license_states"] == "TX" and tom["lines"] == "life,annuity,pc" and tom["fl_residency"] == ""
    assert (tom["city"], tom["state"]) == ("AUSTIN", "TX")
    assert tom["crd"] == ""  # two TOM TEX reps in TX: ambiguous
    assert rows["444"]["crd"] == "9004" and rows["444"]["crd_match"] == "name_state"
    assert rows["222"]["fl_residency"] == "nonresident" and rows["222"]["state"] == "GA"
    assert summary["producers"] == 4


def test_appointments_collapse_and_naic(tmp_path):
    data = tmp_path / "data"
    raw_tree(data)
    out = tmp_path / "out"
    producers.build(data, out)
    got = sorted((r["npn"], r["state"], r["carrier_code"], r["carrier_naic"], r["lines"], r["since"])
                 for r in read_gz(out / "appointments.csv.gz"))
    assert got == [
        ("111", "FL", "05052", "60488", "life,annuity,variable_annuity,health", "2011-04-01"),
        ("111", "FL", "87024", "95490", "health", "2013-06-01"),
        ("111", "TX", "95490", "95490", "life,annuity,health", "2017-01-02"),
        ("555", "TX", "60488", "60488", "life,annuity", "2016-08-29"),
    ]  # adjusters (333, 666) left out


def test_contacts_split_work_email_from_private(tmp_path):
    data = tmp_path / "data"
    raw_tree(data)
    out = tmp_path / "out"
    producers.build(data, out)
    pub = {r["npn"]: r for r in read_gz(out / "contacts.csv.gz")}
    assert pub["111"]["email"] == "jane@doeinsurance.com"
    assert pub["111"]["phone"] == "8135551212"
    assert pub["111"]["address1"] == "1 MAIN ST" and pub["111"]["zip"] == "33602"
    assert pub["222"]["email"] == ""  # free-mail never in the public contacts file
    assert pub["444"]["email"] == ""  # government address
    assert "333" not in pub and "555" not in pub  # adjuster; TX publishes no contacts
    header = list(pub["111"])
    assert not any(h.startswith("mail") for h in header)
    priv = {r["npn"]: r for r in read_gz(out / "contacts_private.csv.gz")}
    assert priv["222"]["email"] == "bobroe@yahoo.co.uk"
    assert priv["111"]["mail_address1"] == "PO BOX 9"


def test_release_tables_gate_and_policy(tmp_path):
    from conftest import make_data_root
    data = make_data_root(tmp_path / "root")
    raw_tree(tmp_path / "pipe")
    producers.build(tmp_path / "pipe", data / "producers" / "2026-12-13")
    # a free-mail address slipped into the contacts file must still not ship
    p = data / "producers" / "2026-12-13" / "contacts.csv.gz"
    rows = read_gz(p)
    next(r for r in rows if r["npn"] == "444")["email"] = "someone@gmail.com"
    buf = io.StringIO()
    wr = csv.DictWriter(buf, fieldnames=list(rows[0]))
    wr.writeheader()
    wr.writerows(rows)
    p.write_bytes(gzip.compress(buf.getvalue().encode()))
    opt = tmp_path / "optout.txt"
    opt.write_text(release.optout_hash("jane@doeinsurance.com") + "\n")

    man = release.build(data, tmp_path / "rel")
    db = duckdb.connect(str(tmp_path / "rel" / "riagraph.duckdb"), read_only=True)
    tables = {r[0] for r in db.execute("select table_name from information_schema.tables").fetchall()}
    assert {"producers", "producer_appointments"} <= tables and "producer_contacts" not in tables
    assert "producer_contacts" in man["withheld"]
    assert db.execute("select data_type from information_schema.columns where table_name='producers' "
                      "and column_name='npn'").fetchone() == ("VARCHAR",)
    db.close()

    man = release.build(data, tmp_path / "rel_e", ship_emails=True, optout=opt)
    assert "producer_contacts" in man["withheld"]  # --ship-emails alone does not ship agent contacts
    release.build(data, tmp_path / "rel2", ship_contacts=True, optout=opt)
    db = duckdb.connect(str(tmp_path / "rel2" / "riagraph.duckdb"), read_only=True)
    got = db.execute("select npn, email from producer_contacts order by npn").fetchall()
    cols = [r[0] for r in db.execute("select column_name from information_schema.columns "
                                     "where table_name='producer_contacts'").fetchall()]
    db.close()
    emails_shipped = {e for _, e in got if e}
    assert not any(emails.is_free_mail(e.split("@")[1]) for e in emails_shipped)
    assert "111" not in {n for n, _ in got}  # opted out: whole contact row dropped
    assert not any(c.startswith("mail") for c in cols)


def test_build_refuses_a_partial_fetch(tmp_path):
    import pytest
    data = tmp_path / "data"
    raw = raw_tree(data)
    (raw / "tx_appointments.csv.gz").unlink()
    with pytest.raises(SystemExit, match="tx_appointments"):
        producers.build(data, tmp_path / "out")


# ---------- Texas fetch ----------

class FakeSocrata:
    """data.texas.gov stand-in: view metadata, count(*), and JSON pages; fails the first try of page 2."""

    def __init__(self, rows, count=None):
        self.rows, self.count, self.calls, self.failed = rows, len(rows) if count is None else count, [], False
        self.cut = False

    def __call__(self, url):
        self.calls.append(url)
        if url.endswith("/api/views/v1.json"):
            body = {"columns": [{"name": "Agent NPN", "fieldName": "agent_npn"},
                                {"name": "Appointment active date", "fieldName": "appointment_active_date"},
                                {"name": "Postal code", "fieldName": "postal_code"}]}
        elif "count(*)" in url:
            body = [{"count": str(self.count)}]
        else:
            offset = int(url.split("$offset=")[1].split("&")[0])
            limit = int(url.split("$limit=")[1].split("&")[0])
            if offset == limit and not self.failed:
                self.failed = True
                return io.BytesIO(b'[{"agent_npn":"1"')  # cut off mid-stream, as the live 500s were
            if offset == 2 * limit and not self.cut:
                self.cut = True
                raise http.client.IncompleteRead(b"[")  # chunked response dropped part way
            body = self.rows[offset:offset + limit]
        return io.BytesIO(json.dumps(body).encode())


def test_tx_download_pages_retries_and_keeps_export_headers(tmp_path, monkeypatch):
    monkeypatch.setattr(producers.time, "sleep", lambda s: None)
    rows = [{"agent_npn": str(i), "appointment_active_date": "2016-08-29T00:00:00.000"} for i in range(5)]
    rows[3]["postal_code"] = "78572"
    fake = FakeSocrata(rows)
    dest = tmp_path / "tx_appointments.csv.gz"
    producers.tx_download("v1", dest, get=fake, page=2)
    with gzip.open(dest, "rt", newline="") as fh:
        got = list(csv.DictReader(fh))
    assert [r["Agent NPN"] for r in got] == ["0", "1", "2", "3", "4"]
    assert got[3]["Postal code"] == "78572" and got[0]["Postal code"] == ""
    assert all("$order=:id" in c for c in fake.calls if "$offset=" in c)
    assert not (tmp_path / "tx_appointments.csv.gz.part").exists()


def test_tx_download_refuses_a_short_total(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(producers.time, "sleep", lambda s: None)
    fake = FakeSocrata([{"agent_npn": "1"}], count=3)
    dest = tmp_path / "tx_agents.csv.gz"
    with pytest.raises(SystemExit, match="1 of 3"):
        producers.tx_download("v1", dest, get=fake, page=2)
    assert not dest.exists()
