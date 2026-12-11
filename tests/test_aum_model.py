import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import aum_model as am
import iapd as lm


def ym(y, m):
    return y * 12 + m - 1


def test_read_rows_new_and_old_form():
    head = ["Organization CRD#", "Primary Business Name", "Main Office State", "Latest ADV Filing Date", "5F(2)(a)",
            "5F(2)(c)", "5F(2)(f)", "5D(a)(1)", "5D(a)(3)", "5D(b)(1)", "5D(b)(3)", "5D(f)(1)", "5D(f)(3)", "5D(1)(a)"]
    new = {"Organization CRD#": "100", "Primary Business Name": "ACME WEALTH", "Main Office State": "TX",
           "Latest ADV Filing Date": "03/20/2026", "5F(2)(a)": "  150,000,000.00", "5F(2)(c)": " 200,000,000.00",
           "5F(2)(f)": "1,000", "5D(a)(1)": "300", "5D(a)(3)": "100,000,000", "5D(b)(1)": "50",
           "5D(b)(3)": "60,000,000", "5D(f)(1)": "2", "5D(f)(3)": "40,000,000"}
    old = {"Organization CRD#": "200", "Primary Business Name": "OLD CO", "Latest ADV Filing Date": "2014-02-06 00:00:00",
           "5F(2)(c)": "5000000", "5F(2)(f)": "", "5D(1)(a)": "51-75 percent"}
    zero = {"Organization CRD#": "300", "5F(2)(c)": "0"}
    out = am.read_rows(lm._Rows(head, [new, old, zero]))
    a = out["100"]
    assert a["name"] == "ACME WEALTH" and a["state"] == "TX" and a["filed"] == "2026-03-20"
    assert a["aum"] == 200.0 and a["accounts"] == 1000 and a["clients"] == 352
    assert a["indiv_share"] == 0.8 and a["fund_share"] == 0.2 and a["disc_share"] == 0.75
    b = out["200"]
    assert b["filed"] == "2014-02-06" and b["aum"] == 5.0 and b["accounts"] is None and b["clients"] is None
    assert b["indiv_share"] is None
    assert out["300"]["aum"] == 0.0


def test_as_of_month_is_quarter_end_30_days_before_filing():
    assert am.as_of_month("2026-03-20") == ym(2025, 12)
    assert am.as_of_month("2026-04-02") == ym(2025, 12)
    assert am.as_of_month("2026-05-15") == ym(2026, 3)
    assert am.as_of_month("2026-01-31") == ym(2025, 12)
    assert am.as_of_month("2026-01-15") == ym(2025, 9)


def test_reports_collapse_unchanged_snapshots():
    def snap(aum, filed):
        return {"aum": aum, "filed": filed, "accounts": 10, "name": "X"}
    snaps = {ym(2024, 1): snap(100.0, "2023-03-01"), ym(2024, 4): snap(110.0, "2024-03-15"),
             ym(2024, 7): snap(110.0, "2024-06-01"),  # other-than-annual amendment: same AUM, not a new report
             ym(2025, 4): snap(120.0, "2025-03-28"), ym(2025, 7): snap(120.0, "")}
    reps = am.reports(snaps)
    assert [(r["as_of"], r["aum"]) for r in reps] == [(ym(2022, 12), 100.0), (ym(2023, 12), 110.0),
                                                       (ym(2024, 12), 120.0)]
    # no filing date: quarter-end at least 30 days before the file month
    reps = am.reports({ym(2024, 4): {"aum": 5.0, "filed": ""}})
    assert reps[0]["as_of"] == ym(2023, 12)


def test_growth_compounds_months_after_start():
    r = {ym(2025, 1): 0.10, ym(2025, 2): -0.10, ym(2025, 3): 0.05}
    assert math.isclose(am.growth(r, ym(2024, 12), ym(2025, 2)), 1.1 * 0.9)
    assert math.isclose(am.growth(r, ym(2025, 1), ym(2025, 3)), 0.9 * 1.05)
    assert am.growth(r, ym(2025, 2), ym(2025, 6)) is None  # benchmark doesn't reach the end month


def test_pairs_organic_growth_net_of_market():
    bench = {"stock": {m: 0.0 for m in range(ym(2023, 1), ym(2026, 1))},
             "bond": {m: 0.0 for m in range(ym(2023, 1), ym(2026, 1))}}
    bench["stock"][ym(2024, 6)] = 0.20  # x 0.55 -> +11%
    reps = [{"as_of": ym(2023, 12), "aum": 100.0, "accounts": 100, "clients": 50},
            {"as_of": ym(2024, 12), "aum": 122.1, "accounts": 110, "clients": 55},
            {"as_of": ym(2025, 2), "aum": 120.0, "accounts": 110, "clients": 55}]  # 2-month gap: skipped
    ps = am.pairs(reps, bench)
    assert len(ps) == 1
    p = ps[0]
    assert math.isclose(p["market"], 1.11)
    assert math.isclose(p["organic_pct"], 122.1 / 111 - 1)
    assert math.isclose(p["organic_m"], 122.1 - 111)
    assert math.isclose(p["account_growth"], 0.10)


def test_parse_french_and_fred():
    french = ("This file was created...\n\n,Mkt-RF,SMB,HML,RF\n202501,  2.00,  0.1,  0.2,  0.50\n"
              "202502, -1.00, 0, 0, 0.50\n\n Annual Factors: January-December \n,Mkt-RF,SMB,HML,RF\n"
              "2025,  10.00, 1, 1, 4.00\n")
    assert am.parse_french(french) == {ym(2025, 1): 0.025, ym(2025, 2): -0.005}
    assert am.parse_french_rf(french) == {ym(2025, 1): 0.005, ym(2025, 2): 0.005}
    fred = ("observation_date,X\n2024-12-30,100\n2024-12-31,100\n2025-01-15,103\n2025-01-31,110\n"
            "2025-02-03,.\n2025-02-28,99\n2025-03-05,101\n")
    lv = am.parse_fred(fred)
    assert lv == {ym(2024, 12): 100.0, ym(2025, 1): 110.0, ym(2025, 2): 99.0, ym(2025, 3): 101.0}
    rets = am.monthly_returns(lv)
    assert math.isclose(rets[ym(2025, 1)], 0.10) and math.isclose(rets[ym(2025, 2)], -0.10)


def test_benchmark_extends_stock_with_sp500_price():
    french = {ym(2025, 1): 0.02}
    sp = {ym(2025, 1): 0.05, ym(2025, 2): 0.01}
    bond = {ym(2025, 1): 0.01, ym(2025, 2): 0.0, ym(2025, 3): 0.0}
    sp[ym(2025, 3)] = 0.02
    b = am.benchmark(french, sp, bond, {ym(2025, 1): 0.004}, through=ym(2025, 3))
    assert b["stock"][ym(2025, 1)] == 0.02
    assert math.isclose(b["stock"][ym(2025, 2)], 0.01 + am.DIV_MONTHLY)
    assert math.isclose(b["mix"][ym(2025, 2)], am.STOCK_W * (0.01 + am.DIV_MONTHLY) + (1 - am.STOCK_W) * 0.004)
    assert b["last"] == ym(2025, 2)  # March is the current, partial month


def test_backtest_model_beats_carry_forward_on_synthetic_flows():
    import random
    rnd = random.Random(0)
    months = range(ym(2014, 1), ym(2027, 1))
    bench = {"stock": {m: rnd.gauss(0.008, 0.04) for m in months}, "bond": {m: rnd.gauss(0.003, 0.01) for m in months}}
    firms = {}
    for i in range(400):
        flow = rnd.choice([-0.05, 0.0, 0.10, 0.20])  # persistent organic growth per firm
        aum, reps = 50.0 + i, []
        for y in range(2015, 2026):
            a0, a1 = ym(y - 1, 12), ym(y, 12)
            aum *= am.growth(bench["stock"], a0, a1) ** 0.6 * am.growth(bench["bond"], a0, a1) ** 0.4 * (1 + flow)
            reps.append({"as_of": a1, "aum": aum, "accounts": 100, "clients": 50, "indiv_share": 0.9,
                         "fund_share": 0.0, "disc_share": 0.9})
        firms[str(i)] = reps
    rows = am.feature_rows(firms, bench)
    res = am.backtest(rows, 2025)
    assert res["n"] == 400
    assert res["model"]["mdape"] < res["market"]["mdape"] < res["carry"]["mdape"]


def test_bond_returns_from_yield_levels():
    y = {ym(2025, 1): 4.0, ym(2025, 2): 3.0, ym(2025, 4): 3.5}
    r = am.bond_returns(y)
    assert math.isclose(r[ym(2025, 2)], 0.04 / 12 + am.BOND_DURATION * 0.01)
    assert ym(2025, 4) not in r  # March missing


def test_read_rows_staff_and_hnw():
    head = ["Organization CRD#", "5F(2)(c)", "5F(2)(f)", "5B(1)", "5D(a)(1)", "5D(b)(1)", "5D(b)(3)"]
    row = {"Organization CRD#": "100", "5F(2)(c)": "200,000,000", "5F(2)(f)": "400", "5B(1)": "4",
           "5D(a)(1)": "150", "5D(b)(1)": "50", "5D(b)(3)": "120,000,000"}
    a = am.read_rows(lm._Rows(head, [row]))["100"]
    assert a["advisors"] == 4 and a["hnw_clients"] == 50 and a["hnw_share"] == 0.6


def test_ratios_and_blanks():
    rec = {"aum": 200.0, "advisors": 4, "clients": 200, "accounts": 400, "hnw_clients": 50, "hnw_share": 0.6}
    r = am.ratios(rec)
    assert r == {"aum_per_advisor_m": 50.0, "clients_per_advisor": 50.0, "avg_account_k": 500.0,
                 "hnw_client_share": 0.25, "hnw_aum_share": 0.6}
    r = am.ratios({"aum": 10.0, "advisors": 0, "clients": None, "accounts": 0})
    assert r == {"aum_per_advisor_m": "", "clients_per_advisor": "", "avg_account_k": "",
                 "hnw_client_share": "", "hnw_aum_share": ""}


def test_peer_percentiles_within_year_and_band():
    def row(crd, start_aum, org, end_y=2025, gap=12):
        start = {"aum": start_aum, "as_of": ym(end_y, 12) - gap}
        end = {"aum": start_aum, "as_of": ym(end_y, 12)}
        return {"crd": crd, "pair": {"start": start, "end": end, "gap_m": gap, "organic_pct": org}}
    rows = [row("a", 50, -0.1), row("b", 60, 0.0), row("c", 70, 0.1), row("d", 80, 0.2),  # <$100M, 2025
            row("e", 500, 0.5),  # other band: alone
            row("f", 50, 0.9, end_y=2024),  # other year
            row("g", 50, 0.3, gap=30)]  # not annual: no percentile
    p = {k[0]: v for k, v in am.peer_percentiles(rows, min_peers=2).items()}
    assert p["a"] == (0.0, 4) and p["d"] == (1.0, 4) and round(p["b"][0], 4) == 0.3333
    assert p["e"] == ("", 1) and p["f"] == ("", 1)
    assert "g" not in p
    assert (("a", ym(2025, 12)) in am.peer_percentiles(rows, min_peers=2))
