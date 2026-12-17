"""Form CRS (client relationship summary, Form ADV Part 3) per retail-facing adviser, from IAPD.

There is no SEC bulk dataset for Form CRS: it is filed as a PDF. IAPD serves each firm's current one at
reports.adviserinfo.sec.gov/crs/crs_<crd>.pdf (403 when the firm has none, e.g. no retail clients). Only the current
CRS is served, so this is one snapshot per firm. robots.txt on adviserinfo.sec.gov does not cover /crs/.

Firms: SEC- and state-registered advisers (no ERAs) from the IAPD firm feeds whose current Form ADV reports
individual clients (Item 5.D(a)/(b) > 0), plus those with Item 5.D blank. Institution-only firms owe no CRS, and
Form CRS is an SEC rule: state-registered firms are not required to file one, so few do (2 of 35 in a sample).

  [--data DIR] fetch [--feeds data/raw/<date>/iapd_firms_*.xml.gz] [--date D] [--limit N] [--sample N] [--rate 3]
      -> data/raw/form_crs/<date>/<crd>.txt.gz (pdftotext -layout), state.jsonl (crd, status: ok|none)
      Resumable: firms in state.jsonl are skipped; errors are not recorded, so a re-run retries them.
      Needs SEC_UA. ~3 requests/second: ~1h for the ~11k SEC firms (fetched first), ~1h20m more for ~14k state firms.
  [--data DIR] build [--date D]
      -> data/form_crs/<date>/form_crs.csv.gz, one row per firm with a CRS (see parse() for the columns)
"""

import argparse
import csv
import datetime as dt
import gzip
import http.client
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = "https://reports.adviserinfo.sec.gov/crs/crs_{}.pdf"


# ---------------------------------------------------------------- targets

def _n(v):
    try:
        return int(v or 0)
    except ValueError:
        return 0


def targets(feed_paths):
    """IAPD firm feeds -> {crd: 'sec'|'state'} for registered firms that report individual clients (or left 5.D blank)."""
    out = {}
    for p in feed_paths:
        opener = gzip.open if str(p).endswith(".gz") else open
        with opener(p, "rb") as fh:
            for _, el in ET.iterparse(fh):
                if el.tag != "Firm":
                    continue
                crd = el.find("Info").get("FirmCrdNb")
                reg = el.find("Rgstn")
                if reg is not None:
                    kind = "sec" if reg.get("FirmType") == "Registered" else None
                else:
                    kind = "state" if el.find("StateRgstn/Rgltrs/Rgltr") is not None else None
                d = el.find("FormInfo/Part1A/Item5D")
                a = d.attrib if d is not None else {}
                retail = not a or _n(a.get("Q5DA1")) + _n(a.get("Q5DB1")) > 0
                if kind and retail and crd not in out:
                    out[crd] = kind
                el.clear()
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def newest_feeds(raw_dir):
    dirs = sorted(d for d in Path(raw_dir).glob("20*") if list(d.glob("iapd_firms_*.xml.gz")))
    if not dirs:
        sys.exit(f"no IAPD firm feeds under {raw_dir}")
    return sorted(dirs[-1].glob("iapd_firms_*.xml.gz"))


# ---------------------------------------------------------------- fetch

class Throttle:
    def __init__(self, rate):
        self.gap, self.lock, self.next = 1.0 / rate, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.gap
        time.sleep(max(0.0, t - now))


class Store:
    """<dir>/<crd>.txt.gz holds the text; state.jsonl one finished firm per line (ok | none)."""

    def __init__(self, path):
        self.dir = Path(path)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state, self.lock, self.done = self.dir / "state.jsonl", threading.Lock(), {}
        if self.state.exists():
            for line in self.state.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.done[r["crd"]] = r["status"]

    def mark(self, crd, status):
        with self.lock:
            self.done[crd] = status
            with open(self.state, "a") as fh:
                fh.write(json.dumps({"crd": crd, "status": status, "at": dt.date.today().isoformat()}) + "\n")


def pdf_text(data):
    p = subprocess.run(["pdftotext", "-q", "-layout", "-", "-"], input=data, capture_output=True, timeout=180)
    if p.returncode != 0 and not p.stdout.strip():
        raise ValueError(f"pdftotext exit {p.returncode}")
    return p.stdout.decode("utf-8", "replace")


def fetch_one(crd, store, ua, throttle, opener=urllib.request.urlopen, tries=4):
    if crd in store.done:
        return "skip"
    for i in range(tries):
        throttle.wait()
        try:
            req = urllib.request.Request(URL.format(crd), headers={"User-Agent": ua})
            with opener(req, timeout=120) as r:
                data = r.read()
            try:
                text = pdf_text(data)
            except (ValueError, subprocess.TimeoutExpired):
                return "badpdf"
            tmp = store.dir / f"{crd}.part"
            with gzip.open(tmp, "wt") as fh:
                fh.write(text)
            tmp.rename(store.dir / f"{crd}.txt.gz")
            store.mark(crd, "ok")
            return "ok"
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):  # IAPD answers 403 (S3) when the firm has no CRS
                store.mark(crd, "none")
                return "none"
            time.sleep(5 * (i + 1))
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
            time.sleep(5 * (i + 1))
    return "error"


def fetch(feeds, raw_dir, limit=None, sample=None, rate=3.0, workers=3):
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    store = Store(raw_dir)
    t = targets(feeds)
    todo = sorted(t, key=lambda c: (t[c] != "sec", int(c)))  # SEC firms first: state firms rarely file a CRS
    if sample:
        todo = random.Random(17).sample(todo, sample)
    if limit:
        todo = todo[:limit]
    left = [c for c in todo if c not in store.done]
    print(f"{len(todo):,} firms, {len(left):,} to fetch, ~{len(left) / rate / 60:.0f} min at {rate}/s", flush=True)
    throttle, counts, t0 = Throttle(rate), {}, time.time()
    with ThreadPoolExecutor(workers) as ex:
        for i, st in enumerate(ex.map(lambda c: fetch_one(c, store, ua, throttle), left), 1):
            counts[st] = counts.get(st, 0) + 1
            if i % 500 == 0:
                print(f"{i:,}/{len(left):,} {counts} {time.time() - t0:.0f}s", flush=True)
    print(f"done {counts}")
    return counts


# ---------------------------------------------------------------- parse

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DATE_RES = [
    (re.compile(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)", re.I), "mdy"),
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d\d)\b"), "num"),
    (re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b"), "iso"),
    (re.compile(_MON + r",?\s+(20\d\d)\b", re.I), "my"),
]
DATE_CUE = re.compile(r"as of|effective|dated|updated|revised|date[d:]", re.I)


def _date(m, kind):
    g = m.groups()
    if kind == "mdy":
        y, mo, d = int(g[2]), MONTHS[g[0][:3].lower()], int(g[1])
    elif kind == "num":
        y, mo, d = int(g[2]), int(g[0]), int(g[1])
    elif kind == "iso":
        y, mo, d = int(g[0]), int(g[1]), int(g[2])
    else:
        y, mo = int(g[1]), MONTHS[g[0][:3].lower()]
        return f"{y:04d}-{mo:02d}" if 2019 <= y <= 2030 else ""
    try:
        v = dt.date(y, mo, d)
    except ValueError:
        return ""
    return v.isoformat() if 2019 <= y <= 2030 else ""


def doc_date(text):
    """The date printed on the CRS (its 'as of' / effective date), ISO; YYYY-MM when only month and year are given.
    A date right after a cue word wins; otherwise the first date near the top."""
    head = text[:2500]
    found = []
    for rx, kind in DATE_RES:
        for m in rx.finditer(head):
            v = _date(m, kind)
            if v:
                cue = bool(DATE_CUE.search(head[max(0, m.start() - 25):m.start()]))
                found.append((not cue, m.start(), v))
    return min(found)[2] if found else ""


_PUNCT = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u00ad": "-",
                        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\ufb01": "fi", "\ufb02": "fl"})


def _flat(text):
    return " ".join(text.translate(_PUNCT).split())


_ANSWER = re.compile(r"(?:^|(?<=[\s?:>\"“]))(yes|no)(?=[\s.,;:!\-–—]|$)", re.I)
_NO_PHRASE = re.compile(r"\bwe do not\b|\bdo(?:es)? not have any\b|\bhave no (?:legal|disciplinary|reportable)|"
                        r"\bno (?:legal|disciplinary|reportable)\b|\bnone\b|\bnor\b[^.]{0,120}\b(?:legal|disciplinary)", re.I)
_YES_PHRASE = re.compile(r"\b[\w&.]+ (?:and (?:its|our|certain|some|one|a) [\w ]{0,40})?(?:do |does |currently )?(?:has|have|had) "
                         r"(?:a |some |certain |required |reportable )*(?:legal|disciplinary|reportable|regulatory|"
                         r"disclosures?)", re.I)
_QUESTION = re.compile(r"[^.?!]{0,150}(?:legal|disciplinary)[^.?!]{0,60}\?", re.I)
_DISC = re.compile(r"legal\s+or\s+d[iy]?s?c?iplinary|disciplinary\s+history|legal\s+or\s*$|"
                   r"simple search tool|investor\.gov/crs for a free", re.I | re.M)
_STARTER = re.compile(r"as a financial professional,? do you have (?:a|any) disciplinary history\?\s*"
                      r"(?:for what type\s+of\s+conduct\?)?", re.I)


def disciplinary(text):
    """The CRS's required answer to 'Do you or your financial professionals have legal or disciplinary history?':
    'Yes' when the firm or any of its professionals has one, 'No', or '' when the answer can't be read."""
    text = _STARTER.sub(" ", text)
    yes = no = False
    for m in _DISC.finditer(text):
        w = text[max(0, m.start() - 250):m.end() + 500]
        box = {a.group(1).lower(): a.group(2) in "☒☑■✔✓xX" for a in re.finditer(r"\b(yes|no)\s*([☐☒☑□■✔✓])", w, re.I)}
        if box:  # "Yes ☐ No ☒"
            if box.get("yes"):
                yes = True
            elif box.get("no"):
                no = True
            continue
        for a in _ANSWER.finditer(w):
            if a.group(1).lower() == "yes":
                yes = True
            else:
                no = True
        w = _QUESTION.sub(" ", text[max(0, m.start() - 200):m.end() + 300])
        for y in _YES_PHRASE.finditer(w):
            clause = re.split(r"[.,;:]", w[max(0, y.start() - 80):y.start()])[-1] + y.group()
            if re.search(r"\b(?:neither|nor|not|no|never|none)\b", clause, re.I):
                no = True
            else:
                yes = True
        if _NO_PHRASE.search(text[m.end():m.end() + 300]):
            no = True
    return "Yes" if yes else "No" if no else ""


def _section(flat, start_res, end_res):
    """Text from a start heading to the next end heading ('' if no start is found). A table of contents can repeat
    the headings, so the longest such span wins."""
    best = ""
    for rx in start_res:
        for m in re.finditer(rx, flat, re.I):
            s, e = m.end(), len(flat)
            for erx in end_res:
                n = re.search(erx, flat[s:], re.I)
                if n:
                    e = min(e, s + n.start())
            if e - s > len(best):
                best = flat[s:e]
        if best:  # later patterns are fallbacks for when the full heading isn't found
            break
    return best


H_SERVICES = [r"what investment services and advice can you provide(?: me\?)?", r"what investment services"]
H_FEES = [r"what fees will i pay\??", r"what fees"]
H_CONFLICTS = [r"what are your legal obligations", r"how else does (?:your|the|our) firm", r"legal obligations to me"]
H_REPS = [r"how do your financial professionals", r"legal or disciplinary history"]

_NEG = re.compile(r"\b(?:not|never|no|neither|nor|none|without|rather than|instead of|unlike)\b[^.;:]{0,60}$", re.I)


def _sentence(text, i):
    a = max(text.rfind(". ", 0, i), text.rfind("? ", 0, i), text.rfind("! ", 0, i))
    b = min([j for j in (text.find(". ", i), text.find("? ", i)) if j >= 0] or [len(text)])
    return text[a + 1:b + 1]


def _has(text, rx, skip=None):
    """rx matches somewhere in text, outside a negated clause ('we do not charge commissions', 'non-proprietary')
    and outside sentences matching skip."""
    for m in re.finditer(rx, text, re.I):
        if _NEG.search(text[max(0, m.start() - 70):m.start()]) or text[max(0, m.start() - 4):m.start()].lower() in (
                "non-", " non"):
            continue
        if skip and re.search(skip, _sentence(text, m.start()), re.I):
            continue
        return True
    return False


SERVICES = [
    ("brokerage", r"brokerage (?:services|accounts?)|as a broker[- ]dealer, we"),
    ("digital advice", r"robo|digital (?:advice|advisory|platform)|automated investment|online (?:advisory|investment) "
                       r"(?:program|service|platform)"),
    ("financial planning", r"financial planning|financial plans?\b"),
    ("portfolio management", r"portfolio management|investment management|asset management|wealth management|"
                             r"managed accounts?|manage (?:your|client) (?:investments|accounts?|portfolios?|assets)|"
                             r"discretionary (?:investment |portfolio )?(?:advisory|management|authority|basis)|"
                             r"active management|managing your account"),
    ("retirement plan services", r"retirement plan (?:consulting|services|advisory)|pension consulting|"
                                 r"(?:401\(k\)|employer) plan (?:consulting|services|sponsors)"),
    ("third-party managers", r"third[- ]party (?:investment |asset |money )?(?:managers?|advis[eo]rs?)|sub-?advis|"
                             r"other (?:investment )?advis[eo]rs|outside (?:money )?managers|separately managed"),
    ("wrap program", r"wrap(?:[- ]fee)? (?:program|account)"),
]
FEES = [
    ("fee_asset_based", r"asset[- ]based|percentage of (?:the )?(?:value of )?(?:your )?(?:assets|account)|"
                        r"\d\s?%|percent of|basis points|assets under (?:our )?management|based (?:up)?on (?:the )?"
                        r"(?:total |market )?(?:value of )?(?:the )?(?:assets|aum|account value)"),
    ("fee_hourly", r"hourly"),
    ("fee_fixed", r"fixed (?:fee|annual|dollar|fees|rate|amount)|flat (?:fee|annual|rate|dollar)|fixed-fee|flat-fee|"
                  r"retainer|subscription fee"),
    ("fee_commissions", r"commissions?\b|sales charges?|sales loads?|mark-?ups?"),
    ("fee_wrap", r"wrap"),
    ("fee_performance", r"performance[- ]based fees?|performance fees?|incentive fees?|performance-based compensation"),
]
CONFLICTS = [
    ("conflict_proprietary", r"proprietary (?:products?|funds?|investments?|strateg|mutual)|affiliated (?:mutual )?funds|"
                             r"(?:funds?|products?) (?:sponsored|managed|issued|advised) by (?:us|our affiliates?|an "
                             r"affiliate)|our (?:own|affiliated) (?:funds|products)|affiliated (?:products|managers|investment products)|"
                             r"(?:sponsored|managed|issued|distributed|provided) by (?:companies that are )?(?:our )?affiliates|"
                             r"in which we or our affiliates have an interest"),
    ("conflict_revenue_sharing", r"revenue[- ]shar"),
    ("conflict_third_party_payments", r"third[- ]party payments?|payments? from (?:third part|product sponsors|fund "
                                      r"companies)|12b-?1|trail(?:ing)? (?:fees|commissions)|marketing support"),
    ("conflict_principal_trading", r"principal (?:trad|transaction)|as principal\b|acting as principal|"
                                   r"(?:our|its) own inventory|our inventory|mark-?ups?"),
]
_DUAL = (r"(?:registered|\bis\b|\bare\b|\bas\b)[^.]{0,120}?(?:broker[- ]?dealer and (?:an? )?investment advis[eo]r|"
         r"investment advis[eo]r and (?:a )?broker[- ]?dealer)|both (?:a |as a )?broker[- ]?dealer|dually registered|"
         r"dual registrant")
_NOT_DUAL = r"differ|compar|whereas|types of|such as|either"
# a commission sentence about the custodian's or another broker's charges is not a fee the firm charges
_THIRD_PARTY_COMM = r"custodi|third[- ]part|other broker|executing|unaffiliated|broker of record|broker-dealer or bank|" \
                    r"(?:charged|imposed) by|insurance|annuit|rather than|instead of"
_MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(million|mm|m\b|thousand|k\b)?", re.I)
_MIN = re.compile(r"minimum|at least", re.I)
_NO_MIN = re.compile(r"(?:\bno|\bnot (?:require|impose|have|set|maintain|establish)[a-z]*|without)\s+(?:a |an |any )?"
                     r"(?:[a-z-]+ ){0,3}minimums?\b|minimum[^.]{0,40}(?:is not|not) required", re.I)


def account_minimum(flat):
    """Smallest dollar account/investment minimum the CRS states (fee minimums excluded); (amount|None, no_min)."""
    amounts = []
    for m in _MIN.finditer(flat):
        if _NO_MIN.search(_sentence(flat, m.start())):  # "no minimum, but we recommend $100,000"
            continue
        w = flat[m.end():m.end() + 140]
        for a in _MONEY.finditer(w):
            between = w[:a.start()]
            if re.search(r"fee|charge|commission|ticket|trade|balance of \$|per |cost", between, re.I):
                break
            v = float(a.group(1).replace(",", ""))
            unit = (a.group(2) or "").lower()
            v *= 1e6 if unit in ("million", "mm", "m") else 1e3 if unit in ("thousand", "k") else 1
            amounts.append(int(v))
            break
    for a in re.finditer(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(million|thousand)? (?:account |asset |investment )?"
                         r"minimum\b(?! (?:annual |quarterly |monthly )?fee)", flat, re.I):  # "a $20,000 minimum"
        v = float(a.group(1).replace(",", "")) * (1e6 if (a.group(2) or "").lower() == "million" else
                                                  1e3 if a.group(2) else 1)
        amounts.append(int(v))
    amounts = [a for a in amounts if a >= 100]
    no_min = bool(_NO_MIN.search(flat))
    return (min(amounts) if amounts else (0 if no_min else None)), no_min


def parse(text):
    flat = _flat(text)
    services = _section(flat, H_SERVICES, H_FEES + H_CONFLICTS) or flat
    fees = _section(flat, H_FEES, H_CONFLICTS + H_REPS) or flat
    amount, no_min = account_minimum(services if _MIN.search(services) else flat)
    row = {"doc_date": doc_date(text), "dual_registrant": _has(flat[:4000], _DUAL, skip=_NOT_DUAL)}
    row["services"] = "; ".join(n for n, rx in SERVICES if _has(services, rx)) or "; ".join(
        n for n, rx in SERVICES if n != "brokerage" and _has(fees, rx))
    row["account_minimum"], row["no_minimum"] = amount, no_min
    priced = services + " " + fees  # the services section often says how each service is priced
    row.update({n: _has(priced, rx) for n, rx in FEES})
    # commissions count only for firms that sell as a broker (dual registrants, or a brokerage service): an adviser-only
    # CRS mentions them as the custodian's or other brokers' charges
    row["fee_commissions"] = (row["dual_registrant"] or "brokerage" in row["services"]) and _has(
        fees, dict(FEES)["fee_commissions"], skip=_THIRD_PARTY_COMM)
    row["fee_wrap"] = row["fee_wrap"] or "wrap program" in row["services"]
    row.update({n: _has(flat, rx, skip=r"custodi|third[- ]part|other broker|executing broker") if n.endswith("principal_trading")
                else _has(flat, rx) for n, rx in CONFLICTS})  # conflicts are often named in the fees section too
    row["disciplinary_history"] = {"Yes": True, "No": False}.get(disciplinary(text))
    return row


COLS = ["crd", "crs_url", "doc_date", "dual_registrant", "services", "account_minimum", "no_minimum",
        "fee_asset_based", "fee_hourly", "fee_fixed", "fee_commissions", "fee_wrap", "fee_performance",
        "conflict_proprietary", "conflict_revenue_sharing", "conflict_third_party_payments",
        "conflict_principal_trading", "disciplinary_history", "fetched"]


def _cell(v):
    return "" if v is None else str(v).lower() if isinstance(v, bool) else v


def build(raw_dir, out_dir):
    raw_dir, out_dir = Path(raw_dir), Path(out_dir)
    fetched = {}
    for line in (raw_dir / "state.jsonl").read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            if r["status"] == "ok":
                fetched[r["crd"]] = r.get("at", "")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "form_crs.csv.gz"
    tmp = out.with_suffix(".part")
    n = 0
    with gzip.open(tmp, "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(COLS)
        for crd in sorted(fetched, key=int):
            p = raw_dir / f"{crd}.txt.gz"
            if not p.exists():
                continue
            row = parse(gzip.open(p, "rt").read())
            row.update(crd=crd, crs_url=URL.format(crd), fetched=fetched[crd])
            w.writerow([_cell(row[c]) for c in COLS])
            n += 1
    tmp.rename(out)
    print(f"{n:,} firms -> {out}")
    return out


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ap.add_argument("--data", default=str(ROOT / "data"), help="data root (raw/ and outputs live here)")
    f = sub.add_parser("fetch")
    f.add_argument("--feeds", nargs="*")
    f.add_argument("--date", default=dt.date.today().isoformat())
    f.add_argument("--limit", type=int)
    f.add_argument("--sample", type=int)
    f.add_argument("--rate", type=float, default=3.0)
    b = sub.add_parser("build")
    b.add_argument("--date", default=dt.date.today().isoformat())
    a = ap.parse_args(argv)
    data = Path(a.data)
    raw = data / "raw" / "form_crs" / a.date
    if a.cmd == "fetch":
        fetch(a.feeds or newest_feeds(data / "raw"), raw, a.limit, a.sample, a.rate)
    else:
        build(raw, data / "form_crs" / a.date)


if __name__ == "__main__":
    main()
