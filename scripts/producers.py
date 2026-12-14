"""Licensed insurance producers (agents) in Florida and Texas, their carrier appointments, and the IAPD reps they are.

Sources (public, no key, refreshed daily by each state):
  - Florida DFS bulk downloads (https://licenseesearch.fldfs.com/BulkDownload): every valid individual license
    (residents and non-residents, so agents from every state) with email, business phone/address and mailing
    address, and every active appointment (FL company codes, not NAIC). File names carry the date, so `fetch`
    reads the links from that page. DFS sets no reuse limits on these files.
  - Texas DOI on data.texas.gov (Socrata): agent licenses (NPN, lines, city/state/ZIP, no contacts) and agent
    appointments (NAIC codes).
  - IAPD reps (data/iapd/<date>/reps.jsonl.gz branches + data/events/snapshot/people.json.gz names) -> crd.

  .venv/bin/python scripts/producers.py fetch [--data data]         (keeps the newest two raw folders)
  .venv/bin/python scripts/producers.py build [--data data] --out data/producers/<date>

Raw files: data/raw/producers/<date>/fl_<file>.csv.gz, tx_agents.csv.gz, tx_appointments.csv.gz
Outputs:
  producers.csv.gz        npn, name, first_name, last_name, city, state, license_states, fl_residency, lines,
                          licenses, first_licensed, carriers, crd, crd_match. One row per person by NPN; people whose
                          only licenses are adjuster licenses are left out. lines: life, annuity (any life license
                          can sell fixed annuities), variable_annuity, health, pc, other, adjuster.
  appointments.csv.gz     npn, state, carrier, carrier_code (FL company code or TX NAIC), carrier_naic, lines, since.
                          One row per person, state and carrier; adjuster appointments left out.
  contacts.csv.gz         npn, email, phone, address1, address2, city, state, zip, source_date (Florida only).
                          email is set only for work domains (never free-mail or government); release-gated.
  contacts_private.csv.gz npn, email (any), mail_address1, mail_address2, mail_city, mail_state, mail_zip.
                          Never shipped (not in the release TABLES): paid tier / own use only.
  summary.json
"""
import argparse
import collections
import concurrent.futures
import csv
import gzip
import http.client
import json
import re
import shutil
import ssl
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from riagraph.emails import contact_email  # noqa: E402
from riagraph.names import name_tokens  # noqa: E402

csv.field_size_limit(10**8)
UA = "Mozilla/5.0 (riagraph producers.py)"
FL_PAGE = "https://licenseesearch.fldfs.com/BulkDownload"
FL_WANT = re.compile(r"/(AllValidLicensesIndividual[^/\"]*|AllActiveAppointmentsIndividual[^/\"]*)\.csv$")
TX_FILES = {"tx_agents": "kxv3-diwf", "tx_appointments": "bupb-23s9"}
TX_META = "https://data.texas.gov/api/views/{}.json"
TX_COUNT = "https://data.texas.gov/resource/{}.json?$select=count(*)"
TX_ROWS = "https://data.texas.gov/resource/{}.json?$order=:id&$limit={}&$offset={}"
TX_PAGE = 50_000
TX_TRIES = 5
KEEP_RAW = 2
FETCH_WORKERS = 6
LINE_ORDER = ["life", "annuity", "variable_annuity", "health", "pc", "other", "adjuster"]


# ---------- fetch ----------

def _ssl_context():
    """certifi's CA bundle when installed: data.texas.gov sends an incomplete chain that Python's default store
    (uv builds have no system certificates) rejects."""
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=600,
                                  context=_ssl_context())


def fl_links(page):
    """BulkDownload page -> {file stem: url} for individual licenses and appointments (date suffix dropped)."""
    out = {}
    for href in re.findall(r'href="([^"]+\.csv)"', page):
        m = FL_WANT.search(href)
        if m:
            out[re.sub(r"_\d{8}$", "", m[1])] = href
    return out


def _download_gz(url, dest):
    tmp = dest.with_suffix(dest.suffix + ".part")
    with _get(url) as r, gzip.open(tmp, "wb", compresslevel=6) as out:
        shutil.copyfileobj(r, out, 1 << 20)
    tmp.rename(dest)


def _json(get, url, tries=TX_TRIES):
    """GET url and parse JSON, retrying: data.texas.gov drops connections and sends 500s mid-response."""
    for n in range(tries):
        try:
            with get(url) as r:
                return json.load(r)
        except (OSError, ValueError, http.client.HTTPException) as e:  # cut-off bodies: IncompleteRead or bad JSON
            if n == tries - 1:
                raise SystemExit(f"{url}: {e}")
            time.sleep(5 * 2 ** n)


def tx_download(view, dest, get=None, page=TX_PAGE):
    """Texas DOI view -> gzipped CSV with the site export's column names, read page by page from the SODA API.
    The one-shot rows.csv export cuts off with a 500 part way through, so pages are retried and the row total
    is checked against count(*)."""
    get = get or _get
    cols = [(c["fieldName"], c["name"]) for c in _json(get, TX_META.format(view))["columns"]]
    want = int(_json(get, TX_COUNT.format(view))[0]["count"])
    tmp = dest.with_suffix(dest.suffix + ".part")
    got = 0
    with gzip.open(tmp, "wt", newline="", compresslevel=6) as out:
        w = csv.writer(out)
        w.writerow([name for _, name in cols])
        while True:
            rows = _json(get, TX_ROWS.format(view, page, got))
            if not isinstance(rows, list):
                raise SystemExit(f"{view} offset {got}: not a row list: {str(rows)[:200]}")
            for r in rows:
                w.writerow([r.get(field, "") for field, _ in cols])
            got += len(rows)
            if len(rows) < page:
                break
    if got != want:
        tmp.unlink()
        raise SystemExit(f"{view}: got {got} of {want} rows; not saved")
    tmp.rename(dest)


def fetch(data, today=None):
    day = today or date.today().isoformat()
    base = Path(data) / "raw" / "producers"
    out = base / day
    out.mkdir(parents=True, exist_ok=True)
    with _get(FL_PAGE) as r:
        links = fl_links(r.read().decode("utf-8", "replace"))
    if not any(k.startswith("AllValidLicensesIndividual") for k in links) or \
            not any(k.startswith("AllActiveAppointmentsIndividual") for k in links):
        raise SystemExit(f"FL bulk page changed: found {sorted(links)}")
    jobs = [(f"fl_{stem}.csv.gz", url) for stem, url in sorted(links.items())]
    todo = [(out / fname, url) for fname, url in jobs if not (out / fname).exists()]
    tx = [(out / f"{name}.csv.gz", view) for name, view in TX_FILES.items() if not (out / f"{name}.csv.gz").exists()]
    for dest, src in todo + tx:
        print(f"get {dest.name} <- {src}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(FETCH_WORKERS) as ex:  # the FL server is slow per connection
        futures = [ex.submit(_download_gz, url, dest) for dest, url in todo]
        futures += [ex.submit(tx_download, view, dest) for dest, view in tx]
        for f in futures:
            f.result()
    for old in sorted(p for p in base.glob("20*") if p.is_dir())[:-KEEP_RAW]:
        shutil.rmtree(old)
    return out


# ---------- parsing rules ----------

def unwrap(v):
    """FL wraps numbers as ="0814" so Excel keeps leading zeros."""
    v = (v or "").strip()
    return v[2:-1] if v.startswith('="') and v.endswith('"') else v


def iso(v):
    v = (v or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", v):  # Socrata API dates: 2016-08-29T00:00:00.000
        out = v[:10]
    else:
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", v)
        out = f"{m[3]}-{int(m[1]):02d}-{int(m[2]):02d}" if m else ""
    return out if out >= "1900" else ""  # typos like 1200-12-04


def lines_for(text):
    """License or appointment text (FL description, or TX type + qualification) -> set of normalized lines."""
    t = " ".join((text or "").upper().split())
    if "ADJUSTER" in t or re.search(r"\bADJ\b", t):
        return {"adjuster"}
    out = set()
    va = bool(re.search(r"\bVAR(IABLE)?\.? ANN", t))
    if re.search(r"\bLIFE\b", t) and "STLMNT" not in t:
        out.add("life")
        if "25,000" not in t:
            out.add("annuity")
    if va:
        out |= {"variable_annuity", "annuity"}
    if "HEALTH" in t or "A&H" in t or "ACCIDENT" in t:
        out.add("health")
    if ("PROP" in t or "CASUALTY" in t or re.search(r"\bPERS(ONAL)? LINES\b", t) or "SURPLUS LINES" in t
            or "COUNTY MUTUAL" in t or "MANAGING GENERAL AGENT" in t or re.search(r"\bMGA\b", t)):
        out.add("pc")
    return out or {"other"}


def ordered(lines):
    return ",".join(x for x in LINE_ORDER if x in lines)


def work_email(email):
    """Lowercased email if it is a well-formed work address, else ''. Free-mail and government never pass."""
    return contact_email(email) or ""


def _digits(v, n=None):
    d = re.sub(r"\D", "", unwrap(v))
    return d[:n] if n else d


def _rows(path):
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", encoding="utf-8-sig", errors="replace", newline="") as fh:
        yield from csv.DictReader(fh)


def _carrier_key(name):
    return re.sub(r"[^A-Z0-9]+", " ", (name or "").upper()).strip()


# ---------- build ----------

class P:
    __slots__ = ("npn", "name", "first", "last", "states", "res", "lines", "licenses", "first_lic", "fl", "tx")

    def __init__(self, npn):
        self.npn, self.name, self.first, self.last = npn, "", "", ""
        self.states, self.res, self.lines, self.licenses = set(), set(), set(), set()
        self.first_lic, self.fl, self.tx = "", None, None


def _earliest(a, b):
    return min(x for x in (a, b) if x) if (a or b) else ""


def read_fl(paths, people):
    for path in paths:
        for r in _rows(path):
            npn = unwrap(r.get("NPN Number"))
            if not npn:
                continue
            p = people.get(npn) or people.setdefault(npn, P(npn))
            desc = (r.get("License TYCL Desc") or "").strip()
            p.states.add("FL")
            p.res.add((r.get("Residency Type") or "").strip().lower())
            p.lines |= lines_for(desc)
            p.licenses.add(f"FL:{desc}")
            p.first_lic = _earliest(p.first_lic, iso(r.get("License Issue Date")))
            p.name = p.name or " ".join(x for x in (r.get("First Name", "").strip(), r.get("Middle Name", "").strip(),
                                                    r.get("Last Name", "").strip()) if x)
            p.first = p.first or r.get("First Name", "").strip()
            p.last = p.last or r.get("Last Name", "").strip()
            if p.fl is None:
                p.fl = {k: (r.get(k) or "").strip() for k in
                        ("Email Address", "Business Phone", "Business Address1", "Business Address2", "Business City",
                         "Business State", "Business Zip", "Mailing Address", "Mailing Address2", "Mailing City",
                         "Mailing State", "Mailing Zip")}
            elif not p.fl["Email Address"] and r.get("Email Address"):
                p.fl["Email Address"] = r["Email Address"].strip()


def read_tx(path, people):
    for r in _rows(path):
        npn = (r.get("NPN") or "").strip()
        if not npn:
            continue
        p = people.get(npn) or people.setdefault(npn, P(npn))
        qual = (r.get("Qualification") or "").strip()
        text = " ".join(x for x in ((r.get("License type") or "").strip(), qual) if x and x.upper() != "NONE")
        p.states.add("TX")
        p.lines |= lines_for(text)
        p.licenses.add(f"TX:{(r.get('License type') or '').strip()}" + (f" ({qual})" if qual and qual != "NONE" else ""))
        p.first_lic = _earliest(p.first_lic, iso(r.get("Issue date")))
        if not p.name:
            p.name = " ".join((r.get("Name") or "").split())
        if p.tx is None:
            p.tx = ((r.get("City") or "").strip().upper(), (r.get("State") or "").strip().upper(),
                    _digits(r.get("Postal code"), 5))


def location(p):
    """(city, state): FL business address for FL residents, TX address for Texans, else FL then TX."""
    fl = (p.fl["Business City"].upper(), p.fl["Business State"].upper()) if p.fl else None
    tx = p.tx[:2] if p.tx else None
    if fl and "resident" in p.res:
        return fl
    if tx and tx[1] == "TX":
        return tx
    return fl or tx or ("", "")


def read_appointments(raw, keep):
    """-> {(npn, state, code): [carrier, naic, lines, since]} for producers in `keep`; FL codes get a NAIC by name."""
    naic_by_name, appts = {}, {}
    tx = raw / "tx_appointments.csv.gz"
    if tx.exists():  # build() checks it is there
        for r in _rows(tx):
            npn, naic = (r.get("Agent NPN") or "").strip(), (r.get("NAIC ID") or "").strip()
            name = " ".join((r.get("Insurance company name") or "").split())
            naic_by_name.setdefault(_carrier_key(name), naic)
            lines = lines_for(r.get("Appointment type"))
            if npn not in keep or not naic or lines == {"adjuster"}:
                continue
            _add(appts, (npn, "TX", naic), name, naic, lines, iso(r.get("Appointment active date")))
    for path in sorted(raw.glob("fl_AllActiveAppointmentsIndividual*.csv.gz")):
        for r in _rows(path):
            npn, code = unwrap(r.get("NPN Number")), unwrap(r.get("Appointing Entity Number"))
            lines = lines_for(r.get("Appointment TYCL Desc"))
            if npn not in keep or not code or lines == {"adjuster"}:
                continue
            if (r.get("Appointment Status") or "ACTIVE").strip().upper() != "ACTIVE":
                continue
            name = " ".join((r.get("Appointing Entity Name") or "").split())
            _add(appts, (npn, "FL", code), name, naic_by_name.get(_carrier_key(name), ""), lines,
                 iso(r.get("Appointment Issue Date")))
    return appts


def _add(appts, key, name, naic, lines, since):
    a = appts.get(key)
    if a is None:
        appts[key] = [name, naic, set(lines), since]
    else:
        a[2] |= lines
        a[3] = _earliest(a[3], since)


def iapd_index(data):
    """{(first, last, state): {crd: {cities}}} from the newest IAPD rep snapshot (current branches only)."""
    data = Path(data)
    snaps = sorted(p for base in ("iapd", "leave") for p in (data / base).glob("20*")
                   if (p / "reps.jsonl.gz").exists())
    ppl = data / "events" / "snapshot" / "people.json.gz"
    idx = collections.defaultdict(lambda: collections.defaultdict(set))
    if not snaps or not ppl.exists():
        return idx
    with gzip.open(ppl, "rt") as fh:
        names = {crd: v.get("name") for crd, v in json.load(fh).items()}
    with gzip.open(snaps[-1] / "reps.jsonl.gz", "rt") as fh:
        for line in fh:
            r = json.loads(line)
            tok = name_tokens(names.get(r["crd"]))
            if not tok:
                continue
            for city, state in r.get("branch", {}).values():
                if state:
                    idx[(*tok, state.upper())][r["crd"]].add((city or "").upper())
    return idx


def link(rows, idx):
    """Set crd/crd_match on producer rows: same first + last name and state, unique on both sides."""
    keys = {}
    for r in rows:
        tok = name_tokens(r["name"])
        keys[r["npn"]] = (*tok, r["state"]) if tok and r["state"] else None
    count = collections.Counter(k for k in keys.values() if k)
    for r in rows:
        k = keys[r["npn"]]
        r["crd"] = r["crd_match"] = ""
        if not k or count[k] > 1 or len(idx.get(k, {})) != 1:
            continue
        (crd, cities), = idx[k].items()
        r["crd"], r["crd_match"] = crd, "name_city" if r["city"] in cities else "name_state"


def _write(path, header, rows):
    with gzip.open(path, "wt", newline="", compresslevel=6) as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def newest_raw(data):
    dirs = sorted(p for p in (Path(data) / "raw" / "producers").glob("20*") if p.is_dir())
    if not dirs:
        raise SystemExit("no data/raw/producers/<date>/: run fetch first")
    return dirs[-1]


def build(data, out, log=print):
    raw, out = newest_raw(data), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    missing = [g for g in ("fl_AllValidLicensesIndividual*.csv.gz", "fl_AllActiveAppointmentsIndividual*.csv.gz",
                           "tx_agents.csv.gz", "tx_appointments.csv.gz") if not any(raw.glob(g))]
    if missing:  # a half-finished fetch must not become a release with a state missing
        raise SystemExit(f"{raw} lacks {', '.join(missing)}: rerun fetch")
    people = {}
    read_fl(sorted(raw.glob("fl_AllValidLicensesIndividual*.csv.gz")), people)
    read_tx(raw / "tx_agents.csv.gz", people)
    keep = {npn: p for npn, p in people.items() if p.lines - {"adjuster"}}
    log(f"producers: {len(keep):,} of {len(people):,} (adjuster-only dropped)")
    appts = read_appointments(raw, keep)
    carriers = collections.defaultdict(set)
    for (npn, _, code), (name, naic, _, _) in appts.items():
        carriers[npn].add(naic or _carrier_key(name))

    rows = []
    for npn in sorted(keep, key=lambda x: (len(x), x)):
        p = keep[npn]
        city, state = location(p)
        res = "resident" if "resident" in p.res else ("nonresident" if p.res else "")
        rows.append({"npn": npn, "name": p.name, "first_name": p.first, "last_name": p.last, "city": city,
                     "state": state, "license_states": ",".join(sorted(p.states)), "fl_residency": res,
                     "lines": ordered(p.lines), "licenses": "; ".join(sorted(p.licenses)),
                     "first_licensed": p.first_lic, "carriers": len(carriers.get(npn, ()))})
    link(rows, iapd_index(data))
    cols = ["npn", "name", "first_name", "last_name", "city", "state", "license_states", "fl_residency", "lines",
            "licenses", "first_licensed", "carriers", "crd", "crd_match"]
    _write(out / "producers.csv.gz", cols, ([r[c] for c in cols] for r in rows))

    _write(out / "appointments.csv.gz", ["npn", "state", "carrier", "carrier_code", "carrier_naic", "lines", "since"],
           ([npn, st, a[0], code, a[1], ordered(a[2]), a[3]] for (npn, st, code), a in sorted(appts.items())))

    src_day = raw.name
    pub, priv, n_work = [], [], 0
    for r in rows:
        f = keep[r["npn"]].fl
        if not f:
            continue
        email = work_email(f["Email Address"])
        n_work += bool(email)
        pub.append([r["npn"], email, _digits(f["Business Phone"], 10), f["Business Address1"], f["Business Address2"],
                    f["Business City"], f["Business State"], _digits(f["Business Zip"], 5), src_day])
        priv.append([r["npn"], (f["Email Address"] or "").strip().lower(), f["Mailing Address"], f["Mailing Address2"],
                     f["Mailing City"], f["Mailing State"], _digits(f["Mailing Zip"], 5)])
    _write(out / "contacts.csv.gz", ["npn", "email", "phone", "address1", "address2", "city", "state", "zip",
                                     "source_date"], pub)
    _write(out / "contacts_private.csv.gz", ["npn", "email", "mail_address1", "mail_address2", "mail_city",
                                             "mail_state", "mail_zip"], priv)

    lines = collections.Counter(x for r in rows for x in r["lines"].split(","))
    summary = {"raw": str(raw), "producers": len(rows), "people_read": len(people),
               "by_state": dict(collections.Counter(r["license_states"] for r in rows)),
               "lines": dict(lines), "appointments": len(appts), "contacts": len(pub), "work_emails": n_work,
               "iapd_links": dict(collections.Counter(r["crd_match"] for r in rows if r["crd"]))}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    log(json.dumps(summary))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--data", default=str(ROOT / "data"))
    b = sub.add_parser("build")
    b.add_argument("--data", default=str(ROOT / "data"))
    b.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        print(fetch(a.data))
    else:
        build(a.data, a.out)


if __name__ == "__main__":
    main()
