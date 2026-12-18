import gzip
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import events as ev

SEC_XML = """<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDFirmSECReport GenOn="2026-12-04"><Firms>
<Firm><Info FirmCrdNb="100" BusNm="ACME WEALTH" LegalNm="ACME WEALTH LLC"/><MainAddr City="AUSTIN" State="TX"/>
<Rgstn FirmType="Registered" St="APPROVED" Dt="2026-11-20"/><Filing Dt="2026-11-20"/>
<FormInfo><Part1A><Item5A TtlEmp="5"/><Item5B Q5B1="3"/><Item5F Q5F2C="200000000"/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="200" BusNm="ERA FUND MGR"/><MainAddr City="LONDON" Cntry="United Kingdom"/>
<MailingAddr City="LONDON" State="" Cntry="United Kingdom"/>
<Rgstn FirmType="ERA" St="ACTIVE" Dt="2019-01-01"/><Filing Dt="2026-03-01"/>
<FormInfo><Part1A><Item5F/></Part1A></FormInfo></Firm>
</Firms></IAPDFirmSECReport>"""

STATE_XML = """<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDFirmStateReport GenOn="2026-12-04"><Firms>
<Firm><Info FirmCrdNb="300" BusNm="SMALL RIA"/><MainAddr City="RENO" State="NV"/>
<StateRgstn><Rgltrs><Rgltr Cd="NV" St="APPROVED" Dt="2026-10-02"/><Rgltr Cd="CA" St="APPROVED" Dt="2026-11-01"/></Rgltrs></StateRgstn>
<Filing Dt="2026-11-01"/></Firm>
<Firm><Info FirmCrdNb="400" BusNm="HOME OFFICE RIA"/><MainAddr PhNb="555"/>
<MailingAddr City="BOISE" State="ID" Cntry="United States"/>
<StateRgstn><Rgltrs><Rgltr Cd="ID" St="APPROVED" Dt="2021-01-01"/><Rgltr Cd="OR" St="ACTIVE" Dt="2021-02-01"/>
<Rgltr Cd="WA" St="TERMREQUEST" Dt="2021-03-01"/></Rgltrs></StateRgstn><Filing Dt="2026-01-01"/></Firm>
</Firms></IAPDFirmStateReport>"""

INDVL_XML = """<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDIndividualReport GenOn="2026-12-04"><Indvls>
<Indvl><Info lastNm="DOE" firstNm="JANE" indvlPK="9001"/>
<CrntEmps><CrntEmp orgNm="ACME WEALTH LLC" orgPK="100" city="AUSTIN" state="TX"><CrntRgstns>
<CrntRgstn regAuth="TX" regCat="RA" st="APPROVED" stDt="2026-11-25"/>
<CrntRgstn regAuth="IA" regCat="RA" st="APPROVED" stDt="2026-11-26"/></CrntRgstns></CrntEmp></CrntEmps>
<PrevRgstns><PrevRgstn orgNm="BIG WIREHOUSE" orgPK="7" regBeginDt="2010-01-04" regEndDt="2026-11-14"/></PrevRgstns>
</Indvl>
<Indvl><Info lastNm="ROE" firstNm="RAY" indvlPK="9002"/>
<PrevRgstns><PrevRgstn orgNm="ACME WEALTH LLC" orgPK="100" regBeginDt="2020-01-04" regEndDt="2026-12-01"/></PrevRgstns>
</Indvl>
</Indvls></IAPDIndividualReport>"""


def _write(tmp_path):
    sec = tmp_path / "iapd_firms_sec__IA_FIRM_SEC_Feed_12_04_2026.xml.gz"
    st = tmp_path / "iapd_firms_state__IA_FIRM_STATE_Feed_12_04_2026.xml.gz"
    ind = tmp_path / "iapd_individuals__IA_INDVL_Feed_12_04_2026.xml.zip"
    sec.write_bytes(gzip.compress(SEC_XML.encode("latin-1")))
    st.write_bytes(gzip.compress(STATE_XML.encode("latin-1")))
    with zipfile.ZipFile(ind, "w") as z:
        z.writestr("IA_INDVL_Feed_12_04_2026.xml", INDVL_XML)
    return {"iapd_firms_sec": sec, "iapd_firms_state": st, "iapd_individuals": ind}


def test_parse_firms(tmp_path):
    f = _write(tmp_path)
    firms = ev.parse_firms(f["iapd_firms_sec"], "sec") | ev.parse_firms(f["iapd_firms_state"], "state")
    assert firms["100"] == {"name": "ACME WEALTH", "kind": "sec", "reg_dt": "2026-11-20", "filed": "2026-11-20",
                            "aum_m": 200.0, "staff": 5, "advisors": 3, "city": "AUSTIN", "state": "TX",
                            "country": "", "mail_state": "", "reg_states": []}
    assert firms["200"]["kind"] == "era" and firms["200"]["aum_m"] is None
    assert firms["300"]["kind"] == "state" and firms["300"]["reg_dt"] == "2026-10-02"
    assert firms["300"]["reg_states"] == ["CA", "NV"]


def test_parse_firms_withheld_and_foreign_addresses(tmp_path):
    f = _write(tmp_path)
    firms = ev.parse_firms(f["iapd_firms_sec"], "sec") | ev.parse_firms(f["iapd_firms_state"], "state")
    home = firms["400"]  # private-residence rule: main office withheld, mailing address kept
    assert (home["state"], home["mail_state"], home["country"]) == ("", "ID", "United States")
    assert home["reg_states"] == ["ID", "OR"]  # live registrations only
    era = firms["200"]
    assert (era["state"], era["mail_state"], era["country"]) == ("", "", "United Kingdom")


def test_parse_people(tmp_path):
    p = ev.parse_people(_write(tmp_path)["iapd_individuals"])
    assert p["9001"] == {"name": "JANE DOE", "cur": {"100": ["2026-11-25", "ACME WEALTH LLC"]},
                         "prev": [["7", "2026-11-14", "BIG WIREHOUSE"]]}
    assert p["9002"]["cur"] == {} and p["9002"]["prev"] == [["100", "2026-12-01", "ACME WEALTH LLC"]]


def test_dated_events_and_moves(tmp_path):
    f = _write(tmp_path)
    firms = ev.parse_firms(f["iapd_firms_sec"], "sec") | ev.parse_firms(f["iapd_firms_state"], "state")
    people = ev.parse_people(f["iapd_individuals"])
    es = ev.dated_events(firms, people, since="2026-10-01")
    kinds = sorted((e["type"], e["subject_crd"], e["firm_crd"], e["date"]) for e in es)
    assert ("new_registration", "100", "100", "2026-11-20") in kinds
    assert ("new_registration", "300", "300", "2026-10-02") in kinds
    assert ("advisor_move", "9001", "100", "2026-11-25") in kinds  # left 7, joined 100 within 90 days
    assert ("advisor_departure", "9002", "100", "2026-12-01") in kinds
    assert not any(k[0] in ("advisor_join", "advisor_departure") and k[1] == "9001" for k in kinds)
    mv = next(e for e in es if e["type"] == "advisor_move")
    assert mv["from_crd"] == "7" and mv["from_name"] == "BIG WIREHOUSE" and mv["firm_name"] == "ACME WEALTH"
    assert not any(e["subject_crd"] == "200" for e in es)  # ERA registered 2019: before since


def test_diff_events():
    prev = {"100": {"name": "ACME", "kind": "sec", "aum_m": 100.0, "filed": "2025-03-01", "staff": 5},
            "200": {"name": "GONE LLC", "kind": "sec", "aum_m": 50.0, "filed": "2025-03-01", "staff": 2},
            "300": {"name": "SMALL", "kind": "state", "aum_m": None, "filed": "2025-03-01", "staff": 1}}
    cur = {"100": {"name": "ACME PARTNERS", "kind": "sec", "aum_m": 140.0, "filed": "2026-03-01", "staff": 5},
           "300": {"name": "SMALL", "kind": "sec", "aum_m": 110.0, "filed": "2026-03-01", "staff": 1}}
    es = {(e["type"], e["subject_crd"]): e for e in ev.diff_firms(prev, cur, today="2026-12-05")}
    assert set(es) == {("withdrawal", "200"), ("name_change", "100"), ("aum_change", "100"),
                       ("switch_to_sec", "300")}
    assert es[("aum_change", "100")]["detail"] == "100.0 -> 140.0 ($M, +40%), ADV filed 2026-03-01"
    assert es[("name_change", "100")]["detail"] == "ACME -> ACME PARTNERS"


def test_merge_keeps_new_keys_only():
    old = [{"type": "withdrawal", "subject_crd": "1", "firm_crd": "1", "date": "2026-12-01"}]
    new = old + [{"type": "withdrawal", "subject_crd": "2", "firm_crd": "2", "date": "2026-12-05"}]
    fresh = ev.new_events(old, new)
    assert [e["subject_crd"] for e in fresh] == ["2"]


def test_diff_people_left_industry():
    prev = {"1": {"name": "A B", "cur": {"100": ["2020-01-01", "ACME"]}}, "2": {"name": "C D", "cur": {}}}
    cur = {"2": {"name": "C D", "cur": {}}}
    es = ev.diff_people(prev, cur, {"100": {"name": "ACME WEALTH"}}, today="2026-12-05")
    assert [(e["type"], e["subject_crd"], e["firm_crd"], e["firm_name"]) for e in es] == [
        ("left_industry", "1", "100", "ACME WEALTH")]
