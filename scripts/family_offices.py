"""US family offices visible in public filings, with how we know and the people named.

Most single-family offices are excluded from SEC registration (the family office rule), so no list is complete.
What the filings do show:
  - Form ADV: registered multi-family offices by name ("family office", "family wealth" ...), plus RIAs whose
    profile looks like one (90%+ high-net-worth clients, at most 50 clients, $25M+ per client). Exempt reporting
    advisers named like a family office are counted as single-family offices.
  - Form 13F: any manager with $100M+ in 13(f) securities files, family offices included. 13F filers not matched to
    a registered firm count when the filer is a person ("BASS SID R") or is named like a family office. The filing's
    signer (name, title, phone) is listed as a person.
  - Form D: offerings whose issuer address (street, suite and ZIP) is the family office's 13F address are its
    vehicles; the people named on them are listed.
US only. Filers whose last 13F is more than two years old are dropped. confidence = high when the name says family
office / multi-family or a person files the 13F; medium for other family names ("family wealth") and the profile rule.

Inputs, under --data (newest dated folder of each): raw/13f/*form13f.zip, events/snapshot/firms.json.gz,
aum/<date>/ratios.csv, 13f/<date>/filers.csv, adv/<date>/owners.csv.gz, formd/<date>/{offerings,people}.csv.gz.

  .venv/bin/python scripts/family_offices.py build [--data data] --out data/family_offices/<date>
Outputs:
  family_offices.csv        fo_id (crd:<crd> or cik:<cik>), name, kind (mfo | sfo), confidence (high | medium),
                            evidence, crd, cik, city,
                            state, aum_m (Form ADV), f13_value_m, f13_period, formd_vehicles
  family_office_people.csv  fo_id, name, role, source (adv_owner | 13f_signer | formd), phone (13F signer only)
  summary.json
"""
import argparse
import collections
import csv
import gzip
import json
import re
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import thirteenf as tf  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
csv.field_size_limit(10**8)

FAMILY_RE = re.compile(r"\bMULTI[- ]?FAMILY\b|\bFAMILY\s+(OFFICES?|WEALTH|CAPITAL|PARTNERS|ADVISORS|ADVISERS|ADVISORY|"
                       r"ASSET|ASSETS|INVESTMENTS?|HOLDINGS|MANAGEMENT|OFFICE)\b", re.I)
BUSINESS = set("""LLC L.L.C. LP L.P. LLP PLLC INC CO CORP CORPORATION COMPANY LTD ULC TRUST TR FUND FUNDS CAPITAL
MANAGEMENT MGMT ADVISORS ADVISERS ADVISORY PARTNERS PARTNERSHIP GROUP INVESTMENTS INVESTMENT INVESTORS HOLDINGS
ASSOCIATES FINANCIAL WEALTH ASSET ASSETS SECURITIES BANK BANCORP EQUITY EQUITIES VENTURES VENTURE CHARITABLE
FOUNDATION TRADING ENERGY STRATEGIES NA N.A. OFFICE SERVICES GLOBAL AMERICA AMERICAN INTERNATIONAL MARKETS RESEARCH
PLAN SYSTEM SYSTEMS RETIREMENT PENSION PENSIONFUND INSURANCE AB AG AS SA PLC NV BV SE SPA ASA OYJ KG GMBH SARL
UNIVERSITY UNIVERSITIES COLLEGE INSTITUTE INSTITUTION SCHOOL SAVINGS PC OF THE BANC-CORP PARIBAS TECHNOLOGY HOSPITAL
CHURCH DIOCESE STATE COUNTY CITY STRS MUTUAL BENEFIT ADMINISTRATORS LIFE FUNDING PORTFOLIO PRIVATE ENTERPRISES INDUSTRIES ESTATE GP DBA""".split())
DENY_RE = re.compile(r"\bAMERICAN FAMILY\b|\bVENTURE CAPITAL\b", re.I)
HIGH_RE = re.compile(r"\bFAMILY\s+OFFICES?\b|\bMULTI[- ]?FAMILY\b", re.I)
US_STATES = set("""AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC
ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU""".split())
PERSON_SUFFIX = {"JR", "SR", "II", "III", "IV", "MD", "PHD"}
ABBREV = {"STREET": "ST", "AVENUE": "AVE", "PLACE": "PL", "ROAD": "RD", "DRIVE": "DR", "BOULEVARD": "BLVD",
          "LANE": "LN", "PARKWAY": "PKWY", "COURT": "CT", "SQUARE": "SQ", "HIGHWAY": "HWY", "CIRCLE": "CIR",
          "TERRACE": "TER", "PLAZA": "PLZ", "CENTER": "CTR", "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
          "SUITE": "STE", "FLOOR": "FL", "FLR": "FL", "ROOM": "RM", "UNIT": "STE", "#": "STE"}
MAX_VEHICLES_PER_ADDRESS = 50  # more issuers than this at one address = a fund administrator, not a family


def family_name(name):
    return bool(FAMILY_RE.search(name or "")) and not DENY_RE.search(name or "")


def confidence(evidence, name):
    """high: named a family office / multi-family, or a person filing 13F; medium: other name or profile rules."""
    return "high" if evidence == "13f_person" or HIGH_RE.search(name or "") else "medium"


def person_key(name):
    """'Raymond J. Desrocher, Jr.', 'DESROCHER, RAYMOND' and 'Raymond Desrocher' -> 'raymond desrocher'."""
    def clean(part):
        return [t for t in re.sub(r"[^A-Za-z' -]", " ", part).upper().split()
                if len(t) > 1 and t not in PERSON_SUFFIX]
    parts = [p for p in (name or "").split(",") if clean(p)]
    toks = clean(" ".join(parts[1:])) + clean(parts[0]) if len(parts) >= 2 else clean(parts[0]) if parts else []
    return f"{toks[0]} {toks[-1]}".lower() if toks else ""


def is_us(state, country=""):
    return (not country or country == "United States") and (state or "").upper() in US_STATES


def person_name(name):
    """13F filer names that are people: 'BASS SID R', 'Moreno Evelyn V'."""
    n = (name or "").strip()
    if not n or re.search(r"[,&/\d]", n):
        return False
    toks = [t.strip(".").upper() for t in n.split()]
    core = [t for t in toks if t not in PERSON_SUFFIX]
    if not 2 <= len(core) <= 4 or any(t in BUSINESS for t in toks):
        return False
    return all(re.fullmatch(r"[A-Z][A-Z'\-]*", t) for t in core)


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def mfo_profile(r):
    hnw, clients, aum = _num(r.get("hnw_client_share")), _num(r.get("clients")), _num(r.get("aum_m"))
    return bool(hnw is not None and clients and aum is not None
                and hnw >= 0.9 and clients <= 50 and aum / clients >= 25)


def addr_key(street, zipcode):
    """Normalized 'street + suite | ZIP5'; '' unless the street starts with a number and there is a ZIP."""
    z = re.sub(r"\D", "", zipcode or "")[:5]
    s = re.sub(r"[^A-Z0-9# ]", " ", (street or "").upper()).replace("#", " # ")
    toks = [ABBREV.get(t, t) for t in s.split()]
    if len(z) != 5 or not toks or not toks[0][0].isdigit():
        return ""
    return " ".join(toks) + "|" + z


def _newest(data, sub, name):
    hits = sorted((data / sub).glob(f"20*/{name}"))
    return hits[-1] if hits else None


def _read(path):
    if not path:
        return []
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", newline="", encoding="utf-8", errors="replace") as fh:
        return list(csv.DictReader(fh))


def latest_13f(raw):
    """{cik: info} from the newest 13F-HR holdings report of each filer: name, address, period, value, signer."""
    subs, covers, zips = [], {}, sorted(raw.glob("*form13f.zip"))
    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            for c in tf._tsv(z, "COVERPAGE.tsv"):
                covers[c["ACCESSION_NUMBER"]] = c
            subs += list(tf._tsv(z, "SUBMISSION.tsv"))
    newest = {}
    for (cik, period), (acc, filed) in tf.pick(subs, covers).items():
        if cik not in newest or period > newest[cik][0]:
            newest[cik] = (period, acc, filed)
    by_acc = {acc: cik for cik, (_, acc, _) in newest.items()}
    out = {}
    for cik, (period, acc, filed) in newest.items():
        c = covers[acc]
        out[cik] = {"name": c["FILINGMANAGER_NAME"].strip(), "city": c["FILINGMANAGER_CITY"].strip(),
                    "state": c["FILINGMANAGER_STATEORCOUNTRY"].strip(), "period": period, "filed": filed,
                    "addr": addr_key(" ".join(filter(None, [c["FILINGMANAGER_STREET1"],
                                                            c.get("FILINGMANAGER_STREET2", "")])),
                                     c["FILINGMANAGER_ZIPCODE"]),
                    "value_m": "", "signer": None}
    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            names = {n.rsplit("/", 1)[-1] for n in z.namelist()}
            if "SUMMARYPAGE.tsv" in names:
                for r in tf._tsv(z, "SUMMARYPAGE.tsv"):
                    cik = by_acc.get(r["ACCESSION_NUMBER"])
                    if cik:
                        filed = datetime.fromisoformat(out[cik]["filed"]).strftime("%d-%b-%Y").upper()
                        out[cik]["value_m"] = round(tf.dollars(r["TABLEVALUETOTAL"], filed) / 1e6, 1)
            if "SIGNATURE.tsv" in names:
                for r in tf._tsv(z, "SIGNATURE.tsv"):
                    cik = by_acc.get(r["ACCESSION_NUMBER"])
                    if cik and r.get("NAME", "").strip():
                        out[cik]["signer"] = (r["NAME"].strip(), r.get("TITLE", "").strip(),
                                              r.get("PHONE", "").strip())
    return out


def build(data, out, today=None):
    data, out = Path(data), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    today = date.fromisoformat(today) if today else date.today()
    cutoff = date(today.year - 2, today.month, min(today.day, 28)).isoformat()

    with gzip.open(data / "events" / "snapshot" / "firms.json.gz", "rt") as fh:
        firms = json.load(fh)
    ratios = {r["crd"]: r for r in _read(_newest(data, "aum", "ratios.csv"))}
    crd_of_cik = {r["cik"]: r["crd"] for r in _read(_newest(data, "13f", "filers.csv"))}
    cik_of_crd = {v: k for k, v in crd_of_cik.items()}
    f13 = latest_13f(data / "raw" / "13f")

    offices = {}

    def add(fo_id, **kw):
        ev = kw.pop("evidence")
        o = offices.setdefault(fo_id, {"fo_id": fo_id, "evidence": [], "formd_vehicles": 0, **kw})
        o["evidence"].append(ev)

    for crd, f in firms.items():
        name, kind = f.get("name", ""), f.get("kind")
        if not is_us(f.get("state", ""), f.get("country", "")):
            continue
        base = {"name": name, "crd": crd, "city": f.get("city", ""), "state": f.get("state", "")}
        if family_name(name):
            add(f"crd:{crd}", kind="sfo" if kind == "era" else "mfo", evidence="adv_name", **base)
        if kind in ("sec", "state") and crd in ratios and mfo_profile(ratios[crd]):
            add(f"crd:{crd}", kind="mfo", evidence="adv_profile", **base)

    for cik, x in f13.items():
        if x["period"] < cutoff or cik in crd_of_cik or not is_us(x["state"]):
            continue
        ev = "13f_person" if person_name(x["name"]) else "13f_name" if family_name(x["name"]) else None
        if ev:
            add(f"cik:{cik}", kind="sfo", evidence=ev, name=x["name"], crd="", cik=cik, city=x["city"],
                state=x["state"])

    for o in offices.values():  # 13F facts for every office we can tie to a filer
        cik = o.get("cik") or cik_of_crd.get(o.get("crd", ""), "")
        o["cik"] = cik
        x = f13.get(cik)
        o["f13_value_m"], o["f13_period"] = (x["value_m"], x["period"]) if x and x["period"] >= cutoff else ("", "")
        o["aum_m"] = ratios.get(o.get("crd", ""), {}).get("aum_m", "")

    people = []
    seen = set()

    def person(fo_id, name, role, source, phone=""):
        k = (fo_id, person_key(name))
        if name and k not in seen:
            seen.add(k)
            people.append({"fo_id": fo_id, "name": name, "role": role, "source": source, "phone": phone})

    owners = collections.defaultdict(list)
    for r in _read(_newest(data, "adv", "owners.csv.gz")):
        if r.get("year") == "current" and r.get("kind") == "I" and r.get("schedule") == "A":
            owners[r["crd"]].append(r)
    for o in offices.values():
        for r in owners.get(o.get("crd", ""), []):
            person(o["fo_id"], r["name"], r.get("title", ""), "adv_owner")
        x = f13.get(o["cik"])
        if x and x["signer"] and o["f13_period"]:
            person(o["fo_id"], x["signer"][0], x["signer"][1], "13f_signer", x["signer"][2])

    issuers_at = collections.defaultdict(set)
    for r in _read(_newest(data, "formd", "offerings.csv.gz")):
        k = addr_key(r.get("street", ""), r.get("zip", ""))
        if k:
            issuers_at[k].add(r["cik"])
    fd_people = collections.defaultdict(list)
    for r in _read(_newest(data, "formd", "people.csv.gz")):
        if r.get("is_entity") == "0":
            fd_people[r["cik"]].append(r)
    for o in offices.values():
        x = f13.get(o["cik"])
        ciks = issuers_at.get(x["addr"], set()) if x and x["addr"] and o["f13_period"] else set()
        if not ciks or len(ciks) > MAX_VEHICLES_PER_ADDRESS:
            continue
        o["formd_vehicles"] = len(ciks)
        o["evidence"].append("formd_link")
        for c in sorted(ciks):
            for r in fd_people[c]:
                person(o["fo_id"], r["name"], r.get("roles", ""), "formd")

    rows = sorted(offices.values(), key=lambda o: o["fo_id"])
    for o in rows:
        o["confidence"] = max((confidence(e, o["name"]) for e in o["evidence"]), key=["medium", "high"].index)
        o["evidence"] = ";".join(dict.fromkeys(o["evidence"]))
    fields = ["fo_id", "name", "kind", "confidence", "evidence", "crd", "cik", "city", "state", "aum_m", "f13_value_m",
              "f13_period", "formd_vehicles"]
    with open(out / "family_offices.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    with open(out / "family_office_people.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["fo_id", "name", "role", "source", "phone"])
        w.writeheader()
        w.writerows(people)
    summary = {"built": today.isoformat(), "offices": len(rows),
               "by_kind": dict(collections.Counter(o["kind"] for o in rows)),
               "by_confidence": dict(collections.Counter(o["confidence"] for o in rows)),
               "by_evidence": dict(collections.Counter(e for o in rows for e in o["evidence"].split(";"))),
               "with_13f": sum(bool(o["f13_period"]) for o in rows), "people": len(people),
               "people_by_source": dict(collections.Counter(p["source"] for p in people))}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--data", default=str(ROOT / "data"))
    b.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    print(json.dumps(build(a.data, a.out), indent=2))


if __name__ == "__main__":
    main()
