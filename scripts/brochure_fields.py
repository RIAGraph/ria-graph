"""Pull structured fields out of Form ADV Part 2A brochure text, and find custodian / tech switches over time.

Reads the per-zip JSONL files written by brochure_archive.py (data/raw/sec_brochures_archive/*.jsonl.gz) and writes
data/brochures/<date>/:
  brochure_fields.csv.gz  one row per brochure: crd, date, custodians, tech, fee flags, min_account, platforms, succession
  firm_year.csv.gz        one row per firm and year (fields unioned across that year's brochures)
  switches.csv            custodian and tech additions / drops between a firm's consecutive years

  .venv/bin/python scripts/brochure_fields.py [--workers 12]

Patterns are deliberately conservative: a name only counts with enough context to rule out common words
(e.g. "fidelity bond", "Orion" the constellation).
"""
import argparse
import collections
import csv
import datetime as dt
import gzip
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "data" / "raw" / "sec_brochures_archive"
OUT_ROOT = ROOT / "data" / "brochures"


def _rx(*alts):
    return re.compile(r"\b(?:" + "|".join(alts) + r")\b", re.I)


CUSTODIANS = {
    "Schwab": _rx(r"Charles Schwab", r"Schwab Advisor Services", r"Schwab Institutional", r"\(\"?Schwab\"?\)"),
    "Fidelity": _rx(r"Fidelity Institutional", r"Fidelity Investments", r"Fidelity Brokerage Services",
                    r"National Financial Services", r"Fidelity Clearing"),
    "TD Ameritrade": _rx(r"TD Ameritrade", r"TD Waterhouse"),
    "Pershing": _rx(r"Pershing(?: Advisor Solutions| LLC)?"),
    "LPL": _rx(r"LPL Financial"),
    "Raymond James": _rx(r"Raymond James"),
    "Interactive Brokers": _rx(r"Interactive Brokers"),
    "Altruist": _rx(r"Altruist(?: Financial| Corp)?"),
    "Apex": _rx(r"Apex Clearing"),
    "Folio": _rx(r"Folio Investments", r"FOLIOfn"),
    "E*TRADE": _rx(r"E\*TRADE Advisor", r"E\*TRADE Securities"),
    "Vanguard": _rx(r"Vanguard Brokerage Services"),
    "SEI": _rx(r"SEI Private Trust", r"SEI Investments"),
    "Goldman Sachs Custody": _rx(r"Goldman Sachs Custody Solutions", r"Goldman Sachs Advisor Solutions"),
}
TECH = {
    "Orion": _rx(r"Orion Advisor", r"Orion Portfolio Solutions", r"Orion Communications"),
    "Envestnet": _rx(r"Envestnet"),
    "Tamarac": _rx(r"Tamarac"),
    "Black Diamond": _rx(r"Black Diamond(?: Performance| Wealth Platform)?"),
    "Addepar": _rx(r"Addepar"),
    "Riskalyze/Nitrogen": _rx(r"Riskalyze", r"Nitrogen Wealth"),
    "eMoney": _rx(r"eMoney(?: Advisor)?"),
    "MoneyGuide": _rx(r"MoneyGuide(?:Pro)?"),
    "RightCapital": _rx(r"RightCapital", r"Right Capital"),
    "Redtail": _rx(r"Redtail"),
    "Wealthbox": _rx(r"Wealthbox"),
    "Salesforce": _rx(r"Salesforce"),
    "Morningstar Office": _rx(r"Morningstar Office"),
    "AssetMark": _rx(r"AssetMark"),
    "Betterment": _rx(r"Betterment(?: for Advisors| Institutional)?"),
    "Advyzon": _rx(r"Advyzon"),
    "Holistiplan": _rx(r"Holistiplan"),
    "Practifi": _rx(r"Practifi"),
}
ANNUITY = {"DPL": _rx(r"DPL Financial Partners", r"DPL Financial"), "RetireOne": _rx(r"RetireOne"),
           "Envestnet Insurance Exchange": _rx(r"Insurance Exchange")}
ALTS = {"iCapital": _rx(r"iCapital"), "CAIS": _rx(r"CAIS(?: Group| Capital)?"), "Yieldstreet": _rx(r"Yieldstreet")}
FEE_AUM = re.compile(r"\d(?:\.\d+)?\s?%[^.]{0,80}\b(?:assets|AUM)\b|assets under management[^.]{0,80}\d(?:\.\d+)?\s?%",
                     re.I)
FEE_FLAT = _rx(r"flat fee", r"fixed fee", r"flat annual fee", r"subscription fee", r"retainer")
FEE_HOURLY = _rx(r"hourly (?:rate|fee|basis)", r"per hour")
FEE_ONLY = _rx(r"fee[- ]only")
COMMISSIONS = re.compile(r"\b(?:receiv|earn|accept|be paid|paid)\w*\b[^.]{0,40}?\bcommissions?\b[^.]{0,60}?"
                         r"\b(?:sale|sell|selling|sold)\b", re.I)
NEGATION = re.compile(r"\b(?:not|never|no|neither|nor)\b", re.I)
SUCCESSION = _rx(r"succession plan(?:ning)?", r"business continuity and succession", r"continuity plan",
                 r"in the event of (?:the )?(?:death|disability) of (?:our|the) (?:principal|owner|founder)")
MIN_ACCOUNT = re.compile(r"minimum[^.$]{0,80}?\$\s?([\d,.]+(?:,? \d{3}(?!\d))*)\s*(million|mm|m|k|thousand)?\b", re.I)
MIN_CONTEXT = re.compile(r"account|asset|portfolio|invest|relationship|household|balance|aum", re.I)
MIN_NOT = re.compile(r"fee|charge|deposit|billing|per (?:month|year|quarter|plan|hour)", re.I)
NO_MIN = re.compile(r"\bno (?:account )?minimum\b|\bdo(?:es)? not (?:have|impose|require) (?:an? )?"
                    r"(?:account |asset )?minimum", re.I)


def _hits(table, text):
    return sorted(k for k, rx in table.items() if rx.search(text))


def _money(num, unit):
    try:
        v = float(num.replace(",", "").replace(" ", "").rstrip("."))
    except ValueError:
        return None
    unit = (unit or "").lower()
    if unit in ("million", "mm", "m"):
        v *= 1_000_000
    elif unit in ("k", "thousand"):
        v *= 1_000
    return int(v)


def _commissions(text):
    """Someone at the firm earns commissions for selling products, in a sentence without a negation."""
    for m in COMMISSIONS.finditer(text):
        start = text.rfind(".", 0, m.start()) + 1
        if not NEGATION.search(text[start:m.end()]):
            return True
    return False


def _min_account(text):
    """Smallest account / asset minimum stated; 0 if the brochure says there is none; None if not stated."""
    for m in MIN_ACCOUNT.finditer(text):
        span = text[m.start():m.end() + 25]
        if MIN_CONTEXT.search(span) and not MIN_NOT.search(text[m.start():m.start(1)]):
            v = _money(m.group(1), m.group(2))
            if v is not None and v >= 1000:
                return v
    return 0 if NO_MIN.search(text) else None


def extract(text):
    text = re.sub(r"\s+", " ", text or "")
    commissions = _commissions(text)
    mn = _min_account(text)
    return {
        "custodians": _hits(CUSTODIANS, text),
        "tech": _hits(TECH, text),
        "fee_aum": bool(FEE_AUM.search(text)),
        "fee_flat": bool(FEE_FLAT.search(text)),
        "fee_hourly": bool(FEE_HOURLY.search(text)),
        "fee_only": bool(FEE_ONLY.search(text)) and not commissions,
        "commissions": commissions,
        "min_account": mn,
        "annuity_platforms": _hits(ANNUITY, text),
        "alts_platforms": _hits(ALTS, text),
        "succession": bool(SUCCESSION.search(text)),
        "chars": len(text),
    }


META = ("crd", "brochure_id", "version", "date", "file", "firm_name")


def process_file(path):
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            out.append({**{k: r.get(k, "") for k in META}, "source": Path(path).name, **extract(r.get("text", ""))})
    return out


LIST_FIELDS = ("custodians", "tech", "annuity_platforms", "alts_platforms")
BOOL_FIELDS = ("fee_aum", "fee_flat", "fee_hourly", "fee_only", "commissions", "succession")


def firm_year(rows):
    """Union each firm's brochures within a calendar year."""
    acc = {}
    for r in rows:
        k = (r["crd"], r["date"][:4])
        a = acc.setdefault(k, {"crd": r["crd"], "year": r["date"][:4], "date": r["date"], "firm_name": r["firm_name"],
                               "brochures": 0, "min_account": None,
                               **{f: set() for f in LIST_FIELDS}, **{f: False for f in BOOL_FIELDS}})
        a["brochures"] += 1
        a["date"] = max(a["date"], r["date"])
        for f in LIST_FIELDS:
            a[f] |= set(r[f])
        for f in BOOL_FIELDS:
            a[f] = a[f] or r[f]
        if r["min_account"] is not None:
            a["min_account"] = r["min_account"] if a["min_account"] is None else min(a["min_account"], r["min_account"])
    out = []
    for a in acc.values():
        out.append({**a, **{f: sorted(a[f]) for f in LIST_FIELDS}})
    return sorted(out, key=lambda r: (r["crd"], r["year"]))


def switches(rows, fields=("custodians", "tech")):
    """Additions and drops between consecutive rows of the same firm (rows sorted or not)."""
    by = collections.defaultdict(list)
    for r in rows:
        by[r["crd"]].append(r)
    ev = []
    for crd in sorted(by):
        seq = sorted(by[crd], key=lambda r: r["date"])
        for prev, cur in zip(seq, seq[1:]):
            for f in fields:
                added, dropped = sorted(set(cur[f]) - set(prev[f])), sorted(set(prev[f]) - set(cur[f]))
                for i in range(max(len(added), len(dropped))):
                    ev.append({"crd": crd, "date": cur["date"], "field": f,
                               "added": added[i] if i < len(added) else "",
                               "dropped": dropped[i] if i < len(dropped) else ""})
    return ev


def _cell(v):
    return ";".join(v) if isinstance(v, list) else v


def _write(path, rows, gz=False):
    rows = list(rows)
    if not rows:
        return
    opener = gzip.open if gz else open
    with opener(path, "wt", newline="") as fh:
        w = csv.DictWriter(fh, list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow({k: _cell(v) for k, v in r.items()})


def run(src_dir=SRC_DIR, out_dir=None, workers=8):
    out_dir = Path(out_dir or OUT_ROOT / dt.date.today().isoformat())
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(Path(src_dir).glob("*.jsonl.gz"))
    rows = []
    with ProcessPoolExecutor(workers) as pool:
        for f, part in zip(files, pool.map(process_file, files)):
            rows.extend(part)
            print(f"{f.name}: {len(part):,}", flush=True)
    rows.sort(key=lambda r: (r["crd"], r["date"], r["file"]))
    _write(out_dir / "brochure_fields.csv.gz", rows, gz=True)
    fy = firm_year(rows)
    _write(out_dir / "firm_year.csv.gz", fy, gz=True)
    sw = switches(fy)
    _write(out_dir / "switches.csv", sw)
    summary = {"brochures": len(rows), "firms": len({r["crd"] for r in rows}), "firm_years": len(fy),
               "switch_events": len(sw), "years": dict(sorted(collections.Counter(r["year"] for r in fy).items())),
               "custodian_firm_years": dict(collections.Counter(c for r in fy for c in r["custodians"]).most_common()),
               "tech_firm_years": dict(collections.Counter(c for r in fy for c in r["tech"]).most_common())}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: summary[k] for k in ("brochures", "firms", "firm_years", "switch_events")}))
    return out_dir


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    run(out_dir=a.out, workers=a.workers)


if __name__ == "__main__":
    main()
