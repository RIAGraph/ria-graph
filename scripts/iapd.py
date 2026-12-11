"""IAPD and SEC firm-file plumbing: download and parse the IAPD compilation feeds, rep job histories, firm headcount
over time, voluntary moves vs firm-level transfers, and the SEC monthly RIA files (firm AUM and staff history).

Subcommands
  snapshot      download today's IAPD feeds, parse every rep, write data/iapd/<date>/reps.jsonl.gz; if an earlier
                snapshot exists, also movers.csv (reps who changed firm) and alerts.csv (colleagues they left behind)
  firm-history  download one SEC monthly RIA file per quarter into a firm AUM/headcount cache

The SEC needs a declared User-Agent: set SEC_UA in the environment, e.g. "YourCompany you@yourcompany.com".
"""
import argparse
import bisect
import collections
import csv
import datetime as dt
import gzip
import io
import json
import math
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAP_DIR = ROOT / "data" / "iapd"
FIRM_HIST_CACHE = ROOT / "data" / "raw" / "sec_ria_history" / "firm_history.json.gz"
IAPD_BASE = "https://reports.adviserinfo.sec.gov/reports/CompilationReports/"
SEC_RIA_PAGE = ("https://www.sec.gov/data-research/sec-markets-data/"
                "information-about-registered-investment-advisers-exempt-reporting-advisers")
WIREHOUSE = {"149777", "7691", "8174", "19616"}  # Morgan Stanley, Merrill, UBS, Wells Fargo Clearing
MOVE_WINDOW_DAYS = 365
MAX_ALERT_BRANCH = 50  # at bigger branches one departure says little about the rest


def ym(d):
    return d.year * 12 + d.month - 1


# --- feed parsing --------------------------------------------------------------

def _mmyyyy(s):
    return f"{s[-4:]}-{s[:2]}-01" if s and len(s) == 7 else None


def parse_indvl(el):
    """One <Indvl> element -> plain dict (JSON-able)."""
    spells = [[p.get("orgPK"), p.get("regBeginDt"), p.get("regEndDt")] for p in el.findall("PrevRgstns/PrevRgstn")
              if p.get("regBeginDt")]
    branch = {}
    for e in el.findall("CrntEmps/CrntEmp"):
        dts = sorted(r.get("stDt") for r in e.findall("CrntRgstns/CrntRgstn") if r.get("stDt"))
        if dts:
            spells.append([e.get("orgPK"), dts[0], None])
        b = e.find("BrnchOfLocs/BrnchOfLoc")
        src = b if b is not None else e
        branch[e.get("orgPK")] = [(src.get("city") or "").strip().upper(), (src.get("state") or "").strip().upper()]
    exams = el.findall("Exms/Exm")
    dates = [s[1] for s in spells] + [x.get("exmDt") for x in exams if x.get("exmDt")]
    dates += [d for d in (_mmyyyy(h.get("fromDt")) for h in el.findall("EmpHss/EmpHs")) if d]
    return {"crd": el.find("Info").get("indvlPK"), "spells": spells, "branch": branch,
            "exams": sorted({x.get("exmCd") for x in exams if x.get("exmCd")}), "first": min(dates) if dates else None}


def iter_feed(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        for name in sorted(zf.namelist()):
            for _, el in ET.iterparse(zf.open(name)):
                if el.tag == "Indvl":
                    yield parse_indvl(el)
                    el.clear()


@dataclass
class Rep:
    crd: str
    spells: list  # [(firm, begin date, end date|None)]
    first: date
    exams: set = field(default_factory=set)
    branch: dict = field(default_factory=dict)  # firm -> (city, state), current employers only


def rep_from_json(d):
    sp = [(f, date.fromisoformat(b), date.fromisoformat(e) if e else None) for f, b, e in d["spells"]]
    if not sp:
        return None
    first = date.fromisoformat(d["first"]) if d.get("first") else min(b for _, b, _ in sp)
    return Rep(d["crd"], sp, first, set(d["exams"]), {k: tuple(v) for k, v in d["branch"].items()})


# --- history: moves, headcount, mass transfers ---------------------------------

@dataclass(frozen=True)
class Move:
    crd: str
    src: str
    dst: str
    when: date


def _active(spells, t):
    return {f for f, b, e in spells if b <= t and (e is None or e > t)}


def find_moves(reps):
    """A move: a spell at firm A ends and a spell at a new firm B starts from 60 days before to a year after."""
    out = []
    for r in reps:
        for f, b, e in r.spells:
            if e is None:
                continue
            others = [s for s in r.spells if s[0] != f]
            held = _active(others, e - timedelta(days=60))
            nxt = [(g, b2) for g, b2, _ in others
                   if g not in held and e - timedelta(days=60) <= b2 <= e + timedelta(days=MOVE_WINDOW_DAYS)]
            if nxt:
                g, _ = min(nxt, key=lambda x: abs((x[1] - e).days))
                out.append(Move(r.crd, f, g, e))
    return out


class History:
    def __init__(self, reps, firm_hist=None):
        self.reps = reps
        self.firm_hist = {f: sorted(v.items()) for f, v in (firm_hist or {}).items()}
        delta = collections.defaultdict(collections.Counter)
        for r in reps:
            for f, b, e in r.spells:
                delta[f][ym(b)] += 1
                if e:
                    delta[f][ym(e)] -= 1
        self._hc = {}
        for f, dl in delta.items():
            months, run, cums = sorted(dl), 0, []
            for m in months:
                run += dl[m]
                cums.append(run)
            self._hc[f] = (months, cums)
        self.moves = find_moves(reps)
        grp = collections.Counter((m.src, m.dst, ym(m.when)) for m in self.moves)
        self.mass = set()
        for (s, d, mo), n in grp.items():
            size = self.headcount(s, mo - 1)
            if n >= 5 and size >= 10 and n / size >= 0.5:
                self.mass.add((s, d, mo))
        self.mass_firm_month = {(s, mo) for s, _, mo in self.mass}
        self.voluntary = [m for m in self.moves if (m.src, m.dst, ym(m.when)) not in self.mass]
        self.dep = collections.defaultdict(collections.Counter)
        self.arr = collections.defaultdict(collections.Counter)
        self.by_rep = collections.defaultdict(list)
        for m in self.voluntary:
            self.dep[m.src][ym(m.when)] += 1
            self.arr[m.dst][ym(m.when)] += 1
            self.by_rep[m.crd].append(m)
        self.mass_by_firm = collections.defaultdict(list)
        for s, d, mo in self.mass:
            self.mass_by_firm[s].append(mo)
            self.mass_by_firm[d].append(mo)

    def headcount(self, firm, month):
        months, cums = self._hc.get(firm, ([], []))
        i = bisect.bisect_right(months, month) - 1
        return cums[i] if i >= 0 else 0

    def _firm_hist_at(self, firm, month):
        rows = self.firm_hist.get(firm)
        if not rows:
            return None, None
        i = bisect.bisect_right(rows, (month, (math.inf, math.inf))) - 1
        if i < 0:
            return None, None
        cur = rows[i]
        j = bisect.bisect_right(rows, (cur[0] - 12, (math.inf, math.inf))) - 1
        return cur[1], (rows[j][1] if j >= 0 else None)


# --- monthly snapshot diff -------------------------------------------------------

def snapshot(reps_json):
    """crd -> {"firms": current firms, "branch": {firm: (city, state)}} from parsed feed dicts."""
    return {d["crd"]: {"firms": {f for f, _, e in d["spells"] if e is None},
                       "branch": {k: tuple(v) for k, v in d["branch"].items()}} for d in reps_json}


def diff_snapshots(prev, cur):
    """Reps who changed firm since the last feed, and the colleagues they left behind at the same branch."""
    movers, left = [], collections.defaultdict(list)
    for crd, p in prev.items():
        c = cur.get(crd)
        if not c or not p["firms"] or not c["firms"] or p["firms"] & c["firms"]:
            continue
        for src in sorted(p["firms"]):
            city, state = p["branch"].get(src, ("", ""))
            movers.append({"crd": crd, "from_firm": src, "to_firm": sorted(c["firms"])[0], "branch_city": city,
                           "branch_state": state})
            left[(src, city, state)].append(crd)
    size = collections.Counter((f, *p["branch"].get(f, ("", ""))) for p in prev.values() for f in p["firms"])
    alerts = []
    for crd, c in cur.items():
        for f in sorted(c["firms"]):
            key = (f, *c["branch"].get(f, ("", "")))
            if key in left and crd in prev and f in prev[crd]["firms"] and size[key] <= MAX_ALERT_BRANCH:
                alerts.append({"crd": crd, "firm": f, "branch_city": key[1], "branch_state": key[2], "branch_size": size[key],
                               "colleagues_left": len(left[key]), "left_crds": ";".join(sorted(left[key]))})
    return sorted(movers, key=lambda x: x["crd"]), sorted(alerts, key=lambda x: (-x["colleagues_left"], x["crd"]))


# --- SEC monthly RIA firm files --------------------------------------------------

def _num(s):
    s = (s or "").replace(",", "").replace("$", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def read_sec_ria_rows(reader):
    """DictReader over a SEC monthly RIA CSV -> {firm_crd: (aum_millions, employees|None)}."""
    cols = reader.fieldnames or []
    crd_c = next((c for c in cols if c.strip().startswith("Organization CRD")), None)
    if crd_c is None:  # e.g. the Jan 2019 shutdown placeholder
        return {}
    aum_c = next((c for c in cols if c.strip().startswith(("5F(2)(c)", "5F2c"))), None)
    emp_c = next((c for c in cols if c.strip().startswith(("5B(1)", "5B1"))), None)
    out = {}
    for r in reader:
        aum = _num(r.get(aum_c)) if aum_c else None
        crd = (r.get(crd_c) or "").strip()
        if crd and aum is not None:
            emp = _num(r.get(emp_c)) if emp_c else None
            out[crd] = (aum / 1e6, int(emp) if emp is not None else None)
    return out


class _Rows:
    def __init__(self, fieldnames, rows):
        self.fieldnames, self._rows = fieldnames, rows

    def __iter__(self):
        return iter(self._rows)


def firm_file_rows(zip_path):
    """Rows (dicts) from a SEC monthly RIA zip: comma or pipe text (2007-) or xlsx (around 2011-2018)."""
    if str(zip_path).lower().endswith(".xlsx"):
        name, data = str(zip_path), Path(zip_path).read_bytes()
    else:
        with zipfile.ZipFile(zip_path) as zf:
            name = next(n for n in zf.namelist() if n.lower().endswith((".csv", ".txt", ".xlsx")))
            data = zf.read(name)
    if name.lower().endswith(".xlsx"):
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(data), read_only=True).worksheets[0]
        it = ws.iter_rows(values_only=True)
        head = [str(h or "").strip() for h in next(it)]
        return _Rows(head, [{h: ("" if v is None else str(v)) for h, v in zip(head, row)} for row in it])
    text = data.decode("latin-1")
    first = text.split("\n", 1)[0]
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter="|" if first.count("|") > first.count(",") else ",")
    return _Rows(reader.fieldnames, list(reader))


def _sec_get(url):
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=300)


def sec_ria_file_month(href):
    """ia120126.zip / ia110226-registered.zip / ia11022026.zip -> (year, month); None for exempt files."""
    name = href.rsplit("/", 1)[-1]
    if "exempt" in name:
        return None
    m = re.match(r"ia(\d{6,8})", name)
    if not m:
        return None
    dg = m.group(1)
    yy = int(dg[4:])
    return (yy + 2000 if yy < 100 else yy), int(dg[:2])


def firm_history(months_wanted=(1, 4, 7, 10), first_year=2014):
    """Download one registered-RIA file per quarter (cached) and build {firm: {ym: (aum_m, employees)}}."""
    raw = FIRM_HIST_CACHE.parent
    raw.mkdir(parents=True, exist_ok=True)
    html = _sec_get(SEC_RIA_PAGE).read().decode("utf-8", "replace")
    picks = {}
    for href in re.findall(r'href="([^"]+\.(?:zip|xlsx))"', html):
        ymo = sec_ria_file_month(href)
        if ymo and ymo[0] >= first_year and ymo[1] in months_wanted and ymo not in picks:
            picks[ymo] = href if href.startswith("http") else "https://www.sec.gov" + href
    hist = collections.defaultdict(dict)
    for (y, mo), url in sorted(picks.items()):
        dest = raw / url.rsplit("/", 1)[-1]
        if not dest.exists():
            dest.write_bytes(_sec_get(url).read())
        for crd, v in read_sec_ria_rows(firm_file_rows(dest)).items():
            hist[crd][ym(date(y, mo, 1))] = v
        print(f"firm history {y}-{mo:02d}: {sum(1 for v in hist.values() if ym(date(y, mo, 1)) in v):,} firms")
    with gzip.open(FIRM_HIST_CACHE, "wt") as fh:
        json.dump({f: {str(k): v for k, v in d.items()} for f, d in hist.items()}, fh)
    return hist


def load_firm_history():
    if not FIRM_HIST_CACHE.exists():
        return {}
    with gzip.open(FIRM_HIST_CACHE, "rt") as fh:
        return {f: {int(k): tuple(v) for k, v in d.items()} for f, d in json.load(fh).items()}


def _write_csv(path, rows, cols=None):
    rows = list(rows)
    cols = cols or (list(rows[0].keys()) if rows else [])
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def latest_snapshot_dir(before=None):
    dirs = sorted(p for p in SNAP_DIR.glob("20*") if (p / "reps.jsonl.gz").exists() and (before is None or p.name < before))
    return dirs[-1] if dirs else None


def fetch_iapd(dest_dir):
    """Download today's IAPD individuals + firm feeds. Returns {label: path}."""
    manifest = json.loads(_sec_get(IAPD_BASE + "CompilationReports.manifest.json").read().decode())
    want = {"IA_INDVL_Feed": "iapd_individuals", "IA_FIRM_SEC_Feed": "iapd_firms_sec", "IA_FIRM_STATE_Feed": "iapd_firms_state"}
    dest_dir.mkdir(parents=True, exist_ok=True)
    got = {}
    for f in manifest["files"]:
        for prefix, label in want.items():
            if f["name"].startswith(prefix):
                dest = dest_dir / f"{label}__{f['name']}"
                if not dest.exists():
                    tmp = dest.with_suffix(dest.suffix + ".part")
                    with _sec_get(IAPD_BASE + f["name"]) as r, open(tmp, "wb") as out:
                        while chunk := r.read(1 << 20):
                            out.write(chunk)
                    tmp.rename(dest)
                got[label] = dest
    return got


def take_snapshot(feed=None, as_of=None):
    as_of = as_of or dt.date.today().isoformat()
    if feed is None:
        feed = fetch_iapd(ROOT / "data" / "raw" / as_of)["iapd_individuals"]
    out = SNAP_DIR / as_of
    out.mkdir(parents=True, exist_ok=True)
    parsed = list(iter_feed(feed))
    with gzip.open(out / "reps.jsonl.gz", "wt") as fh:
        for d in parsed:
            fh.write(json.dumps(d) + "\n")
    summary = {"as_of": as_of, "feed": str(feed), "reps": len(parsed)}
    prev_dir = latest_snapshot_dir(before=as_of)
    if prev_dir:
        with gzip.open(prev_dir / "reps.jsonl.gz", "rt") as fh:
            prev = snapshot(json.loads(line) for line in fh)
        movers, alerts = diff_snapshots(prev, snapshot(parsed))
        _write_csv(out / "movers.csv", movers, ["crd", "from_firm", "to_firm", "branch_city", "branch_state"])
        _write_csv(out / "alerts.csv", alerts, ["crd", "firm", "branch_city", "branch_state", "branch_size",
                                                "colleagues_left", "left_crds"])
        summary.update(previous=prev_dir.name, movers=len(movers), alerts=len(alerts))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--feed", help="use this IAPD individuals zip instead of downloading")
    s.add_argument("--as-of", help="feed date YYYY-MM-DD (default today)")
    sub.add_parser("firm-history")
    args = ap.parse_args(argv)
    if args.cmd == "snapshot":
        take_snapshot(args.feed, args.as_of)
    else:
        firm_history()


if __name__ == "__main__":
    main()
