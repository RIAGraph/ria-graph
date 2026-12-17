import csv
import gzip
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import form_crs as fc

SEC_FEED = """<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDFirmSECReport GenOn="2026-12-04"><Firms>
<Firm><Info FirmCrdNb="1" BusNm="RETAIL ONE"/><Rgstn FirmType="Registered" St="ACTIVE"/>
 <FormInfo><Part1A><Item5D Q5DA1="51" Q5DA3="15567619" Q5DB1="49"/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="2" BusNm="FUNDS ONLY"/><Rgstn FirmType="Registered" St="ACTIVE"/>
 <FormInfo><Part1A><Item5D Q5DF1="4" Q5DF3="20969058"/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="3" BusNm="AN ERA"/><Rgstn FirmType="ERA" St="ACTIVE"/>
 <FormInfo><Part1A><Item5D/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="4" BusNm="NO 5D"/><Rgstn FirmType="Registered" St="ACTIVE"/>
 <FormInfo><Part1A><Item5D/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="5" BusNm="HNW ONLY"/><Rgstn FirmType="Registered" St="ACTIVE"/>
 <FormInfo><Part1A><Item5D Q5DA1="0" Q5DB1="12"/></Part1A></FormInfo></Firm>
</Firms></IAPDFirmSECReport>
"""

STATE_FEED = """<?xml version="1.0" encoding="ISO-8859-1"?>
<IAPDFirmStateReport GenOn="2026-12-04"><Firms>
<Firm><Info FirmCrdNb="10" BusNm="STATE ONE"/>
 <StateRgstn><Rgltrs><Rgltr Cd="VA" St="APPROVED" Dt="2023-01-03"/></Rgltrs></StateRgstn>
 <FormInfo><Part1A><Item5D Q5DA1="1" Q5DA2="Fewer than 5 clients" Q5DB1="0"/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="11" BusNm="STATE INSTITUTIONAL"/>
 <StateRgstn><Rgltrs><Rgltr Cd="TX" St="APPROVED" Dt="2023-01-03"/></Rgltrs></StateRgstn>
 <FormInfo><Part1A><Item5D Q5DA1="0" Q5DB1="0" Q5DD1="3"/></Part1A></FormInfo></Firm>
<Firm><Info FirmCrdNb="12" BusNm="STATE ERA ONLY"/>
 <StateRgstn><Rgltrs/></StateRgstn><ERA><Rgltrs><Rgltr Cd="CA" St="APPROVED"/></Rgltrs></ERA>
 <FormInfo><Part1A><Item5D/></Part1A></FormInfo></Firm>
</Firms></IAPDFirmStateReport>
"""


def _feeds(tmp_path):
    d = tmp_path / "raw" / "2026-12-04"
    d.mkdir(parents=True)
    sec, st = d / "iapd_firms_sec__IA_FIRM_SEC_Feed_12_04_2026.xml.gz", d / "iapd_firms_state__x.xml.gz"
    sec.write_bytes(gzip.compress(SEC_FEED.encode("latin-1")))
    st.write_bytes(gzip.compress(STATE_FEED.encode("latin-1")))
    return [sec, st]


def test_targets_are_registered_firms_with_individual_clients(tmp_path):
    t = fc.targets(_feeds(tmp_path))
    # 1 retail, 4 unknown (fetched anyway), 5 HNW individuals, 10 state retail; no ERAs, no institution-only firms
    assert t == {"1": "sec", "4": "sec", "5": "sec", "10": "state"}


class FakeResp:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(status_by_crd):
    def opener(req, timeout=None):
        crd = req.full_url.rsplit("_", 1)[1].split(".")[0]
        assert req.headers["User-agent"] == "test-agent"
        st = status_by_crd[crd]
        if isinstance(st, int):
            raise urllib.error.HTTPError(req.full_url, st, "x", {}, None)
        return FakeResp(st)
    return opener


class NoWait:
    def wait(self):
        pass


def test_fetch_one_saves_text_and_marks_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(fc, "pdf_text", lambda data: data.decode() + "\n")
    opener = _opener({"1": b"Client Relationship Summary", "2": 403, "3": 404})
    st = fc.Store(tmp_path)
    assert fc.fetch_one("1", st, "test-agent", NoWait(), opener=opener) == "ok"
    assert fc.fetch_one("2", st, "test-agent", NoWait(), opener=opener) == "none"
    assert fc.fetch_one("3", st, "test-agent", NoWait(), opener=opener) == "none"
    assert gzip.open(tmp_path / "1.txt.gz", "rt").read() == "Client Relationship Summary\n"
    assert not (tmp_path / "2.txt.gz").exists()
    # resumable: a new store reads back what is done and skips it
    st2 = fc.Store(tmp_path)
    assert st2.done == {"1": "ok", "2": "none", "3": "none"}
    assert fc.fetch_one("2", st2, "test-agent", NoWait(), opener=_opener({})) == "skip"


def test_fetch_one_retries_then_reports_error(tmp_path, monkeypatch):
    monkeypatch.setattr(fc.time, "sleep", lambda s: None)
    st = fc.Store(tmp_path)
    assert fc.fetch_one("7", st, "test-agent", NoWait(), opener=_opener({"7": 500}), tries=2) == "error"
    assert "7" not in fc.Store(tmp_path).done  # errors are retried on the next run


def _read(path):
    with gzip.open(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


DUAL = """
                   ACME SECURITIES
                   Client Relationship Summary
                   June 30, 2026
Acme Securities, Inc. is registered with the Securities and Exchange Commission as both a broker-dealer and an
investment adviser. Brokerage and investment advisory services and fees differ.
What investment services and advice can you provide me?
We offer brokerage services and portfolio management through our wrap fee program, and financial planning.
We also offer access to third-party managers. Our wrap program requires a minimum account size of $25,000; some
strategies require $250,000. We do not require a minimum for brokerage accounts.
What fees will I pay?
Brokerage: you pay a commission on each trade. Advisory: an asset-based fee, a percentage of the assets in your
account. Financial plans are charged a fixed fee or an hourly rate. We have a minimum annual fee of $1,500.
What are your legal obligations to me? How else does your firm make money and what conflicts of interest do you have?
Proprietary Products: we earn more when you buy funds managed by our affiliates. Revenue Sharing: some fund
companies pay us. Third-Party Payments: we receive 12b-1 fees. Principal Trading: we may buy bonds from you and
sell them from our own inventory, earning a mark-up.
Do you or your financial professionals have legal or disciplinary history?
Yes. Visit Investor.gov/CRS for a free and simple search tool.
As a financial professional, do you have any disciplinary history? For what type of conduct?
"""

RIA = """
Smith Wealth LLC                                                    Form CRS - Client Relationship Summary
                                                                    Updated: March 2026
Smith Wealth LLC is registered with the Securities and Exchange Commission as an investment adviser.
What investment            We provide discretionary portfolio management and financial planning to retail
services and advice        investors. We have no minimum account size.
can you provide me?
What fees will I pay?      We charge an annual asset-based fee. We do not charge commissions or performance-based
                           fees. We do not receive any wrap fee compensation.
How else does your firm    We do not engage in principal trading. We do not receive revenue sharing or 12b-1 fees.
make money?                Our representatives are insurance agents and earn commissions on insurance products.
Do your                    No. We do not have any legal or disciplinary items to report.
financial                  Visit Investor.gov/CRS for a free and simple search tool.
professionals have legal or
disciplinary
history?                   As a financial professional, do you have any disciplinary history? For what type of conduct?
"""


def test_parse_dual_registrant():
    r = fc.parse(DUAL)
    assert r["doc_date"] == "2026-06-30"
    assert r["dual_registrant"] is True
    assert r["services"] == "brokerage; financial planning; portfolio management; third-party managers; wrap program"
    assert r["account_minimum"] == 25000 and r["no_minimum"] is True
    assert (r["fee_asset_based"], r["fee_hourly"], r["fee_fixed"], r["fee_commissions"], r["fee_wrap"],
            r["fee_performance"]) == (True, True, True, True, True, False)
    assert (r["conflict_proprietary"], r["conflict_revenue_sharing"], r["conflict_third_party_payments"],
            r["conflict_principal_trading"]) == (True, True, True, True)
    assert r["disciplinary_history"] is True


def test_parse_ria_with_negations_and_side_headings():
    r = fc.parse(RIA)
    assert r["doc_date"] == "2026-03"
    assert r["dual_registrant"] is False
    assert r["services"] == "financial planning; portfolio management"
    assert r["account_minimum"] == 0 and r["no_minimum"] is True
    # commissions in the conflicts section are the reps' insurance pay, not a fee the client pays the firm
    assert (r["fee_asset_based"], r["fee_hourly"], r["fee_fixed"], r["fee_commissions"], r["fee_wrap"],
            r["fee_performance"]) == (True, False, False, False, False, False)
    assert (r["conflict_proprietary"], r["conflict_revenue_sharing"], r["conflict_third_party_payments"],
            r["conflict_principal_trading"]) == (False, False, False, False)
    assert r["disciplinary_history"] is False


def test_disciplinary_answers():
    q = "Do you or your financial professionals have legal or disciplinary history? "
    assert fc.disciplinary(q + "No for our firm. Yes for our financial professionals. Visit Investor.gov") == "Yes"
    assert fc.disciplinary(q + "We do not, as noted in our Form ADV Part 1.") == "No"
    assert fc.disciplinary(q + "Response: Yes, the Firm and certain individuals have events.") == "Yes"
    assert fc.disciplinary(q + "\n\n NO\n") == "No"
    assert fc.disciplinary("Item 4: Do you ... have legal or Disciplinary history? Yes\nSowell does not have any") == "Yes"
    assert fc.disciplinary("Nothing about it here.") == ""


def test_doc_dates():
    assert fc.doc_date("Client Relationship Summary as of August 15, 2026\nblah") == "2026-08-15"
    assert fc.doc_date("Form CRS\n09/29/2026\n") == "2026-09-29"
    assert fc.doc_date("Effective: Sept. 1, 2025") == "2025-09-01"
    assert fc.doc_date("Founded 1999. No date") == ""


def test_build_writes_rows_for_ok_firms(tmp_path):
    raw = tmp_path / "raw"
    st = fc.Store(raw)
    (raw / "1.txt.gz").write_bytes(gzip.compress(DUAL.encode()))
    st.mark("1", "ok")
    st.mark("2", "none")
    out = fc.build(raw, tmp_path / "out")
    rows = _read(out)
    assert [r["crd"] for r in rows] == ["1"]
    assert rows[0]["crs_url"] == "https://reports.adviserinfo.sec.gov/crs/crs_1.pdf"
    assert rows[0]["disciplinary_history"] == "true" and rows[0]["fee_wrap"] == "true"
    assert rows[0]["fetched"]


def test_disciplinary_affirmative_statement_and_toc():
    assert fc.disciplinary("Disciplinary History - NTSI and its financial professionals have legal or disciplinary "
                           "history. The most recent information may be found on BrokerCheck.") == "Yes"
    assert fc.disciplinary("Do you have legal or disciplinary history? We have no legal or disciplinary events.") == "No"


def test_section_skips_table_of_contents():
    flat = ("Contents: What investment services and advice can you provide me? What fees will I pay? "
            "What investment services and advice can you provide me? We offer financial planning. What fees will I pay?")
    assert fc._section(flat, fc.H_SERVICES, fc.H_FEES).strip() == "We offer financial planning."


def test_negated_yes_phrase_and_generic_dual_sentence():
    assert fc.disciplinary("Do You Have Legal Or Disciplinary History? Neither us, nor our investment adviser "
                           "representatives have a legal or disciplinary history to report.") == "No"
    r = fc.parse("It is important to understand the differences between services and fees of an investment advisor "
                 "and a broker-dealer. We charge an asset\u2010based fee.")
    assert r["dual_registrant"] is False and r["fee_asset_based"] is True


def test_commissions_paid_to_custodian_are_not_firm_commissions():
    r = fc.parse("What fees will I pay? We charge 1% of assets. Custodians charge brokerage commissions on trades. "
                 "What are your legal obligations to me? We sell non-proprietary funds.")
    assert r["fee_commissions"] is False and r["fee_asset_based"] is True and r["conflict_proprietary"] is False


def test_minimum_recommendation_after_no_minimum_and_adviser_only_commissions():
    r = fc.parse("We are registered with the SEC as an investment adviser. What investment services and advice can you "
                 "provide me? We provide advisory accounts rather than brokerage accounts. We do not require any account "
                 "minimum, however, we generally recommend $100,000. What fees will I pay? You pay 1% a year. You also "
                 "pay brokerage commissions to the broker-dealer that executes trades.")
    assert r["account_minimum"] == 0 and r["no_minimum"] is True
    assert r["services"] == "" and r["fee_commissions"] is False


def test_more_disciplinary_and_minimum_forms():
    q = "Do you or your financial professionals have legal or disciplinary history? "
    assert fc.disciplinary(q + "We do not have any legal or disciplinary history, but some financial professionals "
                               "do have required disclosures.") == "Yes"
    assert fc.disciplinary(q + "We do not have legal and disciplinary events.") == "No"
    assert fc.disciplinary(q + "CPS does not have any financial professionals who have a legal or disciplinary "
                               "history.") == "No"
    assert fc.account_minimum("Sleeved accounts have a $20,000 minimum for the combined value.") == (20000, False)
    assert fc.account_minimum("There is a $500 minimum fee per quarter.")[0] is None


def test_disciplinary_checkboxes():
    q = "Do you or your financial professionals have legal or disciplinary history? Disciplinary History "
    assert fc.disciplinary(q + "Yes \u2610 No \u2612 Visit Investor.gov/CRS") == "No"
    assert fc.disciplinary(q + "Yes \u2612 No \u2610 Visit Investor.gov/CRS") == "Yes"


def test_disciplinary_with_split_side_heading():
    text = ("Do your financia l professionals have\nlegal or\n\n   Item 4. No. Visit Investor.gov/CRS for a free and "
            "simple search tool to research us.")
    assert fc.disciplinary(text) == "No"


def test_proprietary_affiliate_wording():
    r = fc.parse("We make available products sponsored, managed, distributed, or provided by companies that are "
                 "affiliates of Bank Corp. There are a limited number of products in which we or our affiliates have "
                 "an interest.")
    assert r["conflict_proprietary"] is True


def test_disciplinary_nor_without_yes_or_no():
    assert fc.disciplinary("Do you or your financial professionals have legal or disciplinary history? Morris & Wells "
                           "nor any of its individual professionals have been involved in any legal or disciplinary "
                           "events that are material.") == "No"
