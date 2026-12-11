"""SEC Form D: every private offering (mostly funds) filed since 2008, chained across amendments, with the
broker-dealers and reps paid to sell each one, and its named executives.

Source: the free quarterly Form D data sets on sec.gov (needs SEC_UA, the SEC's declared User-Agent).

  .venv/bin/python scripts/form_d.py fetch
  .venv/bin/python scripts/form_d.py build [--out data/formd/<date>]
  .venv/bin/python scripts/form_d.py stats [--dir data/formd/<date>]
"""
import argparse
import collections
import csv
import gzip
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "formd"
OUT_ROOT = ROOT / "data" / "formd"
PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets"


def _ua():
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    return ua


def zip_links(html):
    """Quarterly zip URLs on the data sets page -> {'2026q3': url}."""
    out = {}
    for href in re.findall(r'href="([^"]+?(\d{4}q[1-4])_d(?:_\d+)?\.zip)"', html, re.I):
        url, q = href
        out.setdefault(q.lower(), url if url.startswith("http") else "https://www.sec.gov" + url)
    return out


def fetch():
    RAW.mkdir(parents=True, exist_ok=True)
    ua = _ua()
    req = urllib.request.Request(PAGE, headers={"User-Agent": ua})
    html = urllib.request.urlopen(req, timeout=120).read().decode("utf-8", "replace")
    links = zip_links(html)
    got = 0
    for q, url in sorted(links.items()):
        dest = RAW / f"{q}_d.zip"
        if dest.exists() and dest.stat().st_size:
            continue
        part = dest.with_suffix(".zip.part")
        r = subprocess.run(["curl", "-sfL", "--retry", "3", "-A", ua, "-o", str(part), url])
        if r.returncode == 0:
            part.rename(dest)
            got += 1
            print(f"fetched {dest.name}")
        else:
            print(f"FAILED {url}")
        time.sleep(0.2)
    print(f"{len(links)} quarters listed, {got} new")
    return got


# --- parsing -------------------------------------------------------------------------

csv.field_size_limit(10 ** 9)
MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV",
                                      "DEC"), 1)}
NULLS = {"", "NONE", "N/A", "NA", "-", "NULL"}
ENTITY_FIRST = {"", "N/A", "NA", "-", "--", ".", "NONE", "LLC", "LP", "L.P.", "INC", "INC.", "LTD", "L.L.C.", "LLP"}


def iso_date(s):
    """'2008-01-02 06:01:00' / '2019-03-14' / '30-SEP-2026' -> 'YYYY-MM-DD' ('' if unreadable)."""
    s = (s or "").strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", s)
    if m and m.group(2).upper() in MONTHS:
        return date(int(m.group(3)), MONTHS[m.group(2).upper()], int(m.group(1))).isoformat()
    return ""


def amount(s):
    s = (s or "").replace(",", "").replace("$", "").strip()
    try:
        return float(s)
    except ValueError:
        return None  # "Indefinite" or blank


def crd(s):
    s = (s or "").strip()
    if s.upper() in NULLS or not s.isdigit() or int(s) == 0:
        return ""
    return str(int(s))


def _int(s):
    v = amount(s)
    return int(v) if v is not None else None


def rule(items):
    items = {x.strip().lower() for x in (items or "").split(",")}
    if "06c" in items:
        return "506c"
    if "06b" in items or "06" in items:
        return "506b"
    if "04" in items:
        return "504"
    if "4a5" in items:
        return "4a5"
    return ""


def _table(z, name):
    n = next((x for x in z.namelist() if x.upper().endswith(f"{name}.TSV")), None)
    if n is None:
        return []
    return csv.DictReader(io.TextIOWrapper(z.open(n), encoding="utf-8", errors="replace", newline=""),
                          delimiter="\t")


def read_quarter(path):
    """One quarterly zip -> {"filings": [...], "recipients": [...], "people": [...]}."""
    with zipfile.ZipFile(path) as z:
        sub = {r["ACCESSIONNUMBER"]: r for r in _table(z, "FORMDSUBMISSION")}
        issuers = {}
        for r in _table(z, "ISSUERS"):
            if r.get("IS_PRIMARYISSUER_FLAG", "").upper() == "YES" or r["ACCESSIONNUMBER"] not in issuers:
                issuers[r["ACCESSIONNUMBER"]] = r
        recipients, n_rec = [], collections.Counter()
        for r in _table(z, "RECIPIENTS"):
            acc = r["ACCESSIONNUMBER"]
            rc, bc = crd(r.get("RECIPIENTCRDNUMBER")), crd(r.get("ASSOCIATEDBDCRDNUMBER"))
            bd_name = (r.get("ASSOCIATEDBDNAME") or "").strip()
            if not bc or bc == rc:  # the recipient is the broker-dealer itself
                rep, bd, bd_name = "", rc, (r.get("RECIPIENTNAME") or "").strip()
            else:
                rep, bd = rc, bc
            st = (r.get("STATES_OR_VALUE_LIST") or "").strip()
            states = "ALL" if st.upper() == "ALL STATES" else ";".join(x.strip() for x in st.split(",") if x.strip())
            name = (r.get("RECIPIENTNAME") or "").strip()
            recipients.append({"accession": acc, "recipient": "" if name.upper() in NULLS else name, "rep_crd": rep,
                               "bd_crd": bd, "bd_name": "" if bd_name.upper() in NULLS else bd_name,
                               "city": (r.get("CITY") or "").strip(), "state": (r.get("STATEORCOUNTRY") or "").strip(),
                               "states": states})
            n_rec[acc] += 1
        people = []
        for r in _table(z, "RELATEDPERSONS"):
            first, mid, last = ((r.get(k) or "").strip() for k in ("FIRSTNAME", "MIDDLENAME", "LASTNAME"))
            ent = first.upper() in ENTITY_FIRST
            if ent:
                name = last + (f" {first}" if first.upper() in ENTITY_FIRST - NULLS - {"--", "."} else "")
            else:
                name = " ".join(x for x in (first, "" if mid.upper() in NULLS else mid, last) if x)
            people.append({"accession": r["ACCESSIONNUMBER"], "name": name, "is_entity": int(ent),
                           "street": " ".join(x for x in ((r.get("STREET1") or "").strip(),
                                                          (r.get("STREET2") or "").strip()) if x),
                           "city": (r.get("CITY") or "").strip(), "state": (r.get("STATEORCOUNTRY") or "").strip(),
                           "zip": (r.get("ZIPCODE") or "").strip(),
                           "roles": ";".join(x for x in (r.get(f"RELATIONSHIP_{i}", "").strip() for i in (1, 2, 3))
                                             if x),
                           "clarification": (r.get("RELATIONSHIPCLARIFICATION") or "").strip()[:200]})
        filings = []
        for r in _table(z, "OFFERING"):
            acc = r["ACCESSIONNUMBER"]
            s_, i_ = sub.get(acc, {}), issuers.get(acc, {})
            filings.append({
                "accession": acc, "filed": iso_date(s_.get("FILING_DATE")),
                "kind": "amendment" if s_.get("SUBMISSIONTYPE", "").upper() == "D/A" else "new",
                "prev": (r.get("PREVIOUSACCESSIONNUMBER") or "").strip(),
                "cik": crd(i_.get("CIK")), "issuer": (i_.get("ENTITYNAME") or "").strip(),
                "street": " ".join(x for x in ((i_.get("STREET1") or "").strip(), (i_.get("STREET2") or "").strip())
                                   if x),
                "city": (i_.get("CITY") or "").strip(), "state": (i_.get("STATEORCOUNTRY") or "").strip(),
                "zip": (i_.get("ZIPCODE") or "").strip(), "phone": (i_.get("ISSUERPHONENUMBER") or "").strip(),
                "entity_type": (i_.get("ENTITYTYPE") or "").strip(),
                "industry": (r.get("INDUSTRYGROUPTYPE") or "").strip(),
                "is_fund": int((r.get("INDUSTRYGROUPTYPE") or "").strip() == "Pooled Investment Fund"),
                "fund_type": (r.get("INVESTMENTFUNDTYPE") or "").strip(),
                "rule": rule(r.get("FEDERALEXEMPTIONS_ITEMS_LIST")),
                "sale_date": iso_date(r.get("SALE_DATE")),
                "offering_amount": amount(r.get("TOTALOFFERINGAMOUNT")),
                "amount_sold": amount(r.get("TOTALAMOUNTSOLD")),
                "min_investment": amount(r.get("MINIMUMINVESTMENTACCEPTED")),
                "investors": _int(r.get("TOTALNUMBERALREADYINVESTED")),
                "nonaccredited": _int(r.get("NUMBERNONACCREDITEDINVESTORS")),
                "sales_comm": amount(r.get("SALESCOMM_DOLLARAMOUNT")),
                "finders_fee": amount(r.get("FINDERSFEE_DOLLARAMOUNT")),
                "n_recipients": n_rec[acc]})
    return {"filings": filings, "recipients": recipients, "people": people}


# --- offerings ------------------------------------------------------------------------

def chain(filings):
    """{accession: offering_id}: amendments follow PREVIOUSACCESSIONNUMBER to the original filing; an amendment whose
    previous filing is unknown joins the latest offering with the same issuer CIK and first sale date."""
    ids, by_key = {}, {}
    for f in sorted(filings, key=lambda f: (f["filed"], f["accession"])):
        key = (f["cik"], f["sale_date"]) if f["cik"] and f["sale_date"] else None
        oid = f["accession"]
        if f["kind"] == "amendment":
            if f["prev"] in ids:
                oid = ids[f["prev"]]
            elif key in by_key:
                oid = by_key[key]
        ids[f["accession"]] = oid
        if key and key not in by_key:
            by_key[key] = oid
    return ids


OFFERING_KEEP = ("cik", "issuer", "street", "city", "state", "zip", "phone", "entity_type", "industry", "is_fund", "fund_type", "rule",
                 "sale_date", "offering_amount", "amount_sold", "min_investment", "investors", "nonaccredited",
                 "sales_comm", "finders_fee")


def offerings(filings, ids):
    """-> (one row per offering, one row per offering and calendar year with the amount raised that year)."""
    groups = collections.defaultdict(list)
    for f in filings:
        groups[ids[f["accession"]]].append(f)
    offs, years = [], []
    for oid, fs in groups.items():
        fs.sort(key=lambda f: (f["filed"], f["accession"]))
        last = fs[-1]
        offs.append({"offering_id": oid, "first_filed": fs[0]["filed"], "last_filed": last["filed"],
                     "n_filings": len(fs), "ever_recipients": int(any(f.get("n_recipients") for f in fs)),
                     **{k: last.get(k) for k in OFFERING_KEEP}})
        end_by_year = {}
        for f in fs:
            if f["amount_sold"] is not None and f["filed"]:
                end_by_year[int(f["filed"][:4])] = f
        prev_amt, prev_inv = 0.0, 0
        for y in sorted(end_by_year):
            f = end_by_year[y]
            inv = f["investors"]
            years.append({"offering_id": oid, "year": y, "amount_sold_end": f["amount_sold"],
                          "raised": max(0.0, f["amount_sold"] - prev_amt),
                          "new_investors": max(0, inv - prev_inv) if inv is not None else None,
                          "is_fund": f.get("is_fund"), "fund_type": f.get("fund_type")})
            prev_amt = max(prev_amt, f["amount_sold"])
            prev_inv = max(prev_inv, inv) if inv is not None else prev_inv
    offs.sort(key=lambda o: (o["first_filed"], o["offering_id"]))
    years.sort(key=lambda y: (y["offering_id"], y["year"]))
    return offs, years


# --- joins ----------------------------------------------------------------------------

GENERIC = {"CAPITAL", "PARTNERS", "MANAGEMENT", "ADVISORS", "ADVISOR", "ADVISORY", "GROUP", "FUND", "FUNDS", "ASSET",
           "ASSETS", "WEALTH", "INVESTMENT", "INVESTMENTS", "INVESTORS", "HOLDINGS", "FINANCIAL", "SERVICES", "AND",
           "OF", "GLOBAL", "AMERICAN", "NATIONAL", "FIRST", "UNITED", "EQUITY", "PRIVATE", "REAL", "ESTATE", "TRUST",
           "STRATEGIES", "STRATEGY", "VENTURES", "VENTURE", "LP", "GP", "I", "II", "III", "IV", "V"}


class RiaMatcher:
    """Exact normalized-name match to SEC/IAPD RIA names (form5500.norm_name). Ambiguous names need a state match;
    names made only of generic words are never matched."""

    def __init__(self, names):
        import form5500
        self.norm = form5500.norm_name
        self.index = collections.defaultdict(set)
        for c, nm, st in names:
            k = self.norm(nm)
            if k:
                self.index[k].add((c, st))

    def match(self, name, state=""):
        k = self.norm(name)
        if not k or not (set(k.split()) - GENERIC):
            return ""
        hits = self.index.get(k, set())
        crds = {c for c, _ in hits}
        if len(crds) == 1:
            return next(iter(crds))
        same = {c for c, st in hits if st and st == state}
        return next(iter(same)) if len(same) == 1 else ""


def dedupe_people(people, filing_info):
    """One row per issuer CIK and person/entity name: first and last filing seen, every role, latest details."""
    out = {}
    for p in people:
        f = filing_info.get(p["accession"])
        if not f or not p["name"]:
            continue
        key = (f["cik"] or p["accession"], " ".join(p["name"].upper().split()))
        o = out.get(key)
        if o is None:
            o = out[key] = {"cik": f["cik"], "name": p["name"], "is_entity": p["is_entity"], "street": "", "city": "",
                            "state": "", "zip": "",
                            "roles": set(), "clarification": "", "first_seen": f["filed"], "last_seen": "",
                            "filings": 0}
        o["filings"] += 1
        o["roles"].update(x for x in p["roles"].split(";") if x)
        o["first_seen"] = min(o["first_seen"], f["filed"])
        if f["filed"] >= o["last_seen"]:
            o["last_seen"] = f["filed"]
            for k in ("name", "street", "city", "state", "zip", "clarification"):
                if p[k]:
                    o[k] = p[k]
    rows = []
    for o in out.values():
        o["roles"] = ";".join(sorted(o["roles"]))
        rows.append(o)
    return sorted(rows, key=lambda r: (r["cik"], r["name"]))


def issuer_ria(offs, people, matcher):
    """Issuer CIK -> RIA CRD: the issuer's own name first, else an entity named as a related person (the manager or
    general partner); the most common match wins."""
    latest = {}
    for o in offs:
        if o["cik"] and (o["cik"] not in latest or o["last_filed"] >= latest[o["cik"]]["last_filed"]):
            latest[o["cik"]] = o
    ents = collections.defaultdict(list)
    for p in people:
        if p["is_entity"]:
            ents[p["cik"]].append(p)
    rows = []
    for cik, o in latest.items():
        c = matcher.match(o["issuer"], o["state"])
        if c:
            rows.append({"cik": cik, "issuer": o["issuer"], "ria_crd": c, "match_how": "issuer_name",
                         "matched_name": o["issuer"]})
            continue
        hits = collections.Counter()
        names = {}
        for p in ents.get(cik, []):
            c = matcher.match(p["name"], p.get("state", ""))
            if c:
                hits[c] += 1
                names.setdefault(c, p["name"])
        if hits:
            c = hits.most_common(1)[0][0]
            rows.append({"cik": cik, "issuer": o["issuer"], "ria_crd": c, "match_how": "related_entity",
                         "matched_name": names[c]})
    return sorted(rows, key=lambda r: r["cik"])


# --- build ---------------------------------------------------------------------------

def write_csv(path, rows, cols=None):
    cols = cols or (list(rows[0]) if rows else [])
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})


def current_reps():
    """{rep CRD: [current firm CRDs]} from the newest IAPD snapshot (iapd.py snapshot)."""
    files = sorted(ROOT.glob("data/iapd/*/reps.jsonl.gz"))
    if not files:
        return {}
    out = {}
    with gzip.open(files[-1], "rt") as fh:
        for line in fh:
            d = json.loads(line)
            out[d["crd"]] = sorted({f for f, _, e in d["spells"] if e is None})
    return out


def build(out_dir):
    import form5500
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filings, recipients, people, seen = [], [], [], set()
    for z in sorted(RAW.glob("*_d.zip")):
        q = read_quarter(z)
        new = [f for f in q["filings"] if f["accession"] not in seen]
        keep = {f["accession"] for f in new}
        seen |= keep
        filings += new
        recipients += [r for r in q["recipients"] if r["accession"] in keep]
        people += [p for p in q["people"] if p["accession"] in keep]
        print(f"{z.name}: {len(new):,} filings", flush=True)
    ids = chain(filings)
    for f in filings:
        f["offering_id"] = ids[f["accession"]]
    offs, years = offerings(filings, ids)
    info = {f["accession"]: f for f in filings}
    reps = current_reps()
    for r in recipients:
        f = info[r["accession"]]
        r.update(offering_id=f["offering_id"], filed=f["filed"], cik=f["cik"], issuer=f["issuer"],
                 is_fund=f["is_fund"], fund_type=f["fund_type"])
        r["rep_in_iapd"] = int(r["rep_crd"] in reps) if r["rep_crd"] else ""
        r["rep_firms_now"] = ";".join(reps.get(r["rep_crd"], []))
    people_d = dedupe_people(people, info)
    ria = issuer_ria(offs, people_d, RiaMatcher(form5500.sec_firm_names()))
    fcols = ["accession", "offering_id", "filed", "kind", "prev", "cik", "issuer", "street", "city", "state", "zip",
             "phone", "entity_type",
             "industry", "is_fund", "fund_type", "rule", "sale_date", "offering_amount", "amount_sold",
             "min_investment", "investors", "nonaccredited", "sales_comm", "finders_fee", "n_recipients"]
    write_csv(out_dir / "filings.csv.gz", sorted(filings, key=lambda f: (f["filed"], f["accession"])), fcols)
    write_csv(out_dir / "offerings.csv.gz", offs)
    write_csv(out_dir / "offering_years.csv.gz", years)
    write_csv(out_dir / "recipients.csv.gz", recipients,
              ["accession", "offering_id", "filed", "cik", "issuer", "is_fund", "fund_type", "recipient", "rep_crd",
               "rep_in_iapd", "rep_firms_now", "bd_crd", "bd_name", "city", "state", "states"])
    write_csv(out_dir / "people.csv.gz", people_d, ["cik", "name", "is_entity", "roles", "clarification", "street",
                                                     "city", "state", "zip", "first_seen", "last_seen", "filings"])
    write_csv(out_dir / "issuer_ria.csv", ria, ["cik", "issuer", "ria_crd", "match_how", "matched_name"])
    summary = {"built": date.today().isoformat(), "quarters": len(list(RAW.glob("*_d.zip"))),
               "first_filed": min(f["filed"] for f in filings if f["filed"]),
               "last_filed": max(f["filed"] for f in filings), "filings": len(filings),
               "new_filings": sum(f["kind"] == "new" for f in filings), "offerings": len(offs),
               "fund_offerings": sum(o["is_fund"] for o in offs), "recipient_rows": len(recipients),
               "recipients_rep_in_iapd": sum(r["rep_in_iapd"] == 1 for r in recipients),
               "recipients_with_rep_crd": sum(bool(r["rep_crd"]) for r in recipients),
               "people": len(people_d), "issuers_matched_to_ria": len(ria),
               "issuers_matched_by": dict(collections.Counter(r["match_how"] for r in ria))}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return out_dir


# --- stats (the research numbers) -----------------------------------------------------

MAX_RAISE = 5e10  # a single offering "raising" over $50bn in a year is a data-entry error


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def market_by_year(offs, years, bd_sold):
    """Per calendar year: new offerings and funds, and dollars raised (all, funds, offerings sold through a BD)."""
    by = collections.defaultdict(lambda: {"new_offerings": 0, "new_funds": 0, "raised_bn": 0.0, "fund_raised_bn": 0.0,
                                          "raised_via_bd_bn": 0.0})
    for o in offs:
        if o["first_filed"]:
            k = by[o["first_filed"][:4]]
            k["new_offerings"] += 1
            k["new_funds"] += int(str(o["is_fund"]) == "1")
    for y in years:
        r = _f(y["raised"]) or 0.0
        if r > MAX_RAISE:
            continue
        k = by[str(y["year"])]
        k["raised_bn"] += r / 1e9
        if str(y["is_fund"]) == "1":
            k["fund_raised_bn"] += r / 1e9
        if y["offering_id"] in bd_sold:
            k["raised_via_bd_bn"] += r / 1e9
    return {y: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in d.items()} for y, d in sorted(by.items())}


def channel_share(offs, bd_sold, since):
    """Share of offerings first filed since `since` that name a paid BD or rep, by fund type (or industry)."""
    c = collections.defaultdict(lambda: [0, 0])
    for o in offs:
        if o["first_filed"] >= since:
            t = o["fund_type"] or o["industry"]
            c[t][0] += 1
            c[t][1] += int(o["offering_id"] in bd_sold)
    return {t: {"offerings": n, "via_bd": b, "share": round(b / n, 4)}
            for t, (n, b) in sorted(c.items(), key=lambda kv: (-kv[1][1], kv[0]))}


def top_bds(rec, since, n=25):
    by = {}
    for r in rec:
        if r["filed"] >= since and r["bd_crd"]:
            b = by.setdefault(r["bd_crd"], [set(), set(), ""])
            b[0].add(r["offering_id"])
            b[1].add(r["cik"])
            b[2] = r["bd_name"] or b[2]
    rows = [{"bd_crd": c, "bd_name": nm, "offerings": len(o), "issuers": len(i)} for c, (o, i, nm) in by.items()]
    return sorted(rows, key=lambda r: (-r["offerings"], r["bd_crd"]))[:n]


def commission_rate(offs, bd_sold, since):
    rates = sorted(c / a for o in offs if o["first_filed"] >= since and o["offering_id"] in bd_sold
                   for c, a in [(_f(o["sales_comm"]), _f(o["amount_sold"]))] if c and a and a > 1e5 and c < a)
    return {"median": round(rates[len(rates) // 2], 4) if rates else None, "n": len(rates)}


def _read(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def stats(d, since=None):
    """Research numbers from a build folder -> stats.json."""
    d = Path(d)
    offs, years, rec = _read(d / "offerings.csv.gz"), _read(d / "offering_years.csv.gz"), _read(d / "recipients.csv.gz")
    ria = _read(d / "issuer_ria.csv")
    end = max(o["last_filed"] for o in offs)
    since = since or f"{int(end[:4]) - 2}{end[4:7]}"  # the last 24 months
    bd_sold = {r["offering_id"] for r in rec}
    recent_fund_ciks = {o["cik"] for o in offs if o["last_filed"] >= since and str(o["is_fund"]) == "1"}
    ria_all = {r["ria_crd"] for r in ria}
    ria_recent = {r["ria_crd"] for r in ria if r["cik"] in recent_fund_ciks}
    reps_since = {r["rep_crd"] for r in rec if r["rep_crd"] and r["filed"] >= since}
    reps_ever = {r["rep_crd"] for r in rec if r["rep_crd"]}
    out = {"data_end": end, "since": since, "market_by_year": market_by_year(offs, years, bd_sold),
           "channel_share_since": channel_share(offs, bd_sold, since),
           "top_bds_since": top_bds(rec, since, 25),
           "bds_selling_since": len({r["bd_crd"] for r in rec if r["bd_crd"] and r["filed"] >= since}),
           "reps_named_since": len(reps_since), "reps_named_ever": len(reps_ever),
           "commission_rate_since": commission_rate(offs, bd_sold, since),
           "rule_since": dict(collections.Counter(o["rule"] for o in offs if o["first_filed"] >= since)),
           "rias_tied_to_funds": len(ria_all), "rias_with_fund_filing_since": len(ria_recent)}
    (d / "stats.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({k: v for k, v in out.items() if k not in ("market_by_year", "channel_share_since")}, indent=2))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch")
    b = sub.add_parser("build")
    b.add_argument("--out", default=str(OUT_ROOT / date.today().isoformat()))
    st = sub.add_parser("stats")
    st.add_argument("--dir", help="build folder (default: newest data/formd/<date>)")
    st.add_argument("--since", help="YYYY-MM (default: 24 months before the newest filing)")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        fetch()
    elif a.cmd == "build":
        build(a.out)
    elif a.cmd == "stats":
        dirs = sorted(d for d in OUT_ROOT.glob("*") if (d / "offerings.csv.gz").exists())
        stats(a.dir or dirs[-1], a.since)


if __name__ == "__main__":
    main()
