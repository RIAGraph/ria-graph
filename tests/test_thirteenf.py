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


def test_top_holdings_group_by_cusip_and_use_tickers():
    # two Vanguard funds share an issuer name; they are separate holdings, named by ticker when known
    pos = {("1", "2026-06-30"): [("VANGUARD INDEX FDS", "S&P 500 ETF", "922908363", 500.0, "etf", "Vanguard", 5),
                                 ("VANGUARD INDEX FDS", "GROWTH ETF", "922908736", 300.0, "etf", "Vanguard", 3),
                                 ("NVIDIA CORPORATION", "COM", "67066G104", 400.0, "stock", "", 4)]}
    r = tf.rollup(pos, {"922908363": "VOO"})[0]
    assert r["top_holdings"] == "VOO; NVIDIA CORPORATION COM; VANGUARD INDEX FDS GROWTH ETF"
    assert tf.rollup(pos)[0]["top_holdings"].startswith("VANGUARD INDEX FDS S&P 500 ETF; ")


def test_ticker_map_newest_file_wins(tmp_path):
    import zipfile
    for name, body in [("cnsfails202605a", "SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE\n"
                                           "20260515|111111111|OLD|5|X CORP|1\n20260515|222222222|BBB|5|B|1\n"),
                       ("cnsfails202611b", "SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE\n"
                                           "20261116|111111111|NEW|5|X CORP|1\n20261116|bad|ZZZ|1|Y|1\n"
                                           "20261116|333333333||1|NO SYMBOL|1\n")]:
        with zipfile.ZipFile(tmp_path / f"{name}.zip", "w") as z:
            z.writestr(f"{name}.txt", body)
    assert tf.ticker_map(tmp_path) == {"111111111": "NEW", "222222222": "BBB"}


def test_ftd_links_last_months():
    html = "".join(f'<a href="/files/data/fails-deliver-data/cnsfails2026{m:02d}{h}.zip">' for m in range(1, 12)
                   for h in "ab") + '<a href="/files/data/fails-deliver-data/cnsfails202412a.zip">'
    links = tf.ftd_links(html, months=3)
    assert [lk.rsplit("/", 1)[-1] for lk in links] == ["cnsfails202609a.zip", "cnsfails202609b.zip",
                                                       "cnsfails202610a.zip", "cnsfails202610b.zip",
                                                       "cnsfails202611a.zip", "cnsfails202611b.zip"]


def test_position_changes_vs_previous_quarter():
    prev = [("APPLE INC", "COM", "c1", 400.0, "stock", "", 10), ("MSFT", "COM", "c2", 300.0, "stock", "", 5),
            ("ISHARES TR", "CORE S&P", "x1", 100.0, "etf", "iShares", 2), ("OLD CO", "COM", "c9", 50.0, "stock", "", 1),
            ("APPLE INC", "COM", "c1", 100.0, "option", "", 1)]
    cur = [("APPLE INC", "COM", "c1", 300.0, "stock", "", 6), ("APPLE INC", "COM", "c1", 300.0, "stock", "", 6),
           ("MSFT", "COM", "c2", 330.0, "stock", "", 5), ("ISHARES TR", "CORE S&P", "x1", 90.0, "etf", "iShares", 1),
           ("NEW CO", "COM", "c5", 70.0, "stock", "", 7)]
    rows = {(r["cusip"], r["kind"]): r for r in tf.position_changes(cur, prev, {"c1": "AAPL"})}
    a = rows[("c1", "stock")]  # two lines for the same CUSIP add up
    assert (a["ticker"], a["value"], a["shares"], a["prev_value"], a["prev_shares"], a["status"]) == \
        ("AAPL", 600, 12, 400, 10, "increased")
    assert rows[("c2", "stock")]["status"] == "unchanged"  # same shares, price moved
    assert rows[("x1", "etf")]["status"] == "decreased"
    assert rows[("c5", "stock")]["status"] == "new" and rows[("c5", "stock")]["prev_value"] == ""
    gone = rows[("c9", "stock")]
    assert (gone["status"], gone["value"], gone["shares"], gone["prev_value"], gone["issuer"]) == \
        ("closed", 0, 0, 50, "OLD CO")
    assert rows[("c1", "option")]["status"] == "closed"  # options are kept apart from the stock
    assert [r["status"] for r in tf.position_changes(cur[:1], None)] == ["new"]
