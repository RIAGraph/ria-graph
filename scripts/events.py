"""Daily events feed from the IAPD compilation feeds.

Each run reads today's IAPD feeds (SEC firms incl. ERAs, state firms, individuals) and finds:
  dated events in the feed itself (new since the last run, keyed by type/subject/firm/date):
    new_registration   a firm's SEC or earliest state registration date
    advisor_move       a registration at one firm ended and one at another began within MOVE_DAYS
    advisor_join       a new registration with no matching departure
    advisor_departure  a registration that ended with no matching join
  diff events against the last snapshot (dated the run day):
    withdrawal, switch_to_sec, switch_to_state, era_to_ria, name_change, aum_change (new filing, |change| >= 25%),
    left_industry (an advisor no longer in the feed)

Outputs: data/events/<date>/events.csv (new today), data/events/events_all.csv.gz (every event so far),
data/events/snapshot/{firms,people}.json.gz + date.txt. Raw feeds go to data/raw/events_tmp/ and are deleted.

  run [--feeds DIR] [--date YYYY-MM-DD] [--keep-raw]
The first run has no snapshot: it records dated events since BACKFILL_SINCE and no diff events.
"""
import argparse
import csv
import gzip
import json
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import iapd as lm  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EV_DIR = ROOT / "data" / "events"
SNAP = EV_DIR / "snapshot"
ALL = EV_DIR / "events_all.csv.gz"
TMP = ROOT / "data" / "raw" / "events_tmp"
MOVE_DAYS = 90
LOOKBACK_DAYS = 120  # filings land late: re-scan this far back each run, new keys only
BACKFILL_SINCE = "2025-01-01"
AUM_JUMP = 0.25
LIVE_REG = ("APPROVED", "ACTIVE")
FIELDS = ["date", "type", "subject_crd", "subject_name", "firm_crd", "firm_name", "from_crd", "from_name",
          "city", "state", "detail"]


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _int(s):
    x = _num(s)
    return int(x) if x is not None else None


def _a(el, k):
    return (el.get(k) or "").strip() if el is not None else ""


def parse_firms(path, feed):
    """IAPD firm feed (.xml.gz) -> {crd: {name, kind sec|era|state, reg_dt, filed, aum_m, staff, advisors, city, state,
    country, mail_state, reg_states}}. reg_states: state regulators with a live registration (for SEC firms these
    are notice filings, not offices)."""
    out = {}
    with gzip.open(path) as fh:
        for _, el in ET.iterparse(fh):
            if el.tag != "Firm":
                continue
            info, addr, mail = el.find("Info"), el.find("MainAddr"), el.find("MailingAddr")
            if feed == "sec":
                rg = el.find("Rgstn")
                kind = "era" if rg is not None and rg.get("FirmType") == "ERA" else "sec"
                reg_dt = rg.get("Dt") if rg is not None else None
            else:
                kind = "state"
                dts = sorted(r.get("Dt") for r in el.findall("StateRgstn/Rgltrs/Rgltr") if r.get("Dt"))
                reg_dt = dts[0] if dts else None
            fil = el.find("Filing")
            p1 = el.find("FormInfo/Part1A")

            def attr(tag, k, p1=p1):
                x = p1.find(tag) if p1 is not None else None
                return x.get(k) if x is not None else None
            aum = _num(attr("Item5F", "Q5F2C"))
            out[info.get("FirmCrdNb")] = {
                "name": (info.get("BusNm") or info.get("LegalNm") or "").strip(), "kind": kind, "reg_dt": reg_dt,
                "filed": fil.get("Dt") if fil is not None else None, "aum_m": aum / 1e6 if aum is not None else None,
                "staff": _int(attr("Item5A", "TtlEmp")), "advisors": _int(attr("Item5B", "Q5B1")),
                "city": _a(addr, "City"), "state": _a(addr, "State"),
                # IAPD withholds a main office that is a private residence; these back the release's state fallback
                "country": _a(addr, "Cntry") or _a(mail, "Cntry"),
                "mail_state": _a(mail, "State") if _a(mail, "Cntry") in ("", "United States") else "",
                "reg_states": sorted({r.get("Cd") for r in el.findall("StateRgstn/Rgltrs/Rgltr")
                                      if r.get("Cd") and r.get("St") in LIVE_REG})}
            el.clear()
    return out


def parse_people(zip_path):
    """IAPD individuals feed -> {crd: {name, cur: {firm: [start, orgNm]}, prev: [[firm, end, orgNm]]}}."""
    out = {}
    with zipfile.ZipFile(zip_path) as zf:
        for name in sorted(zf.namelist()):
            for _, el in ET.iterparse(zf.open(name)):
                if el.tag != "Indvl":
                    continue
                info = el.find("Info")
                cur = {}
                for e in el.findall("CrntEmps/CrntEmp"):
                    dts = sorted(r.get("stDt") for r in e.findall("CrntRgstns/CrntRgstn") if r.get("stDt"))
                    if dts:
                        cur[e.get("orgPK")] = [dts[0], (e.get("orgNm") or "").strip()]
                prev = [[p.get("orgPK"), p.get("regEndDt"), (p.get("orgNm") or "").strip()]
                        for p in el.findall("PrevRgstns/PrevRgstn") if p.get("regEndDt")]
                nm = " ".join(x for x in (info.get("firstNm"), info.get("lastNm")) if x)
                out[info.get("indvlPK")] = {"name": nm, "cur": cur, "prev": prev}
                el.clear()
    return out


def _ev(d, typ, subj, subj_name, firm="", firm_name="", **kw):
    e = dict.fromkeys(FIELDS, "")
    e.update(date=d, type=typ, subject_crd=subj, subject_name=subj_name, firm_crd=firm, firm_name=firm_name, **kw)
    return e


def _days(a, b):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def dated_events(firms, people, since):
    out = []
    for crd, f in firms.items():
        if f["kind"] != "era" and f.get("reg_dt") and f["reg_dt"] >= since:
            out.append(_ev(f["reg_dt"], "new_registration", crd, f["name"], crd, f["name"], city=f["city"],
                           state=f["state"], detail=f["kind"]))

    def fname(c, fallback):
        return firms[c]["name"] if c in firms else fallback
    for crd, p in people.items():
        joins = [(f, s, n) for f, (s, n) in p["cur"].items() if s >= since]
        deps = [(f, e, n) for f, e, n in p["prev"] if e >= since and f not in p["cur"]]
        used = set()
        for f, s, n in sorted(joins, key=lambda x: x[1]):
            match = [d for d in deps if d[0] != f and d not in used and _days(d[1], s) <= MOVE_DAYS]
            if match:
                d = min(match, key=lambda x: _days(x[1], s))
                used.add(d)
                fr = firms.get(f, {})
                out.append(_ev(s, "advisor_move", crd, p["name"], f, fname(f, n), from_crd=d[0],
                               from_name=fname(d[0], d[2]), city=fr.get("city", ""), state=fr.get("state", "")))
            else:
                out.append(_ev(s, "advisor_join", crd, p["name"], f, fname(f, n)))
        for d in deps:
            if d not in used:
                out.append(_ev(d[1], "advisor_departure", crd, p["name"], d[0], fname(d[0], d[2])))
    return out


def diff_firms(prev, cur, today):
    out = []
    for crd, p in prev.items():
        c = cur.get(crd)
        if c is None:
            out.append(_ev(today, "withdrawal", crd, p["name"], crd, p["name"], detail=p["kind"]))
            continue
        if p["kind"] != c["kind"]:
            typ = {("state", "sec"): "switch_to_sec", ("sec", "state"): "switch_to_state",
                   ("era", "sec"): "era_to_ria"}.get((p["kind"], c["kind"]))
            if typ:
                out.append(_ev(today, typ, crd, c["name"], crd, c["name"], detail=f"{p['kind']} -> {c['kind']}"))
        if p["name"] != c["name"]:
            out.append(_ev(today, "name_change", crd, c["name"], crd, c["name"], detail=f"{p['name']} -> {c['name']}"))
        a, b = p.get("aum_m"), c.get("aum_m")
        if a and b is not None and p.get("filed") != c.get("filed") and p["kind"] == c["kind"]:
            ch = b / a - 1
            if abs(ch) >= AUM_JUMP:
                out.append(_ev(today, "aum_change", crd, c["name"], crd, c["name"],
                               detail=f"{round(a, 1)} -> {round(b, 1)} ($M, {ch:+.0%}), ADV filed {c['filed']}"))
    return out


def diff_people(prev, cur, firms, today):
    out = []
    for crd, p in prev.items():
        if crd not in cur and p["cur"]:
            f, (_, n) = sorted(p["cur"].items(), key=lambda x: x[1][0])[-1]
            out.append(_ev(today, "left_industry", crd, p["name"], f, firms.get(f, {}).get("name", n)))
    return out


def _key(e):
    return (e["type"], e["subject_crd"], e["firm_crd"], e["date"])


def new_events(old, new):
    seen = {_key(e) for e in old}
    out = []
    for e in new:
        if _key(e) not in seen:
            seen.add(_key(e))
            out.append(e)
    return out


def _load(name):
    p = SNAP / name
    if not p.exists():
        return None
    with gzip.open(p, "rt") as fh:
        return json.load(fh)


def _save(name, obj):
    with gzip.open(SNAP / name, "wt") as fh:
        json.dump(obj, fh)


def _find_feeds(d):
    got = {}
    for p in Path(d).iterdir():
        for label in ("iapd_firms_sec", "iapd_firms_state", "iapd_individuals"):
            if p.name.startswith(label + "__") and not p.name.endswith(".part"):
                got[label] = p
    return got


def read_all():
    if not ALL.exists():
        return []
    with gzip.open(ALL, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def run(feeds_dir=None, today=None, keep_raw=False):
    today = today or date.today().isoformat()
    if feeds_dir:
        feeds = _find_feeds(feeds_dir)
    else:
        feeds = lm.fetch_iapd(TMP / today)
    firms = parse_firms(feeds["iapd_firms_sec"], "sec")
    firms.update({k: v for k, v in parse_firms(feeds["iapd_firms_state"], "state").items() if k not in firms})
    people = parse_people(feeds["iapd_individuals"])
    print(f"feeds {today}: {len(firms):,} firms, {len(people):,} people")
    SNAP.mkdir(parents=True, exist_ok=True)
    prev_firms, prev_people = _load("firms.json.gz"), _load("people.json.gz")
    prev_date = (SNAP / "date.txt").read_text().strip() if (SNAP / "date.txt").exists() else None
    since = ((date.fromisoformat(prev_date) - timedelta(days=LOOKBACK_DAYS)).isoformat()
             if prev_date else BACKFILL_SINCE)
    found = dated_events(firms, people, since)
    if prev_firms is not None:
        found += diff_firms(prev_firms, firms, today)
        found += diff_people(prev_people or {}, people, firms, today)
    old = read_all()
    fresh = sorted(new_events(old, found), key=lambda e: (e["date"], e["type"]))
    out = EV_DIR / today
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "events.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(fresh)
    with gzip.open(ALL, "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(old + fresh)
    _save("firms.json.gz", firms)
    _save("people.json.gz", {k: {"name": v["name"], "cur": v["cur"]} for k, v in people.items()})
    (SNAP / "date.txt").write_text(today)
    counts = {}
    for e in fresh:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    (out / "summary.json").write_text(json.dumps({"date": today, "since": since, "first_run": prev_date is None,
                                                  "new_events": len(fresh), "by_type": counts}, indent=2))
    print(f"{len(fresh):,} new events -> {out}/events.csv  {counts}")
    if not feeds_dir and not keep_raw:
        shutil.rmtree(TMP / today, ignore_errors=True)
    return fresh


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--feeds", help="folder with already-downloaded IAPD feeds (skips the download)")
    r.add_argument("--date", help="run date, default today")
    r.add_argument("--keep-raw", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        run(a.feeds, a.date, a.keep_raw)


if __name__ == "__main__":
    main()
