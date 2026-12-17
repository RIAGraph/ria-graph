"""Firm disclosures: Form ADV Item 11 answers per firm, with DRP counts from the SEC bulk data.

Item 11 asks whether the firm or any of its advisory affiliates (officers, employees, related companies) has a
criminal, regulatory or civil-court disclosure. A "Y" means a Disclosure Reporting Page (DRP) is on file, not that
anyone was found at fault. Sources:
  - IAPD firm feeds (data/raw/<date>/iapd_firms_{sec,state}__*.xml.gz, from iapd.py): the live Item 11 answers of
    every firm in the feeds (SEC, state and exempt reporting advisers).
  - SEC bulk Form ADV data 2011-2024 (data/raw/adv_bulk/adv-filing-data-*.zip): IA_/ERA_DRP_{Criminal,Regulatory,
    Civil_Judicial} files, counted on each firm's last bulk filing (so counts stop at 2024-12-31). DRPs being removed
    in that filing are not counted; "Firm and Affiliates" counts toward drps_firm.

  build [--feeds data/raw/<date>] [--bulk data/raw/adv_bulk | --no-bulk] [--out data/firm_disclosures]
  -> data/firm_disclosures/<feed date>/firm_disclosures.csv.gz (firms with at least one Item 11 "Y")
"""

import argparse
import csv
import gzip
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (column, label, Item 11 questions as feed attribute names)
KINDS = [
    ("criminal", "criminal", ["Q11A1", "Q11A2", "Q11B1", "Q11B2"]),
    ("regulatory_sec_cftc", "SEC/CFTC regulatory", [f"Q11C{i}" for i in range(1, 6)]),
    ("regulatory_other", "other regulator", [f"Q11D{i}" for i in range(1, 6)]),
    ("regulatory_sro", "SRO regulatory", [f"Q11E{i}" for i in range(1, 5)]),
    ("authorization_revoked", "authorization revoked", ["Q11F"]),
    ("pending_proceeding", "pending regulatory proceeding", ["Q11G"]),
    ("civil", "civil court", ["Q11H1A", "Q11H1B", "Q11H1C"]),
    ("pending_civil", "pending civil proceeding", ["Q11H2"]),
]
QUESTION_KIND = {q: col for col, _, qs in KINDS for q in qs}
LABEL = {col: label for col, label, _ in KINDS}
DRP_COLS = ["drp_filed", "drps_firm", "drps_affiliates", "drps_criminal", "drps_regulatory", "drps_civil"]
COLS = ["crd", "as_of", "filed", *[c for c, _, _ in KINDS], "items", "types", *DRP_COLS]


def item_code(q):
    """'Q11C4' -> '11C(4)', 'Q11H1A' -> '11H(1)(a)', 'Q11F' -> '11F'."""
    m = re.fullmatch(r"Q11([A-H])(\d)?([A-C])?", q)
    return "11" + m[1] + (f"({m[2]})" if m[2] else "") + (f"({m[3].lower()})" if m[3] else "")


def _q_order(q):
    return list(QUESTION_KIND).index(q)


def iter_feed_firms(feed_dir):
    """Each firm in the IAPD firm feeds: {crd, filed, items: ['11C(4)', ...], flags: {column, ...}}."""
    for path in sorted(Path(feed_dir).glob("iapd_firms_*.xml.gz")):
        with gzip.open(path, "rb") as fh:
            for _, el in ET.iterparse(fh):
                if el.tag != "Firm":
                    continue
                info, filing = el.find("Info"), el.find("Filing")
                yes = []
                for item in el.iterfind("FormInfo/Part1A/*"):
                    if item.tag.startswith("Item11"):
                        yes += [q for q, v in item.attrib.items() if q in QUESTION_KIND and v == "Y"]
                yes.sort(key=_q_order)
                yield {"crd": info.get("FirmCrdNb"), "filed": filing.get("Dt") if filing is not None else "",
                       "items": [item_code(q) for q in yes], "flags": {QUESTION_KIND[q] for q in yes}}
                el.clear()


# --- SEC bulk DRP counts ------------------------------------------------------------------------------------------

def _bulk_csv(bulk_dir, pattern):
    """Rows of every CSV in the bulk zips whose base name matches pattern (latin-1)."""
    rx = re.compile(pattern)
    for z in sorted(Path(bulk_dir).glob("adv-filing-data-*.zip")):
        with zipfile.ZipFile(z) as zf:
            for name in sorted(n for n in zf.namelist() if rx.fullmatch(n.rsplit("/", 1)[-1])):
                with zf.open(name) as fh:
                    yield from csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1", newline=""))


def _mdy(s):
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s or "")
    return f"{m[3]}-{m[1]}-{m[2]}" if m else ""


def last_filings(bulk_dir):
    """{FilingID: (crd, date)} for each firm's last filing in the bulk data (IA and ERA)."""
    best = {}
    for r in _bulk_csv(bulk_dir, r"(IA_ADV_Base_A|ERA_ADV_Base)_.*\.csv"):
        crd, d = (r.get("1E1") or "").strip(), _mdy(r.get("DateSubmitted"))
        if crd and d and (crd not in best or (d, int(r["FilingID"])) > (best[crd][1], int(best[crd][0]))):
            best[crd] = (r["FilingID"], d)
    return {fid: (crd, d) for crd, (fid, d) in best.items()}


def drp_counts(bulk_dir):
    """crd -> DRP counts on the firm's last bulk filing (zeros when that filing has none)."""
    picks = last_filings(bulk_dir)
    seen = set()
    out = {crd: {"drp_filed": d, "drps_firm": 0, "drps_affiliates": 0, "drps_criminal": 0, "drps_regulatory": 0,
                 "drps_civil": 0} for crd, d in picks.values()}
    for kind, pat in [("criminal", "Criminal"), ("regulatory", "Regulatory"), ("civil", "Civil_Judicial")]:
        for r in _bulk_csv(bulk_dir, rf"(IA|ERA)_DRP_{pat}_.*\.csv"):
            p = picks.get(r.get("FilingID"))
            if not p or any((r.get(k) or "").strip() == "Y" for k in
                            ("Remove-Affiliate", "Remove-Expired", "Remove-Filed in Error")):
                continue
            key = (r["FilingID"], kind, r.get("ReferenceID"))
            if key in seen:
                continue
            seen.add(key)
            c = out[p[0]]
            c[f"drps_{kind}"] += 1
            c["drps_firm" if "Firm" in (r.get("Filed Against") or "") else "drps_affiliates"] += 1
    return out


# --- build --------------------------------------------------------------------------------------------------------

def feed_date(feed_dir):
    name = Path(feed_dir).name
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
        raise ValueError(f"feed dir should be data/raw/<YYYY-MM-DD>, got {feed_dir}")
    return name


def newest_feeds(raw_dir):
    dirs = sorted(p.parent for p in Path(raw_dir).glob("20*/iapd_firms_sec__*.xml.gz"))
    return dirs[-1] if dirs else None


def build(feed_dir, out_root, bulk_dir=None):
    as_of = feed_date(feed_dir)
    firms = {}
    for f in iter_feed_firms(feed_dir):  # a firm in both feeds: keep the later filing
        if f["crd"] not in firms or (f["filed"] or "") > (firms[f["crd"]]["filed"] or ""):
            firms[f["crd"]] = f
    counts = drp_counts(bulk_dir) if bulk_dir else {}
    out = Path(out_root) / as_of
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    with gzip.open(out / "firm_disclosures.csv.gz", "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(COLS)
        for crd in sorted(firms, key=lambda c: int(c) if c.isdigit() else 0):
            f = firms[crd]
            if not f["items"]:
                continue
            c = counts.get(crd, {})
            w.writerow([crd, as_of, f["filed"], *("true" if col in f["flags"] else "false" for col, _, _ in KINDS),
                        "; ".join(f["items"]), "; ".join(LABEL[col] for col, _, _ in KINDS if col in f["flags"]),
                        *(c.get(k, "") for k in DRP_COLS)])
            n += 1
    summary = {"feeds": str(feed_dir), "bulk": str(bulk_dir or ""), "firms": len(firms), "with_disclosure": n,
               "with_drp_counts": sum(1 for crd in firms if firms[crd]["items"] and crd in counts)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--feeds", help="dir holding iapd_firms_*.xml.gz (default: newest data/raw/<date>)")
    b.add_argument("--bulk", default=str(ROOT / "data" / "raw" / "adv_bulk"))
    b.add_argument("--no-bulk", action="store_true", help="skip DRP counts")
    b.add_argument("--out", default=str(ROOT / "data" / "firm_disclosures"))
    args = ap.parse_args(argv)
    feeds = Path(args.feeds) if args.feeds else newest_feeds(ROOT / "data" / "raw")
    if not feeds:
        raise SystemExit("no IAPD firm feeds found; run scripts/iapd.py snapshot first")
    build(feeds, args.out, bulk_dir=None if args.no_bulk else Path(args.bulk))


if __name__ == "__main__":
    main()
