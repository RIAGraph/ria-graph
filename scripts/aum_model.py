"""AUM nowcast and organic growth for SEC-registered RIAs.

Inputs (all free):
  - SEC quarterly registered-RIA files in data/raw/sec_ria_history/ (`iapd.py firm-history` downloads them):
    AUM 5F(2)(c), accounts 5F(2)(f), discretionary 5F(2)(a), clients 5D(x)(1), AUM by client type 5D(x)(3).
  - Monthly US stock market total return (Ken French data library, Mkt-RF + RF), extended past its last month with
    the FRED SP500 price change plus DIV_MONTHLY; monthly bond return from the FRED 5-year Treasury yield (DGS5):
    last month's yield / 12 minus BOND_DURATION x the yield change. FRED only serves 3 years of the ICE bond
    total return indexes, so a yield-based return is used. Saved in data/raw/market/.

A "report" is a new AUM figure in the SEC files. Its as-of date isn't published; it's taken as the last calendar
quarter-end at least 30 days before the Latest ADV Filing Date (a March filing -> Dec 31).
Organic growth of a report pair = end AUM / (start AUM x benchmark growth) - 1, benchmark = 55% stocks / 45% T-bills
(STOCK_W). It includes acquisitions.
The nowcast rolls the last report forward with the market and a learned organic rate (HistGradientBoosting),
kept because it beats carry-forward and market-only roll in the 2024/2025 backtests (see summary.json).

Subcommands
  fetch                       download new SEC quarterly files (needs SEC_UA) and market data
  build --out data/aum/<date> [--rebuild]   reports, growth, nowcast, industry tables + summary.json
"""
import argparse
import collections
import csv
import gzip
import json
import math
import statistics
import sys
import urllib.request
import zipfile
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import iapd as lm  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SEC_DIR = lm.FIRM_HIST_CACHE.parent
AUM_CACHE = SEC_DIR / "aum_history.json.gz"
MARKET_DIR = ROOT / "data" / "raw" / "market"
FRENCH_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/F-F_Research_Data_Factors_CSV.zip"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}&cosd=2013-01-01"
FRED_SERIES = {"sp500": "SP500", "bond": "DGS5"}
BOND_DURATION = 4.5  # years, a 5-year Treasury
DIV_MONTHLY = 0.0011  # ~1.3%/yr S&P dividend yield, added to the price return where French data has ended
# Benchmark = 55% US stocks + 45% T-bills: the mix that fits how reported RIA AUM moves (median regression on
# 2014-2025 annual pairs: 0.54-0.58 on stocks for all firms, individual-client firms and <$100M firms; ~0 on bonds).
STOCK_W = 0.55
MIN_GAP, MAX_GAP = 6, 24  # months between reports for a pair
MIN_AUM = 1.0  # $M; smaller firms report no meaningful AUM
TRAIN_CLIP = math.log(5)  # pairs with AUM x5 or /5 are data errors or mergers: kept in stats, left out of training
FEATURES = ["gap_m", "stock_ann", "bond_ann", "log_aum", "prior_organic", "prior2_organic", "prior_account_growth",
            "prior_client_growth", "indiv_share", "fund_share", "disc_share", "log_accounts", "log_aum_per_account"]
SIZE_BANDS = [(0, 100, "<$100M"), (100, 1000, "$100M-1B"), (1000, 10000, "$1B-10B"), (10000, math.inf, "$10B+")]
LETTERS = "abcdefghijklmn"


def size_band(aum):
    return next(lbl for lo, hi, lbl in SIZE_BANDS if lo <= aum < hi)


# --- SEC files ------------------------------------------------------------------------

def iso(s):
    """'2024-06-26 00:00:00' or '06/26/2026' -> '2024-06-26'; '' when unparseable."""
    s = (s or "").strip()
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    if len(s) == 10 and s[2] == "/":
        return f"{s[6:]}-{s[:2]}-{s[3:5]}"
    return ""


def read_rows(reader):
    """Rows of a SEC quarterly RIA file -> {crd: {name, state, filed, aum ($M), accounts, clients, shares}}."""
    cols = {c.strip(): c for c in (reader.fieldnames or [])}
    crd_c = next((c for k, c in cols.items() if k.startswith("Organization CRD")), None)
    if crd_c is None:
        return {}

    def raw(r, k):
        c = cols.get(k)
        return (r.get(c) or "").strip() if c else ""

    def num(r, k):
        return lm._num(raw(r, k))

    def share(x, aum):
        return round(x / aum, 4) if x is not None and aum else None
    out = {}
    for r in reader:
        crd = (r.get(crd_c) or "").strip()
        aum = num(r, "5F(2)(c)")
        if not crd or aum is None:
            continue
        accts = num(r, "5F(2)(f)")
        counts = [num(r, f"5D({x})(1)") for x in LETTERS]
        by_type = {x: num(r, f"5D({x})(3)") for x in LETTERS}
        typed = any(v is not None for v in by_type.values())
        indiv = sum((by_type[x] or 0) for x in "ab") if typed else None
        funds = sum((by_type[x] or 0) for x in "def") if typed else None
        clients = sum(int(c) for c in counts if c is not None) if any(c is not None for c in counts) else None
        out[crd] = {"name": raw(r, "Primary Business Name"), "state": raw(r, "Main Office State"),
                    "filed": iso(raw(r, "Latest ADV Filing Date")), "aum": aum / 1e6,
                    "accounts": int(accts) if accts is not None else None, "clients": clients,
                    "indiv_share": share(indiv, aum), "fund_share": share(funds, aum),
                    "disc_share": share(num(r, "5F(2)(a)"), aum),
                    "advisors": _int(num(r, "5B(1)")), "hnw_clients": _int(counts[1]),
                    "hnw_share": share(by_type["b"], aum)}
    return out


def _int(x):
    return int(x) if x is not None else None


def _div(a, b, scale=1.0, nd=4):
    return round(a / b * scale, nd) if a is not None and b else ""


def ratios(rec):
    """Firm ratios from one report: AUM per advisory staff, clients per advisor, average account, HNW shares."""
    aum = rec.get("aum")
    hs = rec.get("hnw_share")
    return {"aum_per_advisor_m": _div(aum, rec.get("advisors"), nd=2),
            "clients_per_advisor": _div(rec.get("clients"), rec.get("advisors"), nd=1),
            "avg_account_k": _div(aum, rec.get("accounts"), 1000, nd=1),
            "hnw_client_share": _div(rec.get("hnw_clients"), rec.get("clients")),
            "hnw_aum_share": hs if hs is not None else ""}


def peer_percentiles(rows, min_peers=20):
    """{(crd, end as_of): (percentile, peers)}: organic growth rank among roughly annual pairs (9-15 months)
    ending the same year, in the same size band of start AUM. Percentile is blank with fewer than min_peers."""
    groups = collections.defaultdict(list)
    for r in rows:
        p = r["pair"]
        if 9 <= p["gap_m"] <= 15:
            groups[(p["end"]["as_of"] // 12, size_band(p["start"]["aum"]))].append(r)
    out = {}
    for rs in groups.values():
        n = len(rs)
        ranked = sorted(rs, key=lambda r: r["pair"]["organic_pct"])
        for i, r in enumerate(ranked):
            pct = round(i / (n - 1), 4) if n >= min_peers and n > 1 else ""
            out[(r["crd"], r["pair"]["end"]["as_of"])] = (pct, n)
    return out


def history(rebuild=False, months_wanted=(1, 4, 7, 10), first_year=2014):
    """{crd: {file_ym: read_rows record}} from the cached SEC quarterly files (one file per quarter)."""
    if AUM_CACHE.exists() and not rebuild:
        with gzip.open(AUM_CACHE, "rt") as fh:
            return {f: {int(k): v for k, v in d.items()} for f, d in json.load(fh).items()}
    picks = {}
    for p in sorted(SEC_DIR.iterdir()):
        ymo = lm.sec_ria_file_month(p.name) if p.suffix in (".zip", ".xlsx") else None
        if ymo and ymo[0] >= first_year and ymo[1] in months_wanted:
            picks.setdefault(ymo, p)
    hist = collections.defaultdict(dict)
    for (y, mo), p in sorted(picks.items()):
        m = lm.ym(date(y, mo, 1))
        rows = read_rows(lm.firm_file_rows(p))
        for crd, v in rows.items():
            hist[crd][m] = v
        print(f"aum history {y}-{mo:02d}: {len(rows):,} firms ({p.name})")
    with gzip.open(AUM_CACHE, "wt") as fh:
        json.dump({f: {str(k): v for k, v in d.items()} for f, d in hist.items()}, fh)
    return dict(hist)


def as_of_month(filed):
    """Month index of the last calendar quarter-end at least 30 days before the filing date."""
    d = date.fromisoformat(filed) - timedelta(days=30)
    m = lm.ym(d)
    q_end = m - (m % 3) + 2  # last month of d's quarter
    last_day = date(q_end // 12 + (1 if q_end % 12 == 11 else 0), (q_end % 12 + 1) % 12 + 1, 1) - timedelta(days=1)
    return q_end if last_day <= d else q_end - 3


def reports(snaps):
    """Quarterly snapshots {file_ym: rec} -> annual reports [{as_of, aum, ...}], one per new AUM figure."""
    out = []
    for fm in sorted(snaps):
        s = snaps[fm]
        if out and s["aum"] == out[-1]["aum"]:
            continue
        filed = s.get("filed") or f"{fm // 12}-{fm % 12 + 1:02d}-01"
        rec = dict(s, as_of=as_of_month(filed), file_month=fm)
        if out and rec["as_of"] <= out[-1]["as_of"]:
            out[-1] = rec  # a correction of the same period's figure
        else:
            out.append(rec)
    return out


# --- market ---------------------------------------------------------------------------

def parse_french(text):
    """F-F_Research_Data_Factors.csv -> {month: total market return} (monthly block only)."""
    out = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if "Annual" in line:
            break
        if len(parts) >= 5 and len(parts[0]) == 6 and parts[0].isdigit():
            y, mo = int(parts[0][:4]), int(parts[0][4:])
            out[lm.ym(date(y, mo, 1))] = round((float(parts[1]) + float(parts[4])) / 100, 6)
    return out


def parse_french_rf(text):
    """F-F_Research_Data_Factors.csv -> {month: T-bill return} (monthly block only)."""
    out = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if "Annual" in line:
            break
        if len(parts) >= 5 and len(parts[0]) == 6 and parts[0].isdigit():
            out[lm.ym(date(int(parts[0][:4]), int(parts[0][4:]), 1))] = round(float(parts[4]) / 100, 6)
    return out


def parse_fred(text):
    """fredgraph.csv -> {month: last level in the month}."""
    out = {}
    for line in text.splitlines()[1:]:
        d, _, v = line.partition(",")
        try:
            out[lm.ym(date.fromisoformat(d))] = float(v)
        except ValueError:
            continue
    return out


def monthly_returns(levels):
    ms = sorted(levels)
    return {b: levels[b] / levels[a] - 1 for a, b in zip(ms, ms[1:]) if b == a + 1}


def bond_returns(yields):
    """{month: yield %} -> {month: return}: carry plus price change from the yield move."""
    return {m: yields[m - 1] / 1200 - BOND_DURATION * (yields[m] - yields[m - 1]) / 100
            for m in sorted(yields) if m - 1 in yields}


def benchmark(french, sp500, bond, rf, through=None):
    """Monthly stock, bond, T-bill and benchmark returns, up to month `through` (exclusive: the current, partial month).

    stock = French total market, then S&P price + DIV_MONTHLY where French has ended; T-bill = French RF, then its
    last value carried forward."""
    stock = dict(french)
    end = max(french)
    for m, r in sp500.items():
        if m > end:
            stock[m] = r + DIV_MONTHLY
    last_rf = rf[max(rf)]
    months = sorted(m for m in set(stock) & set(bond) if through is None or m < through)
    cash = {m: rf.get(m, last_rf) for m in months}
    mix = {m: STOCK_W * stock[m] + (1 - STOCK_W) * cash[m] for m in months}
    return {"stock": {m: stock[m] for m in months}, "bond": {m: bond[m] for m in months}, "cash": cash, "mix": mix,
            "last": max(months)}


def growth(rets, start, end):
    """Growth factor from the end of month `start` to the end of month `end`; None if a month is missing."""
    g = 1.0
    for m in range(start + 1, end + 1):
        if m not in rets:
            return None
        g *= 1 + rets[m]
    return g


def load_benchmark():
    with zipfile.ZipFile(MARKET_DIR / "ff_factors.zip") as z:
        text = z.read(z.namelist()[0]).decode("latin-1")
        french, rf = parse_french(text), parse_french_rf(text)
    sp = monthly_returns(parse_fred((MARKET_DIR / "sp500.csv").read_text()))
    bond = bond_returns(parse_fred((MARKET_DIR / "bond.csv").read_text()))
    return benchmark(french, sp, bond, rf, through=lm.ym(date.today()))


def fetch_market():
    MARKET_DIR.mkdir(parents=True, exist_ok=True)

    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (data research)"})
        return urllib.request.urlopen(req, timeout=120).read()
    (MARKET_DIR / "ff_factors.zip").write_bytes(get(FRENCH_URL))
    for name, sid in FRED_SERIES.items():
        (MARKET_DIR / f"{name}.csv").write_bytes(get(FRED_URL.format(sid)))
    b = load_benchmark()
    print(f"market data through {_ym(b['last'])}")


# --- pairs, features, model -----------------------------------------------------------

def _mix_growth(bench, a, b):
    if "mix" in bench:
        return growth(bench["mix"], a, b)
    s = bench["stock"]
    return growth({m: STOCK_W * r for m, r in s.items()}, a, b)


def _ratio(a, b):
    return a / b - 1 if a is not None and b else None


def pairs(reps, bench):
    """Consecutive reports MIN_GAP-MAX_GAP months apart, with market growth and organic growth."""
    out = []
    for p, c in zip(reps, reps[1:]):
        gap = c["as_of"] - p["as_of"]
        if not MIN_GAP <= gap <= MAX_GAP or p["aum"] < MIN_AUM:
            continue
        mkt = _mix_growth(bench, p["as_of"], c["as_of"])
        if mkt is None:
            continue
        implied = p["aum"] * mkt
        out.append({"start": p, "end": c, "gap_m": gap, "market": mkt,
                    "stock": growth(bench["stock"], p["as_of"], c["as_of"]),
                    "bond": growth(bench["bond"], p["as_of"], c["as_of"]),
                    "organic_pct": c["aum"] / implied - 1, "organic_m": c["aum"] - implied,
                    "account_growth": _ratio(c.get("accounts"), p.get("accounts")),
                    "client_growth": _ratio(c.get("clients"), p.get("clients"))})
    return out


def _ann_log(x, gap):
    return math.log(x) * 12 / gap if x and x > 0 else float("nan")


def _f(x):
    return float("nan") if x is None else float(x)


def features(start, gap, stock, bond, prior):
    """Model inputs for rolling report `start` forward `gap` months; prior = earlier pairs of the firm, newest last."""
    nan = float("nan")
    p1 = prior[-1] if prior else None
    p2 = prior[-2] if len(prior) > 1 else None

    def org(p):
        return _ann_log(1 + p["organic_pct"], p["gap_m"]) if p and p["organic_pct"] > -1 else nan

    def lg(p, k):
        return _ann_log(1 + p[k], p["gap_m"]) if p and p[k] is not None and p[k] > -1 else nan
    acc = start.get("accounts")
    return {"gap_m": gap, "stock_ann": _ann_log(stock, max(gap, 3)), "bond_ann": _ann_log(bond, max(gap, 3)),
            "log_aum": math.log(start["aum"]), "prior_organic": org(p1), "prior2_organic": org(p2),
            "prior_account_growth": lg(p1, "account_growth"), "prior_client_growth": lg(p1, "client_growth"),
            "indiv_share": _f(start.get("indiv_share")), "fund_share": _f(start.get("fund_share")),
            "disc_share": _f(start.get("disc_share")), "log_accounts": math.log(acc) if acc else nan,
            "log_aum_per_account": math.log(start["aum"] / acc) if acc else nan}


def feature_rows(firms, bench):
    """{crd: reports} -> one row per pair: features, target (annualized organic log rate), and the pair."""
    rows = []
    for crd, reps in firms.items():
        ps = pairs(reps, bench)
        for i, p in enumerate(ps):
            if p["stock"] is None or p["bond"] is None:
                continue
            x = features(p["start"], p["gap_m"], p["stock"], p["bond"], ps[:i])
            actual = math.log(p["end"]["aum"] / p["start"]["aum"]) if p["end"]["aum"] > 0 else None
            rows.append({"crd": crd, "x": x, "pair": p, "year": p["end"]["as_of"] // 12, "actual": actual,
                         "target": (actual - math.log(p["market"])) * 12 / p["gap_m"] if actual is not None else None})
    return rows


def _matrix(rows):
    import numpy as np
    return np.array([[r["x"][f] for f in FEATURES] for r in rows], dtype=float)


def train(rows):
    import numpy as np
    from sklearn.ensemble import HistGradientBoostingRegressor
    rows = [r for r in rows if r["actual"] is not None and abs(r["actual"]) <= TRAIN_CLIP]
    m = HistGradientBoostingRegressor(loss="absolute_error", max_iter=300, learning_rate=0.05, random_state=0)
    m.fit(_matrix(rows), np.array([r["target"] for r in rows]))
    return m


def predict_log(model, rows):
    """Predicted log(end AUM / start AUM) for each row."""
    g = model.predict(_matrix(rows))
    return [math.log(r["pair"]["market"]) + gi * r["pair"]["gap_m"] / 12 for r, gi in zip(rows, g)]


def _errors(pred, rows):
    return [math.exp(p - r["actual"]) - 1 for p, r in zip(pred, rows)]


def _score(errs):
    a = [abs(e) for e in errs]
    return {"mdape": round(statistics.median(a), 4), "within10": round(sum(x <= 0.10 for x in a) / len(a), 4),
            "within25": round(sum(x <= 0.25 for x in a) / len(a), 4)}


def backtest(rows, test_year):
    """Train on pairs ending by test_year-1, test on pairs ending in test_year; vs carry-forward and market roll."""
    tr = [r for r in rows if r["year"] <= test_year - 1]
    te = [r for r in rows if r["year"] == test_year and r["actual"] is not None]
    model = train(tr)
    pred = predict_log(model, te)
    errs = {"carry": _errors([0.0] * len(te), te),
            "market": _errors([math.log(r["pair"]["market"]) for r in te], te),
            "model": _errors(pred, te)}
    res = {"test_year": test_year, "n": len(te), **{k: _score(v) for k, v in errs.items()}}
    res["model_by_size"] = {}
    for _, _, lbl in SIZE_BANDS:
        idx = [i for i, r in enumerate(te) if size_band(r["pair"]["start"]["aum"]) == lbl]
        if idx:
            res["model_by_size"][lbl] = {"n": len(idx), **_score([errs["model"][i] for i in idx]),
                                         "resid_p10": _quantile([pred[i] - te[i]["actual"] for i in idx], 0.1),
                                         "resid_p90": _quantile([pred[i] - te[i]["actual"] for i in idx], 0.9)}
    return res


def _quantile(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 4)


# --- build ----------------------------------------------------------------------------

def nowcast(model, firms, bench, ranges):
    """Latest report of every firm still in the newest SEC file, rolled forward to the last month with market data."""
    now = bench["last"]
    out = []
    for crd, reps in firms.items():
        last = reps[-1]
        if not last.get("listed") or last["aum"] < MIN_AUM:
            continue
        gap = max(0, now - last["as_of"])
        mkt, st, bd = (_mix_growth(bench, last["as_of"], now), growth(bench["stock"], last["as_of"], now),
                       growth(bench["bond"], last["as_of"], now))
        if mkt is None or st is None or bd is None:
            continue
        ps = pairs(reps, bench)
        x = features(last, gap, st, bd, ps)
        g = model.predict(_matrix([{"x": x}]))[0] if gap else 0.0
        log_est = math.log(last["aum"]) + math.log(mkt) + g * gap / 12
        band = ranges.get(size_band(last["aum"]), {"resid_p10": -0.1, "resid_p90": 0.1})
        scale = min(2.0, max(0.25, gap / 12))
        out.append({"crd": crd, "name": last.get("name", ""), "state": last.get("state", ""),
                    "last_as_of": _ym(last["as_of"]), "last_filed": last.get("filed", ""),
                    "last_aum_m": round(last["aum"], 2), "months_since": gap,
                    "market_roll_m": round(last["aum"] * mkt, 2), "nowcast_m": round(math.exp(log_est), 2),
                    # residual = pred - actual, so the low end subtracts the p90 residual
                    "low_m": round(math.exp(log_est - band["resid_p90"] * scale), 2),
                    "high_m": round(math.exp(log_est - band["resid_p10"] * scale), 2),
                    "organic_rate_est": round(math.exp(g) - 1, 4),
                    "last_organic_pct": round(ps[-1]["organic_pct"], 4) if ps else ""})
    return out


def _ym(m):
    return f"{m // 12}-{m % 12 + 1:02d}"


def industry(rows):
    """Organic growth by report year and size band, from roughly annual pairs (9-15 months)."""
    groups = collections.defaultdict(list)
    counts = collections.Counter(r["year"] for r in rows)
    for r in rows:
        if counts[r["year"]] < 5000:  # first and current, partial years
            continue
        p = r["pair"]
        if 9 <= p["gap_m"] <= 15:
            for band in (size_band(p["start"]["aum"]), "all"):
                groups[(r["year"], band)].append(p)
    out = []
    for (y, band), ps in sorted(groups.items()):
        start = sum(p["start"]["aum"] for p in ps)
        implied = sum(p["start"]["aum"] * p["market"] for p in ps)
        end = sum(p["end"]["aum"] for p in ps)
        acc = [p["account_growth"] for p in ps if p["account_growth"] is not None]
        out.append({"year": y, "size_band": band, "firms": len(ps), "start_aum_b": round(start / 1e3, 1),
                    "end_aum_b": round(end / 1e3, 1), "market_growth": round(implied / start - 1, 4),
                    "organic_pct_asset_weighted": round(end / implied - 1, 4),
                    "organic_pct_median": round(statistics.median(p["organic_pct"] for p in ps), 4),
                    "share_positive_organic": round(sum(p["organic_pct"] > 0 for p in ps) / len(ps), 4),
                    "account_growth_median": round(statistics.median(acc), 4) if acc else ""})
    return out


def write_csv(path, rows, fields=None):
    fields = fields or (list(rows[0]) if rows else [])
    with gzip.open(path, "wt", newline="") if str(path).endswith(".gz") else open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def build(out, rebuild=False):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    hist = history(rebuild)
    bench = load_benchmark()
    latest_file = max(m for d in hist.values() for m in d)
    firms = {}
    for crd, snaps in hist.items():
        reps = reports(snaps)
        if reps:
            if max(snaps) == latest_file:
                reps[-1]["listed"] = True
            firms[crd] = reps
    rows = feature_rows(firms, bench)
    tests = [backtest(rows, y) for y in (2024, 2025)]
    for t in tests:
        print(json.dumps({k: t[k] for k in ("test_year", "n", "carry", "market", "model")}))
    beats = all(t["model"]["mdape"] < min(t["carry"]["mdape"], t["market"]["mdape"]) for t in tests)
    model = train(rows)
    ranges = tests[-1]["model_by_size"]
    now = nowcast(model, firms, bench, ranges)
    rep_rows = [{"crd": c, "name": r.get("name", ""), "state": r.get("state", ""), "as_of": _ym(r["as_of"]),
                 "filed": r.get("filed", ""), "aum_m": round(r["aum"], 2), "accounts": r.get("accounts"),
                 "clients": r.get("clients"), "indiv_share": r.get("indiv_share"), "fund_share": r.get("fund_share"),
                 "disc_share": r.get("disc_share")} for c, reps in firms.items() for r in reps]
    peers = peer_percentiles(rows)
    growth_rows = [{"crd": r["crd"], "name": r["pair"]["end"].get("name", ""), "from": _ym(r["pair"]["start"]["as_of"]),
                    "to": _ym(r["pair"]["end"]["as_of"]), "start_aum_m": round(r["pair"]["start"]["aum"], 2),
                    "end_aum_m": round(r["pair"]["end"]["aum"], 2), "market_growth": round(r["pair"]["market"] - 1, 4),
                    "organic_pct": round(r["pair"]["organic_pct"], 4), "organic_m": round(r["pair"]["organic_m"], 2),
                    "account_growth": _round(r["pair"]["account_growth"]),
                    "client_growth": _round(r["pair"]["client_growth"]),
                    "organic_pctile": peers.get((r["crd"], r["pair"]["end"]["as_of"]), ("", ""))[0],
                    "peer_n": peers.get((r["crd"], r["pair"]["end"]["as_of"]), ("", ""))[1]} for r in rows]
    last_peer = {}
    for (crd, m), v in peers.items():
        if v[0] != "" and m >= last_peer.get(crd, (-1,))[0]:
            last_peer[crd] = (m, v[0])
    ratio_rows = [dict({"crd": c, "name": reps[-1].get("name", ""), "state": reps[-1].get("state", ""),
                        "as_of": _ym(reps[-1]["as_of"]), "aum_m": round(reps[-1]["aum"], 2),
                        "advisors": reps[-1].get("advisors"), "clients": reps[-1].get("clients"),
                        "accounts": reps[-1].get("accounts")}, **ratios(reps[-1]),
                       organic_pctile_last=last_peer.get(c, (None, ""))[1],
                       organic_pctile_as_of=_ym(last_peer[c][0]) if c in last_peer else "")
                  for c, reps in firms.items() if reps[-1].get("listed")]
    ind = industry(rows)
    write_csv(out / "reports.csv.gz", rep_rows)
    write_csv(out / "growth.csv.gz", growth_rows)
    write_csv(out / "nowcast.csv", sorted(now, key=lambda r: -r["nowcast_m"]))
    write_csv(out / "industry.csv", ind)
    write_csv(out / "ratios.csv", sorted(ratio_rows, key=lambda r: -r["aum_m"]))
    summary = {"built": date.today().isoformat(), "market_through": _ym(bench["last"]),
               "sec_file_latest": _ym(latest_file), "firms": len(firms), "reports": len(rep_rows),
               "pairs": len(rows), "nowcast_firms": len(now), "ratio_firms": len(ratio_rows), "model_beats_baselines": beats, "backtest": tests}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(f"wrote {out}: {len(firms):,} firms, {len(rep_rows):,} reports, {len(now):,} nowcasts; "
          f"model beats baselines: {beats}")
    return summary


def _round(x):
    return round(x, 4) if x is not None else ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--no-sec", action="store_true", help="market data only")
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    b.add_argument("--rebuild", action="store_true", help="re-read the SEC files instead of the cache")
    args = ap.parse_args(argv)
    if args.cmd == "fetch":
        if not args.no_sec:
            lm.firm_history()
        fetch_market()
    else:
        build(args.out, args.rebuild)


if __name__ == "__main__":
    main()
