import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import thirteenf as tf


def test_classify():
    assert tf.classify("ISHARES TR", "CORE S&P 500 ETF", "SH", "") == ("etf", "iShares")
    assert tf.classify("SELECT SECTOR SPDR TR", "TECHNOLOGY", "SH", "") == ("etf", "SPDR")
    assert tf.classify("VANGUARD INDEX FDS", "TOTAL STK MKT", "SH", "") == ("etf", "Vanguard")
    assert tf.classify("AMERICAN CENTY ETF TR", "AVANTIS US EQTY", "SH", "") == ("etf", "Avantis")
    assert tf.classify("SOME ODD TRUST", "ETF SHS", "SH", "") == ("etf", "other")
    assert tf.classify("APPLE INC", "COM", "SH", "") == ("stock", "")
    assert tf.classify("APPLE INC", "COM", "SH", "Put") == ("option", "")
    assert tf.classify("TESLA INC", "NOTE 2.000% 5/1", "PRN", "") == ("bond", "")


def test_value_dollars_by_filing_date():
    assert tf.dollars("1500", "15-NOV-2022") == 1_500_000.0  # thousands before 2023
    assert tf.dollars("1500", "14-FEB-2023") == 1500.0


def test_pick_filings_latest_original_per_cik_period():
    subs = [{"ACCESSION_NUMBER": "a1", "CIK": "0001", "PERIODOFREPORT": "30-JUN-2026", "FILING_DATE": "01-AUG-2026",
             "SUBMISSIONTYPE": "13F-HR"},
            {"ACCESSION_NUMBER": "a2", "CIK": "0001", "PERIODOFREPORT": "30-JUN-2026", "FILING_DATE": "10-AUG-2026",
             "SUBMISSIONTYPE": "13F-HR"},
            {"ACCESSION_NUMBER": "a3", "CIK": "0001", "PERIODOFREPORT": "30-JUN-2026", "FILING_DATE": "20-AUG-2026",
             "SUBMISSIONTYPE": "13F-HR/A"},
            {"ACCESSION_NUMBER": "a4", "CIK": "0002", "PERIODOFREPORT": "30-JUN-2026", "FILING_DATE": "01-AUG-2026",
             "SUBMISSIONTYPE": "13F-NT"}]
    covers = {"a1": {"REPORTTYPE": "13F HOLDINGS REPORT"}, "a2": {"REPORTTYPE": "13F HOLDINGS REPORT"},
              "a3": {"REPORTTYPE": "13F HOLDINGS REPORT"}, "a4": {"REPORTTYPE": "13F NOTICE"}}
    assert tf.pick(subs, covers) == {("1", "2026-06-30"): ("a2", "2026-08-10")}


def test_quarter_rollup_and_changes():
    pos = {("1", "2026-03-31"): [("ISHARES TR", "ETF", "x1", 600.0, "etf", "iShares"),
                                 ("APPLE INC", "COM", "c1", 400.0, "stock", "")],
           ("1", "2026-06-30"): [("ISHARES TR", "ETF", "x1", 900.0, "etf", "iShares"),
                                 ("MSFT", "COM", "c2", 300.0, "stock", "")]}
    rows = tf.rollup(pos)
    q2 = [r for r in rows if r["period"] == "2026-06-30"][0]
    assert q2["value_m"] == 0.0012 and q2["positions"] == 2 and q2["etf_share"] == 0.75
    assert q2["new_positions"] == 1 and q2["closed_positions"] == 1 and q2["value_change_pct"] == 0.2
    assert q2["top_families"] == "iShares 75%"
