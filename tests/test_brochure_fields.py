import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import brochure_fields as bf

TEXT = """
Item 12 Brokerage Practices. We recommend that clients establish accounts at Charles Schwab & Co., Inc.
("Schwab"), a FINRA-registered broker-dealer. Some clients custody at Fidelity Institutional Wealth Services.
We use Orion Portfolio Solutions for performance reporting, Redtail CRM and eMoney Advisor for planning.
Risk tolerance is assessed with Riskalyze.
Item 5 Fees. Our annual fee is 1.00% of assets under management. We also offer financial planning for a flat fee
of $2,500 or at an hourly rate of $250. We are a fee-only firm and do not receive commissions.
The minimum account size is $250,000, which may be waived.
We use DPL Financial Partners to access commission-free annuities, and iCapital for alternative investments.
The firm has adopted a succession plan.
"""


def test_custodians():
    assert bf.extract(TEXT)["custodians"] == ["Fidelity", "Schwab"]


def test_fidelity_bond_is_not_fidelity_custodian():
    assert bf.extract("We maintain a fidelity bond as required.")["custodians"] == []


def test_tech():
    assert bf.extract(TEXT)["tech"] == ["Orion", "Redtail", "Riskalyze/Nitrogen", "eMoney"]


def test_orion_alone_needs_context():
    assert bf.extract("The Orion constellation fund.")["tech"] == []


def test_fees():
    f = bf.extract(TEXT)
    assert f["fee_aum"] and f["fee_flat"] and f["fee_hourly"]
    assert f["fee_only"] is True
    assert f["commissions"] is False


def test_commissions_detected():
    f = bf.extract("Our supervised persons receive commissions from the sale of insurance products.")
    assert f["commissions"] is True and f["fee_only"] is False


def test_minimum():
    assert bf.extract(TEXT)["min_account"] == 250000
    assert bf.extract("We generally require a minimum of $1 million in assets.")["min_account"] == 1000000
    assert bf.extract("We have no minimum account size.")["min_account"] == 0
    assert bf.extract("Nothing about it here.")["min_account"] is None


def test_platforms_and_succession():
    f = bf.extract(TEXT)
    assert f["annuity_platforms"] == ["DPL"]
    assert f["alts_platforms"] == ["iCapital"]
    assert f["succession"] is True


def test_switches():
    rows = [
        {"crd": "1", "date": "2019-03-01", "custodians": ["TD Ameritrade"], "tech": ["Redtail"]},
        {"crd": "1", "date": "2021-03-01", "custodians": ["Schwab", "TD Ameritrade"], "tech": ["Redtail"]},
        {"crd": "1", "date": "2022-03-01", "custodians": ["Schwab"], "tech": ["Wealthbox"]},
    ]
    ev = bf.switches(rows)
    assert ev == [
        {"crd": "1", "date": "2021-03-01", "field": "custodians", "added": "Schwab", "dropped": ""},
        {"crd": "1", "date": "2022-03-01", "field": "custodians", "added": "", "dropped": "TD Ameritrade"},
        {"crd": "1", "date": "2022-03-01", "field": "tech", "added": "Wealthbox", "dropped": "Redtail"},
    ]


def test_process_file(tmp_path):
    src = tmp_path / "z.jsonl.gz"
    with gzip.open(src, "wt") as fh:
        fh.write(json.dumps({"crd": "9", "brochure_id": "1", "version": "1", "date": "2020-01-02",
                             "file": "9_1_1_20200102.pdf", "firm_name": "X", "text": TEXT}) + "\n")
    rows = bf.process_file(src)
    assert rows[0]["crd"] == "9" and rows[0]["custodians"] == ["Fidelity", "Schwab"] and "text" not in rows[0]


def test_trading_and_custodian_commissions_do_not_count():
    for t in ["All participating accounts will receive the average price and pay the average commission.",
              "Fidelity is compensated by account holders through commissions or other transaction-related fees.",
              "However, the Advisor shall not receive any portion of these commissions, fees, and costs.",
              "In addition to trading commissions, other costs with short selling include borrowing."]:
        assert bf.extract(t)["commissions"] is False, t


def test_real_commission_sentences_count():
    for t in ["Mr. Gammon is also a licensed insurance professional and may receive commissions for the "
              "implementation of insurance products on the sale of annuities.",
              "Clients should be aware that the practice of accepting commissions for the sale of securities "
              "presents a conflict.",
              "They may sell products through SSN and receive separate and standard commissions on the sale of "
              "those products."]:
        assert bf.extract(t)["commissions"] is True, t


def test_minimum_fee_is_not_account_minimum():
    for t in ["Minimum Advisory Fee $480/year.", "A minimum fee of $55 annually applies.",
              "We charge a minimum fee in the amount of $500 per month.",
              "There is no minimum account size; however, the minimum deposit is $10."]:
        assert bf.extract(t)["min_account"] in (None, 0), t
    assert bf.extract("Accounts require a minimum investment of $100,000.")["min_account"] == 100000


def test_minimum_with_pdf_split_number():
    assert bf.extract("The Firm typically accepts a minimum investment of $1,000, 000 but may accept less.")[
        "min_account"] == 1000000
