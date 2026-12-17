"""SEC enforcement actions: litigation releases and administrative proceedings, matched to firms and reps.

Source: the SEC's public listings (www.sec.gov/enforcement-litigation/litigation-releases and
.../administrative-proceedings, 100 per page by year) and the text of each release: the litigation release page, or
the order PDF for administrative proceedings under the Advisers Act ("IA-" release numbers) and for any proceeding whose
respondent has a registered firm's exact name. Needs SEC_UA (declared User-Agent); stays at RATE requests/second.
robots.txt allows these paths.

Matching is conservative (a wrong match is worse than none). method:
  crd_in_text  the release text gives a CRD number ("CRD No. 1234567") and the firm's or rep's registered name
               (last name for a rep, the name without its legal suffix for a firm) appears just before it
  role: respondent when the firm or rep is named in the listing title, else mentioned (e.g. a barred rep's
  former employer, which is named with its CRD but not charged)
  name_state   whole pieces of the title (split at commas, semicolons and "and") make exactly the legal or business
               name of one registered firm (no other
               firm, current or since 2011, has that name), the name looks like a business, and the release text
               names the firm's home state

  fetch [--since 2015] [--raw data/raw/sec_actions]          listings + texts (resumable; the current year refetched)
  build [--raw data/raw/sec_actions] [--feeds data/raw/<date>] [--bulk data/raw/adv_bulk] [--out data/sec_actions]
  -> data/sec_actions/<today>/sec_actions.csv.gz         one row per release
     data/sec_actions/<today>/sec_action_matches.csv.gz  release_no -> firm_crd / crd, with method
"""

import argparse
import csv
import gzip
import html as htmlmod
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://www.sec.gov"
LISTING = {"litigation": BASE + "/enforcement-litigation/litigation-releases?year={year}&month=All&page={page}",
           "administrative": BASE + "/enforcement-litigation/administrative-proceedings?year={year}&month=All&page={page}"}
RATE = 2.5  # requests per second (the SEC allows 10; other jobs may share the budget)

STATES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
          "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
          "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
          "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
          "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
          "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
          "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
          "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
          "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
          "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico"}

# --- parsing ------------------------------------------------------------------------------------------------------

ROW_RE = re.compile(r'<tr class="pr-list-page-row">(.*?)</tr>', re.S)
TIME_RE = re.compile(r'<time datetime="(\d{4}-\d{2}-\d{2})')
LINK_RE = re.compile(r"class='release-view__respondents'><a href='([^']+)'>(.*?)</a>", re.S)
FIELD_RE = r'view-table_subfield_{}">.*?<span class="view-table_subfield_value">(.*?)</span>'


def _clean(s):
    return " ".join(htmlmod.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def parse_listing(page, kind):
    """One listing page -> ([{date, kind, release_no, title, file_no, url}], has_next_page)."""
    rows = []
    for m in ROW_RE.finditer(page):
        r = m.group(1)
        link, d = LINK_RE.search(r), TIME_RE.search(r)
        if not link or not d:
            continue
        rel = re.search(FIELD_RE.format("release_number"), r, re.S)
        fno = re.search(FIELD_RE.format("file_number"), r, re.S)
        url = htmlmod.unescape(link.group(1))
        rows.append({"date": d.group(1), "kind": kind, "release_no": _clean(rel.group(1)) if rel else "",
                     "title": _clean(link.group(2)), "file_no": _clean(fno.group(1)) if fno else "",
                     "url": url if url.startswith("http") else BASE + url})
    return rows, 'rel="next"' in page


def is_advisers_act(release_no):
    return any(p.strip().upper().startswith("IA-") for p in release_no.split(","))


def body_text(page):
    """The release text of a litigation release page."""
    i = page.find("field--name-body")
    if i < 0:
        return ""
    start = page.find(">", i) + 1
    end = min(x for x in (page.find("Return to top", start), page.find("<footer", start), len(page)) if x >= 0)
    return _clean(page[start:end].replace("</p>", "\n"))


SUFFIX = {"LLC": "LLC", "L L C": "LLC", "INCORPORATED": "INC", "INC": "INC", "CORPORATION": "CORP", "CORP": "CORP",
          "COMPANY": "CO", "CO": "CO", "LIMITED": "LTD", "LTD": "LTD", "L P": "LP", "LP": "LP", "LLP": "LLP",
          "L L P": "LLP", "PLLC": "PLLC", "PC": "PC", "P C": "PC", "NA": "NA", "N A": "NA"}
LEGAL = {"LLC", "INC", "CORP", "CO", "LTD", "LP", "LLP", "PLLC", "PC", "NA"}
BUSINESS_WORD = re.compile(r"ADVIS|CAPITAL|MANAGEMENT|INVEST|WEALTH|FINANCIAL|ASSET|PARTNERS|SECURITIES|FUND|"
                           r"GROUP|TRUST|PLANNING|HOLDINGS|EQUITY|BANK|ADVISORS|COUNSEL")


def norm_name(name):
    s = htmlmod.unescape(name).upper().replace("&", " AND ")
    s = re.sub(r"(?<=\b[A-Z])\.(?=[A-Z]\b)", " ", s)  # L.L.C. -> L L C., L.P. -> L P.
    s = re.sub(r"[^A-Z0-9 ]+", " ", s)
    s = " ".join(s.split())
    s = re.sub(r"^THE ", "", s)
    for long, short in sorted(SUFFIX.items(), key=lambda kv: -len(kv[0])):
        s = re.sub(rf"\b{long}$", short, s)
    return s


def strip_legal(n):
    """Normalized name without a trailing legal suffix ('ACME ADVISORS LLC' -> 'ACME ADVISORS')."""
    parts = n.split()
    return " ".join(parts[:-1]) if len(parts) > 1 and parts[-1] in LEGAL else n


def looks_like_business(n):
    parts = n.split()
    return len(parts) >= 2 and (parts[-1] in LEGAL or bool(BUSINESS_WORD.search(n)))


def match_key(name):
    """norm_name without the word AND: the SEC writes "Pierce, Fenner & Smith" and "Pierce and Fenner & Smith"."""
    return " ".join(t for t in norm_name(name).split() if t != "AND")


def title_keys(title, max_pieces=8):
    """match_key of every run of consecutive pieces of a listing title (pieces are split at commas, semicolons and
    "and"), so a firm name matches only whole pieces, however the SEC punctuated it."""
    t = re.sub(r"^(SEC|Securities and Exchange Commission)\s+v\.?\s+", "", title.strip(), flags=re.I)
    t = re.sub(r"\s*\([^)]*\)", "", t)
    t = re.sub(r",?\s+(et al\.?|Defendants?|Respondents?)\s*$", "", t, flags=re.I).strip(" ,")
    parts = re.split(r"(\s*[,;]\s*(?:and\s+)?|\s+and\s+)", t)
    pieces, glued = [], []  # glued[i]: piece i follows a lone word joined by a bare "and" ("Smith and Jones LLC")
    for i in range(0, len(parts), 2):
        k = match_key(parts[i])
        if not k:
            continue
        glued.append(bool(pieces) and len(pieces[-1].split()) == 1 and pieces[-1] not in LEGAL | {"JR", "SR", "II",
                     "III", "IV"} and parts[i - 1].strip() == "and")
        pieces.append(k)
    keys = set()
    for a in range(len(pieces)):
        if glued[a]:
            continue
        for b in range(a + 1, min(len(pieces), a + max_pieces) + 1):
            k = norm_name(" ".join(pieces[a:b]))  # re-normalize so a split-off suffix ("INCORPORATED") is shortened
            keys.add(k)
    return keys


CRD_RE = re.compile(r"CRD\s*(?:No\.?|Number|#)\s*:?\s*(\d{1,8})", re.I)


def crd_mentions(text):
    """[(crd, offset of the match)] for every 'CRD No. 123' style mention."""
    return [(int(m.group(1)), m.start()) for m in CRD_RE.finditer(text)]


# --- matching -----------------------------------------------------------------------------------------------------

@dataclass
class Index:
    firms: dict  # crd -> {"names": {raw names}, "state": "NY"}
    people: dict  # crd -> "FIRST LAST"
    by_name: dict = field(default_factory=dict)

    def __post_init__(self):
        for crd, f in self.firms.items():
            for n in f["names"]:
                k = match_key(n)
                if looks_like_business(norm_name(n)):
                    self.by_name.setdefault(k, set()).add(crd)


def _near(text, pos, needle, window=250):
    return needle and needle in norm_name(text[max(0, pos - window):pos])


def match_action(action, text, idx):
    """[{firm_crd, crd, method, role}] for one release. role: respondent (named in the listing title) or mentioned
    (only in the text, e.g. a rep's former employer)."""
    title = norm_name(action.get("title", ""))
    out = []
    for crd, pos in crd_mentions(text):
        c = str(crd)
        if c in idx.firms:
            names = {strip_legal(norm_name(n)) for n in idx.firms[c]["names"]}
            near = [n for n in names if len(n) >= 4 and _near(text, pos, n)]
            if near:
                role = "respondent" if any(n in title for n in names if len(n) >= 4) else "mentioned"
                out.append({"firm_crd": c, "crd": "", "method": "crd_in_text", "role": role})
                continue
        if c in idx.people:
            last = (norm_name(idx.people[c]).split() or [""])[-1]
            if len(last) >= 2 and re.search(rf"\b{re.escape(last)}\b", norm_name(text[max(0, pos - 250):pos])):
                role = "respondent" if re.search(rf"\b{re.escape(last)}\b", title) else "mentioned"
                out.append({"firm_crd": "", "crd": c, "method": "crd_in_text", "role": role})
    for key in title_keys(action.get("title", "")):
        crds = idx.by_name.get(key, set())
        if len(crds) != 1:
            continue
        c = next(iter(crds))
        st = STATES.get(idx.firms[c].get("state") or "")
        if st and re.search(rf"\b{re.escape(st)}\b", text):
            out.append({"firm_crd": c, "crd": "", "method": "name_state", "role": "respondent"})
    best = {}
    for m in out:  # one row per firm/rep; a respondent role wins over a mention
        k = (m["firm_crd"], m["crd"])
        if k not in best or (best[k]["role"] == "mentioned" and m["role"] == "respondent"):
            best[k] = m
    return list(best.values())


def load_index(feed_dir, bulk_dir=None, people_json=None):
    """Firm names + home state from the IAPD firm feeds (and every name in the SEC bulk Form ADV data since 2011),
    rep names from the events snapshot."""
    firms = {}
    for path in sorted(Path(feed_dir).glob("iapd_firms_*.xml.gz")):
        with gzip.open(path, "rb") as fh:
            for _, el in ET.iterparse(fh):
                if el.tag == "Firm":
                    info, addr = el.find("Info"), el.find("MainAddr")
                    f = firms.setdefault(info.get("FirmCrdNb"), {"names": set(), "state": ""})
                    f["names"] |= {n for n in (info.get("BusNm"), info.get("LegalNm")) if n}
                    f["state"] = (addr.get("State") if addr is not None else "") or f["state"]
                    el.clear()
    if bulk_dir:
        for z in sorted(Path(bulk_dir).glob("adv-filing-data-*.zip")):
            with zipfile.ZipFile(z) as zf:
                for name in zf.namelist():
                    if re.search(r"/(IA_ADV_Base_A|ERA_ADV_Base)_[^/]*\.csv$", name):
                        with zf.open(name) as fh:
                            for r in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1", newline="")):
                                crd = (r.get("1E1") or "").strip()
                                if not crd:
                                    continue
                                f = firms.setdefault(crd, {"names": set(), "state": ""})
                                f["names"] |= {n.strip() for n in (r.get("1A"), r.get("1B1")) if n and n.strip()}
                                f["state"] = f["state"] or (r.get("1F1-State") or "").strip()
    people = {}
    if people_json and Path(people_json).exists():
        with gzip.open(people_json, "rt") as fh:
            people = {crd: p.get("name") or "" for crd, p in json.load(fh).items()}
    return Index(firms, people)


# --- fetch --------------------------------------------------------------------------------------------------------

class Fetcher:
    def __init__(self, ua, rate=RATE):
        self.ua, self.gap, self.last = ua, 1.0 / rate, 0.0

    def get(self, url, tries=4):
        for i in range(tries):
            wait = self.gap - (time.monotonic() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept-Encoding": "identity"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if i == tries - 1:
                    raise
                time.sleep(5 * (i + 1))
            except (urllib.error.URLError, TimeoutError):
                if i == tries - 1:
                    raise
                time.sleep(5 * (i + 1))
        return None


def _slug(release_no):
    return re.sub(r"[^A-Za-z0-9-]+", "_", release_no.split(",")[0].strip()) or "unknown"


def pdf_text(data):
    with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
        fh.write(data)
        fh.flush()
        r = subprocess.run(["pdftotext", "-q", fh.name, "-"], capture_output=True, timeout=120)
    return " ".join(r.stdout.decode("utf-8", "replace").split())


def read_listings(raw):
    acts = {}
    for p in sorted((Path(raw) / "listings").glob("*.html")):
        kind = p.name.split("-")[0]
        for r in parse_listing(p.read_text(errors="replace"), kind)[0]:
            acts.setdefault((r["kind"], r["release_no"] or r["url"]), r)
    return list(acts.values())


def fetch(raw, since=2015, today=None, names=None, log=print):
    """Download listing pages, then the text of litigation releases and of the administrative proceedings worth
    reading (Advisers Act releases, and any whose respondent is a registered firm's exact name in `names`)."""
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    raw, today = Path(raw), today or date.today()
    (raw / "listings").mkdir(parents=True, exist_ok=True)
    f = Fetcher(ua)
    for kind, tmpl in LISTING.items():
        for year in range(since, today.year + 1):
            page = 0
            while True:
                p = raw / "listings" / f"{kind}-{year}-{page}.html"
                if not p.exists() or year >= today.year:
                    body = f.get(tmpl.format(year=year, page=page))
                    p.write_bytes(body or b"")
                rows, more = parse_listing(p.read_text(errors="replace"), kind)
                log(f"{kind} {year} page {page}: {len(rows)}")
                if not more or not rows:
                    break
                page += 1
    names = names or set()
    todo = []
    for a in read_listings(raw):
        if a["kind"] == "litigation" or is_advisers_act(a["release_no"]) or  bool(
                title_keys(a["title"]) & names):
            out = raw / "text" / a["kind"] / f"{_slug(a['release_no'])}.txt.gz"
            if not out.exists():
                todo.append((a, out))
    log(f"texts to fetch: {len(todo)}")
    for i, (a, out) in enumerate(todo):
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            body = f.get(a["url"])
        except Exception as e:  # noqa: BLE001 - one bad release should not stop the run
            log(f"failed {a['url']}: {e}")
            continue
        if body is None:
            text = ""
        elif a["url"].lower().endswith(".pdf"):
            text = pdf_text(body)
        else:
            text = body_text(body.decode("utf-8", "replace"))
        with gzip.open(out, "wt") as fh:
            fh.write(text)
        if i % 200 == 0:
            log(f"texts {i}/{len(todo)}")


# --- build --------------------------------------------------------------------------------------------------------

ACT_COLS = ["release_no", "date", "kind", "title", "file_no", "advisers_act", "url", "has_text"]
MATCH_COLS = ["release_no", "date", "firm_crd", "crd", "method", "role"]


def build(raw, out_root, idx, today=None):
    raw = Path(raw)
    out = Path(out_root) / (today or date.today().isoformat())
    out.mkdir(parents=True, exist_ok=True)
    acts = sorted(read_listings(raw), key=lambda a: (a["date"], a["release_no"]), reverse=True)
    n_match, methods = 0, {}
    with gzip.open(out / "sec_actions.csv.gz", "wt", newline="") as fa, \
            gzip.open(out / "sec_action_matches.csv.gz", "wt", newline="") as fm:
        wa, wm = csv.writer(fa), csv.writer(fm)
        wa.writerow(ACT_COLS)
        wm.writerow(MATCH_COLS)
        for a in acts:
            tp = raw / "text" / a["kind"] / f"{_slug(a['release_no'])}.txt.gz"
            text = ""
            if tp.exists():
                with gzip.open(tp, "rt") as fh:
                    text = fh.read()
            wa.writerow([a["release_no"], a["date"], a["kind"], a["title"], a["file_no"],
                         "true" if is_advisers_act(a["release_no"]) else "false", a["url"],
                         "true" if text else "false"])
            if not text:
                continue
            for m in match_action(a, text, idx):
                wm.writerow([a["release_no"], a["date"], m["firm_crd"], m["crd"], m["method"], m["role"]])
                n_match += 1
                methods[m["method"]] = methods.get(m["method"], 0) + 1
    summary = {"actions": len(acts), "with_text": sum(1 for a in acts if (
        raw / "text" / a["kind"] / f"{_slug(a['release_no'])}.txt.gz").exists()), "matches": n_match,
        "methods": methods}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "build"):
        s = sub.add_parser(name)
        s.add_argument("--raw", default=str(ROOT / "data" / "raw" / "sec_actions"))
        s.add_argument("--feeds", help="dir holding iapd_firms_*.xml.gz (default: newest data/raw/<date>)")
        s.add_argument("--bulk", default=str(ROOT / "data" / "raw" / "adv_bulk"))
        s.add_argument("--people", default=str(ROOT / "data" / "events" / "snapshot" / "people.json.gz"))
        if name == "fetch":
            s.add_argument("--since", type=int, default=2015)
        else:
            s.add_argument("--out", default=str(ROOT / "data" / "sec_actions"))
    args = ap.parse_args(argv)
    feeds = Path(args.feeds) if args.feeds else max(
        (p.parent for p in (ROOT / "data" / "raw").glob("20*/iapd_firms_sec__*.xml.gz")), default=None)
    if not feeds:
        raise SystemExit("no IAPD firm feeds found; run scripts/iapd.py snapshot first")
    idx = load_index(feeds, args.bulk if Path(args.bulk).exists() else None, args.people)
    if args.cmd == "fetch":
        fetch(args.raw, since=args.since, names=set(idx.by_name))
    else:
        build(args.raw, args.out, idx)


if __name__ == "__main__":
    main()
