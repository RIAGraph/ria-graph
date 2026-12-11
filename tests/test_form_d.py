import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import form_d as fd


def test_zip_links_handles_suffixed_names():
    html = ('<a href="/files/x/2026q3_d.zip">a</a><a href="/files/x/2013q4_d_0.zip">b</a>'
            '<a href="https://www.sec.gov/files/x/2009q1_d_0.zip">c</a><a href="/files/x/other.zip">d</a>')
    assert fd.zip_links(html) == {"2026q3": "https://www.sec.gov/files/x/2026q3_d.zip",
                                  "2013q4": "https://www.sec.gov/files/x/2013q4_d_0.zip",
                                  "2009q1": "https://www.sec.gov/files/x/2009q1_d_0.zip"}


import zipfile  # noqa: E402

SUB = ["ACCESSIONNUMBER", "FILE_NUM", "FILING_DATE", "SIC_CODE", "SCHEMAVERSION", "SUBMISSIONTYPE", "TESTORLIVE",
       "OVER100PERSONSFLAG", "OVER100ISSUERFLAG"]
ISS = ["ACCESSIONNUMBER", "IS_PRIMARYISSUER_FLAG", "ISSUER_SEQ_KEY", "CIK", "ENTITYNAME", "STREET1", "STREET2", "CITY",
       "STATEORCOUNTRY", "STATEORCOUNTRYDESCRIPTION", "ZIPCODE", "ISSUERPHONENUMBER", "JURISDICTIONOFINC",
       "ENTITYTYPE", "YEAROFINC_TIMESPAN_CHOICE", "YEAROFINC_VALUE_ENTERED"]
OFF = ["ACCESSIONNUMBER", "INDUSTRYGROUPTYPE", "INVESTMENTFUNDTYPE", "FEDERALEXEMPTIONS_ITEMS_LIST", "ISAMENDMENT",
       "PREVIOUSACCESSIONNUMBER", "SALE_DATE", "YETTOOCCUR", "MINIMUMINVESTMENTACCEPTED", "TOTALOFFERINGAMOUNT",
       "TOTALAMOUNTSOLD", "TOTALREMAINING", "HASNONACCREDITEDINVESTORS", "NUMBERNONACCREDITEDINVESTORS",
       "TOTALNUMBERALREADYINVESTED", "SALESCOMM_DOLLARAMOUNT", "FINDERSFEE_DOLLARAMOUNT"]
REC = ["ACCESSIONNUMBER", "RECIPIENT_SEQ_KEY", "RECIPIENTNAME", "RECIPIENTCRDNUMBER", "ASSOCIATEDBDNAME",
       "ASSOCIATEDBDCRDNUMBER", "CITY", "STATEORCOUNTRY", "STATES_OR_VALUE_LIST", "DESCRIPTIONS_LIST"]
REL = ["ACCESSIONNUMBER", "RELATEDPERSON_SEQ_KEY", "FIRSTNAME", "MIDDLENAME", "LASTNAME", "STREET1", "STREET2",
       "CITY", "STATEORCOUNTRY", "ZIPCODE",
       "RELATIONSHIP_1", "RELATIONSHIP_2", "RELATIONSHIP_3", "RELATIONSHIPCLARIFICATION"]


def tsv(cols, rows):
    return "\t".join(cols) + "\n" + "".join("\t".join(r.get(c, "") for c in cols) + "\n" for r in rows)


def make_zip(path, sub, iss, off, rec=None, rel=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Q/FORMDSUBMISSION.tsv", tsv(SUB, sub))
        z.writestr("Q/ISSUERS.tsv", tsv(ISS, iss))
        z.writestr("Q/OFFERING.tsv", tsv(OFF, off))
        if rec is not None:  # 2008q2 has no RECIPIENTS file
            z.writestr("Q/RECIPIENTS.tsv", tsv(REC, rec))
        z.writestr("Q/RELATEDPERSONS.tsv", tsv(REL, list(rel)))
    return path


def fund_quarter(tmp_path):
    sub = [{"ACCESSIONNUMBER": "A1", "FILING_DATE": "2019-03-29 17:29:14", "SUBMISSIONTYPE": "D"},
           {"ACCESSIONNUMBER": "A2", "FILING_DATE": "30-SEP-2026", "SUBMISSIONTYPE": "D"}]
    iss = [{"ACCESSIONNUMBER": "A1", "IS_PRIMARYISSUER_FLAG": "YES", "CIK": "0000123", "ENTITYNAME": "Acme Fund II, LP",
            "CITY": "Boston", "STATEORCOUNTRY": "MA", "ENTITYTYPE": "Limited Partnership",
            "STREET1": "9 Elm St", "ZIPCODE": "02110-1234"},
           {"ACCESSIONNUMBER": "A1", "IS_PRIMARYISSUER_FLAG": "NO", "CIK": "0000999", "ENTITYNAME": "Acme Parallel"},
           {"ACCESSIONNUMBER": "A2", "IS_PRIMARYISSUER_FLAG": "YES", "CIK": "456", "ENTITYNAME": "Widget Inc"}]
    off = [{"ACCESSIONNUMBER": "A1", "INDUSTRYGROUPTYPE": "Pooled Investment Fund",
            "INVESTMENTFUNDTYPE": "Private Equity Fund", "FEDERALEXEMPTIONS_ITEMS_LIST": "06b, 3C, 3C.7",
            "ISAMENDMENT": "false", "SALE_DATE": "2019-03-14", "MINIMUMINVESTMENTACCEPTED": "250000",
            "TOTALOFFERINGAMOUNT": "Indefinite", "TOTALAMOUNTSOLD": "5000000", "TOTALNUMBERALREADYINVESTED": "12",
            "SALESCOMM_DOLLARAMOUNT": "50000"},
           {"ACCESSIONNUMBER": "A2", "INDUSTRYGROUPTYPE": "Other Technology", "ISAMENDMENT": "false",
            "TOTALOFFERINGAMOUNT": "1000000", "TOTALAMOUNTSOLD": "0"}]
    rec = [{"ACCESSIONNUMBER": "A1", "RECIPIENTNAME": "Jane Rep", "RECIPIENTCRDNUMBER": "4823320",
            "ASSOCIATEDBDNAME": "Placement Securities LLC", "ASSOCIATEDBDCRDNUMBER": "0291361",
            "STATES_OR_VALUE_LIST": "FL, MN"},
           {"ACCESSIONNUMBER": "A1", "RECIPIENTNAME": "Placement Securities LLC", "RECIPIENTCRDNUMBER": "291361",
            "ASSOCIATEDBDNAME": "None", "ASSOCIATEDBDCRDNUMBER": "None", "STATES_OR_VALUE_LIST": "All States"}]
    rel = [{"ACCESSIONNUMBER": "A1", "FIRSTNAME": "N/A", "LASTNAME": "Acme Capital Management, LLC",
            "RELATIONSHIP_1": "Executive Officer", "RELATIONSHIPCLARIFICATION": "Investment Manager of the Issuer"},
           {"ACCESSIONNUMBER": "A1", "FIRSTNAME": "Pat", "LASTNAME": "Smith", "STREET1": "1 Main St",
            "ZIPCODE": "02110", "CITY": "Boston",
            "RELATIONSHIP_1": "Executive Officer", "RELATIONSHIP_2": "Director"}]
    return make_zip(tmp_path / "2019q1_d.zip", sub, iss, off, rec, rel)


def test_value_parsers():
    assert fd.iso_date("2008-01-02 06:01:00") == "2008-01-02"
    assert fd.iso_date("30-SEP-2026") == "2026-09-30" and fd.iso_date("") == ""
    assert fd.amount("Indefinite") is None and fd.amount("5000000") == 5000000.0 and fd.amount("") is None
    assert fd.crd("None") == "" and fd.crd("0291361") == "291361" and fd.crd("0") == ""


def test_read_quarter(tmp_path):
    q = fd.read_quarter(fund_quarter(tmp_path))
    f = {r["accession"]: r for r in q["filings"]}
    a1 = f["A1"]
    assert a1["cik"] == "123" and a1["issuer"] == "Acme Fund II, LP" and a1["state"] == "MA"
    assert a1["filed"] == "2019-03-29" and a1["kind"] == "new" and a1["is_fund"] == 1
    assert a1["fund_type"] == "Private Equity Fund" and a1["offering_amount"] is None
    assert a1["amount_sold"] == 5000000.0 and a1["investors"] == 12 and a1["min_investment"] == 250000.0
    assert a1["n_recipients"] == 2 and a1["rule"] == "506b"
    assert f["A2"]["filed"] == "2026-09-30" and f["A2"]["is_fund"] == 0
    r = q["recipients"]
    assert (r[0]["rep_crd"], r[0]["bd_crd"], r[0]["states"]) == ("4823320", "291361", "FL;MN")
    assert (r[1]["rep_crd"], r[1]["bd_crd"], r[1]["bd_name"], r[1]["states"]) == ("", "291361",
                                                                                 "Placement Securities LLC", "ALL")
    p = q["people"]
    assert [(x["name"], x["is_entity"]) for x in p] == [("Acme Capital Management, LLC", 1), ("Pat Smith", 0)]
    assert p[1]["roles"] == "Executive Officer;Director"
    assert (p[1]["street"], p[1]["zip"]) == ("1 Main St", "02110")
    assert (a1["street"], a1["zip"]) == ("9 Elm St", "02110-1234")


def test_read_quarter_without_recipients_file(tmp_path):
    z = make_zip(tmp_path / "2008q2_d.zip",
                 [{"ACCESSIONNUMBER": "B1", "FILING_DATE": "2008-06-02 06:01:00", "SUBMISSIONTYPE": "D"}],
                 [{"ACCESSIONNUMBER": "B1", "IS_PRIMARYISSUER_FLAG": "YES", "CIK": "7", "ENTITYNAME": "X"}],
                 [{"ACCESSIONNUMBER": "B1", "TOTALAMOUNTSOLD": "1"}])
    q = fd.read_quarter(z)
    assert q["recipients"] == [] and q["filings"][0]["n_recipients"] == 0


def filing(acc, filed, kind, amount_sold, prev="", cik="1", sale="2019-01-01", investors=None):
    return {"accession": acc, "filed": filed, "kind": kind, "prev": prev, "cik": cik, "sale_date": sale,
            "amount_sold": amount_sold, "investors": investors}


def test_chain_follows_amendments_and_falls_back_to_cik():
    fs = [filing("A1", "2019-02-01", "new", 1e6),
          filing("A2", "2020-02-01", "amendment", 3e6, prev="A1"),
          filing("A3", "2021-02-01", "amendment", 4e6, prev="A2"),   # prev points at an amendment
          filing("A4", "2022-02-01", "amendment", 4.5e6, prev="ZZ"),  # prev unknown: same CIK + sale date
          filing("B1", "2020-05-01", "new", 2e6, cik="2"),
          filing("C1", "2021-05-01", "amendment", 7e6, prev="QQ", cik="3")]  # nothing to attach to: own offering
    ids = fd.chain(fs)
    assert ids == {"A1": "A1", "A2": "A1", "A3": "A1", "A4": "A1", "B1": "B1", "C1": "C1"}


def test_offerings_and_yearly_raises():
    fs = [dict(filing("A1", "2019-02-01", "new", 1e6, investors=5), issuer="Acme Fund", is_fund=1),
          dict(filing("A2", "2020-02-01", "amendment", 3e6, prev="A1", investors=9), issuer="Acme Fund", is_fund=1),
          dict(filing("A3", "2020-09-01", "amendment", 2.5e6, prev="A2", investors=9), issuer="Acme Fund",
               is_fund=1),  # restated down: no negative raise
          dict(filing("A4", "2022-02-01", "amendment", 6e6, prev="A3", investors=20), issuer="Acme Fund", is_fund=1)]
    ids = fd.chain(fs)
    offs, years = fd.offerings(fs, ids)
    o = offs[0]
    assert (o["offering_id"], o["first_filed"], o["last_filed"], o["n_filings"]) == ("A1", "2019-02-01",
                                                                                     "2022-02-01", 4)
    assert o["amount_sold"] == 6e6 and o["investors"] == 20
    assert [(y["year"], y["amount_sold_end"], y["raised"], y["new_investors"]) for y in years] == [
        (2019, 1e6, 1e6, 5), (2020, 2.5e6, 1.5e6, 4), (2022, 6e6, 3.5e6, 11)]


def test_ria_matcher():
    m = fd.RiaMatcher([("111", "ACME CAPITAL MANAGEMENT, LLC", "MA"), ("222", "Summit Advisors", "CA"),
                       ("333", "Summit Advisors Inc", "TX"), ("444", "Capital Partners", "NY")])
    assert m.match("Acme Capital Management LLC", "MA") == "111"
    assert m.match("Summit Advisors, Inc.", "TX") == "333"  # two firms share the name: state decides
    assert m.match("Summit Advisors", "FL") == ""            # ambiguous, no state match
    assert m.match("Capital Partners LP", "NY") == ""        # only generic words: never matched
    assert m.match("Acme Fund II, LP", "MA") == ""


def test_people_deduped_per_issuer():
    fil = {"A1": {"cik": "1", "filed": "2019-01-01"}, "A2": {"cik": "1", "filed": "2021-01-01"}}
    ppl = [{"accession": "A1", "name": "Pat Smith", "is_entity": 0, "city": "", "state": "MA",
            "roles": "Executive Officer", "clarification": "", "street": "", "zip": ""},
           {"accession": "A2", "name": "PAT SMITH", "is_entity": 0, "city": "Boston", "state": "MA",
            "roles": "Director", "clarification": "CFO", "street": "1 Main St", "zip": "02110"}]
    out = fd.dedupe_people(ppl, fil)
    assert len(out) == 1
    o = out[0]
    assert (o["cik"], o["first_seen"], o["last_seen"], o["roles"], o["city"], o["clarification"], o["filings"], o["street"]) == (
        "1", "2019-01-01", "2021-01-01", "Director;Executive Officer", "Boston", "CFO", 2, "1 Main St")


def test_issuer_ria_prefers_issuer_name_then_manager_entity():
    m = fd.RiaMatcher([("111", "Acme Capital Management LLC", "MA"), ("222", "Bolt Advisors LLC", "NY")])
    offs = [{"cik": "1", "issuer": "Acme Capital Management, LLC", "state": "MA", "last_filed": "2020-01-01"},
            {"cik": "2", "issuer": "Bolt Fund I LP", "state": "NY", "last_filed": "2020-01-01"},
            {"cik": "3", "issuer": "Nobody Fund LP", "state": "TX", "last_filed": "2020-01-01"}]
    people = [{"cik": "2", "name": "Bolt Advisors, LLC", "is_entity": 1, "state": "NY"},
              {"cik": "2", "name": "Bolt Fund I GP LLC", "is_entity": 1, "state": "NY"}]
    rows = {r["cik"]: r for r in fd.issuer_ria(offs, people, m)}
    assert (rows["1"]["ria_crd"], rows["1"]["match_how"]) == ("111", "issuer_name")
    assert (rows["2"]["ria_crd"], rows["2"]["match_how"], rows["2"]["matched_name"]) == (
        "222", "related_entity", "Bolt Advisors, LLC")
    assert "3" not in rows


def test_stats_helpers():
    offs = [{"offering_id": "A", "first_filed": "2023-02-01", "is_fund": "1", "fund_type": "Hedge Fund",
             "industry": "Pooled Investment Fund", "sales_comm": "10000", "amount_sold": "200000"},
            {"offering_id": "B", "first_filed": "2024-02-01", "is_fund": "0", "fund_type": "",
             "industry": "Oil and Gas", "sales_comm": "", "amount_sold": "0"}]
    years = [{"offering_id": "A", "year": "2023", "raised": "100000", "is_fund": "1"},
             {"offering_id": "A", "year": "2024", "raised": "60000000000", "is_fund": "1"},  # typo-sized: dropped
             {"offering_id": "B", "year": "2024", "raised": "2000", "is_fund": "0"}]
    rec = [{"offering_id": "A", "filed": "2023-02-01", "bd_crd": "9", "bd_name": "Placement LLC", "cik": "1",
            "rep_crd": "5"},
           {"offering_id": "A", "filed": "2024-02-01", "bd_crd": "9", "bd_name": "Placement LLC", "cik": "1",
            "rep_crd": ""}]
    m = fd.market_by_year(offs, years, {"A"})
    assert m["2023"] == {"new_offerings": 1, "new_funds": 1, "raised_bn": 0.0001, "fund_raised_bn": 0.0001,
                         "raised_via_bd_bn": 0.0001}
    assert m["2024"]["raised_bn"] == 0.0 and m["2024"]["new_offerings"] == 1
    assert fd.channel_share(offs, {"A"}, "2023") == {"Hedge Fund": {"offerings": 1, "via_bd": 1, "share": 1.0},
                                                    "Oil and Gas": {"offerings": 1, "via_bd": 0, "share": 0.0}}
    assert fd.top_bds(rec, "2023", 5) == [{"bd_crd": "9", "bd_name": "Placement LLC", "offerings": 1, "issuers": 1}]
    assert fd.commission_rate(offs, {"A"}, "2023") == {"median": 0.05, "n": 1}
