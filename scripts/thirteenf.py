"""13F holdings of RIAs.

Source: the SEC Form 13F data sets (sec.gov/data-research/sec-markets-data/form-13f-data-sets), one zip per 3 months
of filings since 2013 Q2, kept in data/raw/13f/. Managers with $100M+ in 13F securities file; for RIAs that's
listed stocks, ETFs, options and convertible notes, not mutual funds or separately managed bonds.

Filer -> RIA CRD, in order: the CRD number on any of the filer's 13F cover pages (since 2024); the CIK on Form ADV
(Item 1.D.(3), SEC bulk 2011-2024); the SEC file number (801-) on the cover page against Form ADV Item 1.D; an exact
normalized name match to a unique registered firm.
Per CIK and quarter, the latest original 13F-HR (holdings or combination report) is used; amendments are skipped.
VALUE is in thousands before 2023 and in dollars after (by filing date).

Tickers come from the SEC fails-to-deliver data (CUSIP|SYMBOL, twice a month), the last 13 months, kept in
data/raw/13f/ftd/; the newest file wins. A CUSIP that never had a fail has no ticker.

  fetch                        download 13F zips and fails-to-deliver files not yet in data/raw/13f/ (needs SEC_UA)
  build --out data/13f/<date>
Outputs:
  filers.csv            cik, crd, name, how matched
  ria_quarters.csv.gz   crd, period, value_m, positions, ETF/stock/option/bond shares, top ETF families, top
                        holdings (by CUSIP, named by ticker), value change vs last quarter, new and closed positions
  positions.csv.gz      every position of each RIA in its latest quarter, one row per CUSIP and kind, with the value
                        and shares in its previous filed quarter and a status (new, increased, decreased, unchanged
                        by shares; closed = held last quarter, gone now, value 0)
  families.csv          ETF family by quarter: RIAs holding it and total value
"""
import argparse
import collections
import csv
import gzip
import io
import json
import os
import re
import sys
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "13f"
PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
FTD_PAGE = "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data"
FTD = RAW / "ftd"
csv.field_size_limit(10**8)

FAMILIES = [("ISHARES", "iShares"), ("SELECT SECTOR SPDR", "SPDR"), ("SPDR", "SPDR"), ("VANGUARD", "Vanguard"),
            ("SCHWAB STRATEGIC", "Schwab"), ("INVESCO", "Invesco"), ("POWERSHARES", "Invesco"),
            ("J P MORGAN EXCHANGE", "JPMorgan"), ("JPMORGAN", "JPMorgan"), ("DIMENSIONAL ETF", "Dimensional"),
            ("FIRST TR", "First Trust"), ("WISDOMTREE", "WisdomTree"), ("GLOBAL X", "Global X"),
            ("PROSHARES", "ProShares"), ("VANECK", "VanEck"), ("MARKET VECTORS", "VanEck"),
            ("FIDELITY COVINGTON", "Fidelity"), ("FIDELITY MERRIMACK", "Fidelity"), ("AMERICAN CENTY ETF", "Avantis"),
            ("PIMCO", "PIMCO"), ("ARK ETF", "ARK"), ("CAPITAL GROUP", "Capital Group"), ("JANUS DETROIT", "Janus"),
            ("GOLDMAN SACHS ETF", "Goldman Sachs"), ("PACER FDS", "Pacer"), ("INNOVATOR ETFS", "Innovator"),
            ("SPROTT", "Sprott"), ("GRANITESHARES", "GraniteShares"), ("DIREXION", "Direxion"),
            ("FRANKLIN TEMPLETON ETF", "Franklin"), ("ALPS ETF", "ALPS"), ("SECTOR SPDR", "SPDR")]


def classify(issuer, title, amt_type, putcall):
    if putcall:
        return ("option", "")
    if amt_type == "PRN":
        return ("bond", "")
    u = issuer.upper()
    for key, fam in FAMILIES:
        if key in u:
            return ("etf", fam)
    if re.search(r"\bETF\b", f"{u} {title.upper()}"):
        return ("etf", "other")
    return ("stock", "")


def _d(s):
    return datetime.strptime(s, "%d-%b-%Y").date()


def dollars(value, filing_date):
    v = float(value or 0)
    return v * 1000 if _d(filing_date) < date(2023, 1, 1) else v


def pick(subs, covers):
    """{(cik, period): (accession, filed)}: latest original 13F-HR holdings/combination report per CIK and quarter."""
    best = {}
    for s in subs:
        if s["SUBMISSIONTYPE"] != "13F-HR":
            continue
        if covers.get(s["ACCESSION_NUMBER"], {}).get("REPORTTYPE") not in ("13F HOLDINGS REPORT",
                                                                             "13F COMBINATION REPORT"):
            continue
        k = (s["CIK"].lstrip("0"), _d(s["PERIODOFREPORT"]).isoformat())
        filed = _d(s["FILING_DATE"]).isoformat()
        if k not in best or filed > best[k][1]:
            best[k] = (s["ACCESSION_NUMBER"], filed)
    return best


def _label(issuer, title, cusip, tickers):
    return (tickers or {}).get(cusip) or f"{issuer} {title}".strip()


def rollup(pos, tickers=None):
    """{(crd, period): [(issuer, title, cusip, value $, kind, family[, shares])]} -> quarterly rows with changes.
    Top holdings are by CUSIP, named by ticker when `tickers` ({cusip: symbol}) has one."""
    rows, by_crd = [], collections.defaultdict(list)
    for (crd, period) in pos:
        by_crd[crd].append(period)
    for crd, periods in by_crd.items():
        prev = None
        for period in sorted(periods):
            ps = pos[(crd, period)]
            tot = sum(p[3] for p in ps)
            kind = collections.Counter()
            fam = collections.Counter()
            hold, names = collections.Counter(), {}
            for issuer, title, cusip, v, k, f, *_ in ps:
                kind[k] += v
                if f:
                    fam[f] += v
                hold[cusip] += v
                names.setdefault(cusip, _label(issuer, title, cusip, tickers))
            cusips = {p[2] for p in ps}
            r = {"crd": crd, "period": period, "value_m": round(tot / 1e6, 4), "positions": len(cusips),
                 **{f"{k}_share": round(kind[k] / tot, 4) if tot else "" for k in ("etf", "stock", "option", "bond")},
                 "top_families": "; ".join(f"{f} {v / tot:.0%}" for f, v in fam.most_common(3)) if tot else "",
                 "top_holdings": "; ".join(names[c] for c, _ in hold.most_common(5)),
                 "value_change_pct": "", "new_positions": "", "closed_positions": ""}
            if prev is not None:
                ptot, pcus = prev
                r["value_change_pct"] = round(tot / ptot - 1, 4) if ptot else ""
                r["new_positions"] = len(cusips - pcus)
                r["closed_positions"] = len(pcus - cusips)
            rows.append(r)
            prev = (tot, cusips)
    return rows


def _sum(ps):
    """[(issuer, title, cusip, value, kind, family[, shares])] -> {(cusip, kind): [issuer, title, family, value, shares]}"""
    out = {}
    for issuer, title, cusip, v, k, f, *rest in ps:
        a = out.setdefault((cusip, k), [issuer, title, f, 0.0, 0.0])
        a[3] += v
        a[4] += _num(rest[0]) if rest else 0.0
    return out


def _num(x):
    try:
        return float(x or 0)
    except ValueError:
        return 0.0


def position_changes(cur, prev, tickers=None):
    """This quarter's positions against the previous filed quarter's (None = no earlier 13F): one row per
    (cusip, kind), closed positions included with value 0. Status is judged by shares, so price moves don't count."""
    now, before = _sum(cur), _sum(prev or [])
    rows = []
    for key in list(now) + [k for k in before if k not in now]:
        cusip, kind = key
        n, b = now.get(key), before.get(key)
        issuer, title, fam = (n or b)[:3]
        if n is None:
            status = "closed"
        elif b is None:
            status = "new"
        else:
            status = "increased" if n[4] > b[4] else "decreased" if n[4] < b[4] else "unchanged"
        rows.append({"issuer": issuer, "class": title, "cusip": cusip, "ticker": (tickers or {}).get(cusip, ""),
                     "kind": kind, "family": fam, "value": round(n[3]) if n else 0, "shares": round(n[4]) if n else 0,
                     "prev_value": round(b[3]) if b else "", "prev_shares": round(b[4]) if b else "",
                     "status": status})
    return rows


def ftd_links(html, months=13):
    """Fails-to-deliver zip links for the newest `months` months on the SEC page, oldest first."""
    links = sorted(set(re.findall(r'href="([^"]*cnsfails(\d{6})[ab]?\.zip)"', html)), key=lambda x: x[0])
    keep = sorted({m for _, m in links})[-months:]
    return [h for h, m in links if m in keep]


def ticker_map(folder=None):
    """{cusip: symbol} from the fails-to-deliver zips in `folder`; files are read oldest first so the newest wins."""
    out = {}
    for zp in sorted(Path(folder or FTD).glob("cnsfails*.zip")):
        with zipfile.ZipFile(zp) as z:
            for name in z.namelist():
                with z.open(name) as fh:
                    for line in io.TextIOWrapper(fh, encoding="latin-1", newline=""):
                        f = line.rstrip("\r\n").split("|")
                        if len(f) >= 3 and len(f[1]) == 9 and f[2].strip() and f[1] != "CUSIP":
                            out[f[1]] = f[2].strip()
    return out


# --- matching ---------------------------------------------------------------------------------------------------

def _norm(name):
    n = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper())
    n = re.sub(r"\b(LLC|L L C|INC|LP|L P|LTD|CORP|CORPORATION|CO|COMPANY|THE|LLP)\b", " ", n)
    return " ".join(n.split())


def adv_maps():
    """From the SEC bulk Form ADV data: ({cik: crd}, {801 file number: crd})."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import adv_schedules as ad
    fid_crd, sec_crd = {}, {}
    for r in ad._bulk_table("IA_ADV_Base_A_20111105_20241231.csv"):
        crd = (r.get("1E1") or "").strip()
        if crd:
            fid_crd[r["FilingID"]] = crd
            sn = (r.get("1D") or "").strip()
            if sn.startswith("801-"):
                sec_crd[sn] = crd
    cik_crd = {}
    for r in ad._bulk_table("IA_1D3_CIK_20111105_20241231.csv"):
        crd = fid_crd.get(r.get("FilingID") or r.get("Filing ID"))
        cik = next((v for k, v in r.items() if "CIK" in k.upper() and v), "").strip().lstrip("0")
        if crd and cik:
            cik_crd[cik] = crd
    return cik_crd, sec_crd


def match_filers(filers, cik_crd, sec_crd, firm_names):
    """filers {cik: {name, crd (cover), sec}} -> {cik: (crd, how)}."""
    by_name = collections.defaultdict(set)
    for crd, nm in firm_names.items():
        by_name[_norm(nm)].add(crd)
    out = {}
    for cik, f in filers.items():
        if f.get("crd"):
            out[cik] = (f["crd"], "cover_crd")
        elif cik in cik_crd:
            out[cik] = (cik_crd[cik], "adv_cik")
        elif f.get("sec") and f["sec"] in sec_crd:
            out[cik] = (sec_crd[f["sec"]], "sec_file_number")
        elif len(by_name.get(_norm(f["name"]), ())) == 1:
            out[cik] = (next(iter(by_name[_norm(f["name"])])), "name")
    return out


# --- fetch and build --------------------------------------------------------------------------------------------

def _get(url):
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=600)


def fetch():
    RAW.mkdir(parents=True, exist_ok=True)
    links = sorted(set(re.findall(r'href="([^"]*form13f[^"]*\.zip)"', _get(PAGE).read().decode())))
    for href in links:
        dest = RAW / href.rsplit("/", 1)[-1]
        if dest.exists():
            continue
        tmp = dest.with_suffix(".part")
        with _get("https://www.sec.gov" + href) as r, open(tmp, "wb") as out:
            while chunk := r.read(1 << 20):
                out.write(chunk)
        tmp.rename(dest)
        print(f"fetched {dest.name}", flush=True)
    print(f"{len(links)} data sets listed")
    fetch_tickers()


def fetch_tickers():
    FTD.mkdir(parents=True, exist_ok=True)
    links = ftd_links(_get(FTD_PAGE).read().decode())
    for href in links:
        dest = FTD / href.rsplit("/", 1)[-1]
        if dest.exists():
            continue
        with _get("https://www.sec.gov" + href) as r:
            dest.write_bytes(r.read())
        print(f"fetched {dest.name}", flush=True)
    print(f"{len(links)} fails-to-deliver files listed")


def _tsv(z, name):
    """A table by file name; some zips keep the tables in a subfolder."""
    name = next(n for n in z.namelist() if n.rsplit("/", 1)[-1] == name)
    with z.open(name) as fh:
        yield from csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8", errors="replace", newline=""),
                                  delimiter="\t", quoting=csv.QUOTE_NONE)


def build(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    zips = sorted(RAW.glob("*form13f.zip"))
    subs, covers, filers = [], {}, {}
    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            for c in _tsv(z, "COVERPAGE.tsv"):
                covers[c["ACCESSION_NUMBER"]] = {"REPORTTYPE": c["REPORTTYPE"], "name": c["FILINGMANAGER_NAME"],
                                                 "crd": (c.get("CRDNUMBER") or "").lstrip("0"),
                                                 "sec": (c.get("SECFILENUMBER") or "").replace(" ", ""),
                                                 "zip": zp.name}
            subs += list(_tsv(z, "SUBMISSION.tsv"))
    picks = pick(subs, covers)
    cik_of = {s["ACCESSION_NUMBER"]: s["CIK"].lstrip("0") for s in subs}
    for (cik, _), (acc, filed) in sorted(picks.items(), key=lambda x: x[1][1]):
        c = covers[acc]
        f = filers.setdefault(cik, {"name": c["name"], "crd": "", "sec": ""})
        f["name"] = c["name"]
        f["crd"] = c["crd"] or f["crd"]
        f["sec"] = c["sec"] if c["sec"].startswith("801-") else f["sec"]
    for acc, c in covers.items():  # a CRD on any filing of the CIK (incl. amendments) counts
        cik = cik_of.get(acc)
        if cik in filers and c["crd"] and not filers[cik]["crd"]:
            filers[cik]["crd"] = c["crd"]
    cik_crd, sec_crd = adv_maps()
    with gzip.open(ROOT / "data" / "events" / "snapshot" / "firms.json.gz", "rt") as fh:
        firms = json.load(fh)
    names = {k: v["name"] for k, v in firms.items() if v["kind"] in ("sec", "state")}
    matched = match_filers(filers, cik_crd, sec_crd, names)
    print(f"filers {len(filers):,}, matched to a CRD {len(matched):,} "
          f"{dict(collections.Counter(h for _, h in matched.values()))}", flush=True)
    want = {acc: (matched[cik][0], period, filed) for (cik, period), (acc, filed) in picks.items() if cik in matched}
    pos = collections.defaultdict(list)
    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            for r in _tsv(z, "INFOTABLE.tsv"):
                w = want.get(r["ACCESSION_NUMBER"])
                if not w:
                    continue
                crd, period, filed = w
                v = dollars(r["VALUE"], datetime.fromisoformat(filed).strftime("%d-%b-%Y").upper())
                k, fam = classify(r["NAMEOFISSUER"], r["TITLEOFCLASS"], r["SSHPRNAMTTYPE"], r["PUTCALL"])
                pos[(crd, period)].append((r["NAMEOFISSUER"].strip(), r["TITLEOFCLASS"].strip(), r["CUSIP"].strip(),
                                           v, k, fam, r["SSHPRNAMT"]))
        print(f"read {zp.name}: {len(pos):,} RIA-quarters so far", flush=True)
    tickers = ticker_map()
    print(f"tickers: {len(tickers):,} CUSIPs", flush=True)
    rows = rollup(pos, tickers)
    periods = collections.defaultdict(list)
    for crd, period in pos:
        periods[crd].append(period)
    latest = {crd: sorted(ps)[-2:] for crd, ps in periods.items()}  # [previous,] latest
    fam_rows = collections.defaultdict(lambda: [set(), 0.0])
    for (crd, period), ps in pos.items():
        for p in ps:
            if p[5]:
                fam_rows[(p[5], period)][0].add(crd)
                fam_rows[(p[5], period)][1] += p[3]

    def w(name, data, fields):
        op = gzip.open if name.endswith(".gz") else open
        with op(out / name, "wt", newline="") as fh:
            wr = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
            wr.writeheader()
            wr.writerows(data)
    w("filers.csv", [{"cik": c, "crd": m[0], "how": m[1], "name": filers[c]["name"]} for c, m in matched.items()],
      ["cik", "crd", "how", "name"])
    w("ria_quarters.csv.gz", sorted(rows, key=lambda r: (r["crd"], r["period"])), list(rows[0]))
    pcols = ["crd", "period", "prev_period", "issuer", "class", "cusip", "ticker", "kind", "family", "value", "shares",
             "prev_value", "prev_shares", "status"]
    w("positions.csv.gz", [{"crd": crd, "period": ps[-1], "prev_period": ps[0] if len(ps) == 2 else "", **r}
                           for crd, ps in latest.items()
                           for r in position_changes(pos[(crd, ps[-1])], pos[(crd, ps[0])] if len(ps) == 2 else None,
                                                     tickers)], pcols)
    w("families.csv", [{"family": f, "period": p, "rias": len(v[0]), "value_m": round(v[1] / 1e6, 1)}
                       for (f, p), v in sorted(fam_rows.items())], ["family", "period", "rias", "value_m"])
    last_q = max(r["period"] for r in rows)
    summary = {"built": date.today().isoformat(), "zips": len(zips), "filers": len(filers), "matched": len(matched),
               "match_how": dict(collections.Counter(h for _, h in matched.values())), "ria_quarters": len(rows),
               "latest_period": last_q, "rias_latest_period": sum(r["period"] == last_q for r in rows),
               "tickers": len(tickers)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch")
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        fetch()
    else:
        build(a.out)


if __name__ == "__main__":
    main()
