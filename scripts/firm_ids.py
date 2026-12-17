"""Firm identifiers: the SEC's active broker-dealer list linked to RIAs, and an LEI crosswalk for RIAs.

Inputs:
  - SEC "Company Information About Active Broker-Dealers", monthly (data/raw/broker_dealers/bdMMDDYY.txt, UTF-16,
    tab separated: CIK, name, SEC file number 8-, address). https://www.sec.gov/help/foiadocsbdfoiahtm.html
  - Current Form ADV text per firm (data/raw/adv_current/<date>/<crd>.txt.gz, from adv_fetch.py): Item 1.A legal
    name, 1.D SEC file number and CIK numbers, 1.P LEI, and Schedule D 7.A related persons (their 8- numbers + CRD).
  - IAPD firms snapshot (data/events/snapshot/firms.json.gz): name, city, state.
  - Form D sales-compensation recipients (data/formd/<date>/recipients.csv.gz): broker-dealer name + CRD.
  - GLEIF LEI-CDF golden copy, CC0 (data/raw/gleif/*.csv.zip, https://www.gleif.org/en/lei-data/gleif-golden-copy).

Outputs (data/firm_ids/<date>/):
  broker_dealers.csv   every active broker-dealer; crd and how it was found (crd_match, first that applies):
                         adv_related  RIAs list the 8- number with that CRD on Schedule D 7.A (one CRD, 50%+ of mentions)
                         cik          the BD's CIK is on exactly one RIA's Form ADV (Item 1.D(3)): dual registrant
                         name_state   same normalized name and state as exactly one IAPD firm: dual registrant
                         formd        same normalized name as a Form D recipient broker with one CRD
                       ria_crd = crd when that CRD is also an IAPD adviser (dual registered).
                       affiliated_rias = RIAs that list it as a related person (Schedule D 7.A).
  bd_affiliations.csv  RIA -> related broker-dealer from Schedule D 7.A (8- file numbers only).
  firm_lei.csv         RIA -> LEI, method adv_1p (the firm's own Form ADV Item 1.P, and the LEI exists in GLEIF) or
                       name_city (no 1.P: exact normalized legal name + same city + state in GLEIF's legal or HQ
                       address, unique on both sides).

  build [--adv DIR] [--bd FILE] [--gleif ZIP] [--date YYYY-MM-DD]
  fetch-bd      download the newest broker-dealer file into data/raw/broker_dealers/ (needs SEC_UA)
"""
import argparse
import collections
import csv
import gzip
import io
import json
import os
import re
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
BD_PAGE = "https://www.sec.gov/help/foiadocsbdfoiahtm.html"
BD_FILE_RE = re.compile(r"/files/data/broker-dealers/company-information-about-active-broker-dealers/(bd(\d{2})(\d{2})"
                        r"(\d{2})\.txt)")

SUFFIX = {"LLC", "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LIMITED", "LP", "LLP", "PC",
          "PLLC", "NA", "AND", "THE"}


def norm_name(s):
    s = (s or "").upper().replace("&", " AND ")
    s = re.sub(r"[.,'\"()]", "", s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    words = s.split()
    while words and words[0] == "THE":
        words.pop(0)
    while words and words[-1] in SUFFIX:
        words.pop()
    return " ".join(words)


# --- Form ADV text --------------------------------------------------------------------------------------------------

def _after(text, pattern):
    """Lines after the line matching `pattern`, up to the next item header."""
    m = re.search(pattern, text, re.M)
    if not m:
        return []
    out = []
    for line in text[m.end():].splitlines()[1:]:
        if re.match(r"^[A-Z]\.\s{2,}", line) or re.match(r"^\d+\.\s{2,}", line):
            break
        out.append(line.strip())
    return out


def parse_adv_ids(text):
    name = next((x for x in _after(text, r"^A\.\s+Your full legal name.*$") if x), "")
    m = re.search(r"^D\.\s+\(1\) If you are registered with the SEC as an investment adviser, your SEC file number:"
                  r"[ \t]*(80\d-\d+)?", text, re.M)
    sec = m.group(1) or "" if m else ""
    ciks = []
    m = re.search(r"all of your CIK numbers:\s*\n\s*CIK Number\s*\n((?:\s*\d+\s*\n)+)", text)
    if m:
        ciks = [str(int(x)) for x in m.group(1).split()]
    lei = next((x for x in _after(text, r"^P\.\s+Provide your Legal Entity Identifier.*$") if x), "")
    lei = lei if re.fullmatch(r"[A-Z0-9]{20}", lei) else ""
    return {"legal_name": name, "sec_number": sec, "ciks": ciks, "lei": lei}


def parse_related(text):
    """Schedule D 7.A related persons that have a broker-dealer (8-) SEC file number."""
    out = []
    parts = re.split(r"^1\.\s+Legal Name of Related Person:\s*$", text, flags=re.M)[1:]
    for p in parts:
        lines = p.splitlines()
        name = next((x.strip() for x in lines if x.strip()), "")
        m = re.search(r"\(e\.g\., 801-, 8-, 866-, 802-\)\s*\n\s*(\d+)\s*-\s*(\d+)", p)
        if not m or m.group(1) != "8":
            continue
        c = re.search(r"\(a\)\s+CRD Number \(if any\):\s*\n\s*(\d+)", p)
        out.append({"name": name, "sec_number": f"8-{int(m.group(2))}", "crd": c.group(1) if c else ""})
    return out


def read_adv(adv_dir):
    out = {}
    for p in sorted(Path(adv_dir).glob("*.txt.gz")):
        with gzip.open(p, "rt", errors="replace") as fh:
            text = fh.read()
        out[p.name.split(".")[0]] = {**parse_adv_ids(text), "related": parse_related(text)}
    return out


# --- broker-dealers -------------------------------------------------------------------------------------------------

def _file_number(s):
    s = s.strip()
    if not s.isdigit() or len(s) < 4:
        return s
    return f"{int(s[:3])}-{int(s[3:])}"


def read_bd_list(path):
    raw = Path(path).read_bytes()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-16-le")
    out = []
    for line in text.lstrip("\ufeff").splitlines():
        f = line.split("\t")
        if len(f) < 8 or not f[0].strip().isdigit():
            continue
        out.append({"cik": str(int(f[0])), "sec_number": _file_number(f[2]), "name": f[1].strip(),
                    "street": f[3].strip(), "street2": f[4].strip(), "city": f[5].strip(), "state": f[6].strip(),
                    "zip": f[7].strip()})
    return out


def _unique(d):
    return {k: next(iter(v)) for k, v in d.items() if len(v) == 1}


def match_broker_dealers(bds, adv, firms, formd):
    """-> (broker_dealer rows, bd_affiliation rows). adv: crd -> parse_adv_ids + related; firms: crd -> name, state;
    formd: rows with bd_crd, bd_name."""
    related = collections.defaultdict(collections.Counter)
    rias_of = collections.defaultdict(set)
    for crd, a in adv.items():
        for r in a.get("related", []):
            rias_of[r["sec_number"]].add(crd)
            if r["crd"]:
                related[r["sec_number"]][r["crd"]] += 1
    by_cik = collections.defaultdict(set)
    for crd, a in adv.items():
        for c in a.get("ciks", []):
            by_cik[c].add(crd)
    by_cik = _unique(by_cik)
    by_name = collections.defaultdict(set)
    for crd, f in firms.items():
        for n in {norm_name(f.get("name")), norm_name(adv.get(crd, {}).get("legal_name"))} - {""}:
            by_name[(n, f.get("state") or "")].add(crd)
    by_name = _unique(by_name)
    fd = collections.defaultdict(set)
    for r in formd:
        if r.get("bd_crd") and norm_name(r.get("bd_name")):
            fd[norm_name(r["bd_name"])].add(r["bd_crd"])
    fd = _unique(fd)

    rows, crd_of = [], {}
    for b in bds:
        crd = how = ""
        cnt = related.get(b["sec_number"])
        if cnt:
            top, n = cnt.most_common(1)[0]
            if n * 2 > sum(cnt.values()):
                crd, how = top, "adv_related"
        if not crd and b["cik"] in by_cik:
            crd, how = by_cik[b["cik"]], "cik"
        if not crd and (norm_name(b["name"]), b["state"]) in by_name:
            crd, how = by_name[(norm_name(b["name"]), b["state"])], "name_state"
        if not crd and norm_name(b["name"]) in fd:
            crd, how = fd[norm_name(b["name"])], "formd"
        crd_of[b["sec_number"]] = crd
        rows.append({**b, "crd": crd, "crd_match": how, "ria_crd": crd if crd and crd in firms else "",
                     "affiliated_rias": len(rias_of.get(b["sec_number"], set()) - {crd})})
    names = {b["sec_number"]: b["name"] for b in bds}
    aff = []
    for crd in sorted(adv):
        seen = set()
        for r in adv[crd].get("related", []):
            if r["sec_number"] in seen:
                continue
            seen.add(r["sec_number"])
            aff.append({"ria_crd": crd, "bd_sec_number": r["sec_number"],
                        "bd_crd": r["crd"] or crd_of.get(r["sec_number"], ""),
                        "bd_name": names.get(r["sec_number"], r["name"]),
                        "bd_active": "true" if r["sec_number"] in names else "false"})
    return rows, aff


# --- LEI ------------------------------------------------------------------------------------------------------------

G_COLS = {"lei": "LEI", "name": "Entity.LegalName", "city": "Entity.LegalAddress.City",
          "state": "Entity.LegalAddress.Region", "country": "Entity.LegalAddress.Country",
          "hq_city": "Entity.HeadquartersAddress.City", "hq_state": "Entity.HeadquartersAddress.Region",
          "hq_country": "Entity.HeadquartersAddress.Country", "entity_status": "Entity.EntityStatus",
          "status": "Registration.RegistrationStatus"}


def _region(s):
    s = (s or "").upper()
    return s[3:] if s.startswith("US-") else s


def read_gleif(zip_path, want):
    """GLEIF golden copy -> rows for US entities (legal or HQ address) plus any LEI in `want`."""
    out = []
    with zipfile.ZipFile(zip_path) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".csv"))
        with zf.open(name) as raw:
            r = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))
            head = next(r)
            ix = {k: head.index(v) for k, v in G_COLS.items()}
            for row in r:
                g = {k: row[i] for k, i in ix.items()}
                if g["country"] != "US" and g["hq_country"] != "US" and g["lei"] not in want:
                    continue
                out.append({"lei": g["lei"], "name": g["name"], "city": g["city"].upper().strip(),
                            "state": _region(g["state"]), "hq_city": g["hq_city"].upper().strip(),
                            "hq_state": _region(g["hq_state"]), "entity_status": g["entity_status"],
                            "status": g["status"]})
    return out


def match_lei(adv, firms, gleif):
    """-> firm_lei rows. adv: crd -> parse_adv_ids; firms: crd -> city, state."""
    by_lei = {g["lei"]: g for g in gleif}

    def row(crd, g, method):
        return {"crd": crd, "lei": g["lei"], "method": method, "gleif_name": g["name"], "gleif_status": g["status"],
                "entity_status": g["entity_status"], "gleif_city": g["hq_city"] or g["city"],
                "gleif_state": g["hq_state"] or g["state"]}

    out, claimed = [], set()
    for crd, a in sorted(adv.items()):
        if a.get("lei") and a["lei"] in by_lei:
            out.append(row(crd, by_lei[a["lei"]], "adv_1p"))
            claimed.add(a["lei"])
    g_key = collections.defaultdict(set)
    for g in gleif:
        n = norm_name(g["name"])
        if n:
            g_key[(n, g["city"], g["state"])].add(g["lei"])
            if g["hq_city"]:
                g_key[(n, g["hq_city"], g["hq_state"])].add(g["lei"])
    f_key = collections.defaultdict(set)
    for crd, a in adv.items():
        if a.get("lei"):
            continue  # self-reported (even if not in GLEIF): don't second-guess the firm
        f = firms.get(crd, {})
        n = norm_name(a.get("legal_name") or f.get("name"))
        if n and f.get("city") and f.get("state"):
            f_key[(n, f["city"].upper().strip(), f["state"])].add(crd)
    for key, crds in sorted(f_key.items()):
        leis = g_key.get(key, set())
        if len(crds) == 1 and len(leis) == 1:
            lei = next(iter(leis))
            if lei not in claimed:
                out.append(row(next(iter(crds)), by_lei[lei], "name_city"))
                claimed.add(lei)
    lei_crds = collections.Counter(r["lei"] for r in out)
    return sorted((r for r in out if lei_crds[r["lei"]] == 1), key=lambda r: int(r["crd"]) if r["crd"].isdigit()
                  else 0)


# --- build ----------------------------------------------------------------------------------------------------------

def _write(path, rows, fields):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _newest(pattern):
    c = sorted(Path(ROOT / "data").glob(pattern))
    return c[-1] if c else None


def _read_formd(path):
    if not path or not Path(path).exists():
        return []
    with gzip.open(path, "rt", newline="") as fh:
        return [{"bd_crd": r.get("bd_crd", ""), "bd_name": r.get("bd_name", "")} for r in csv.DictReader(fh)]


BD_FIELDS = ["sec_number", "cik", "name", "street", "street2", "city", "state", "zip", "crd", "crd_match", "ria_crd",
             "affiliated_rias"]
AFF_FIELDS = ["ria_crd", "bd_sec_number", "bd_crd", "bd_name", "bd_active"]
LEI_FIELDS = ["crd", "lei", "method", "gleif_name", "gleif_status", "entity_status", "gleif_city", "gleif_state"]


def build(adv_dir, bd_file, gleif_zip, firms_json, formd_path, out_root, run_date=None, log=print):
    out = Path(out_root) / (run_date or date.today().isoformat())
    out.mkdir(parents=True, exist_ok=True)
    with gzip.open(firms_json, "rt") as fh:
        firms = json.load(fh)
    adv = read_adv(adv_dir)
    log(f"adv: {len(adv):,} firms")
    bds, aff = match_broker_dealers(read_bd_list(bd_file), adv, firms, _read_formd(formd_path))
    _write(out / "broker_dealers.csv", bds, BD_FIELDS)
    _write(out / "bd_affiliations.csv", aff, AFF_FIELDS)
    gleif = read_gleif(gleif_zip, {a["lei"] for a in adv.values() if a.get("lei")})
    log(f"gleif: {len(gleif):,} US/wanted entities")
    lei = match_lei(adv, firms, gleif)
    _write(out / "firm_lei.csv", lei, LEI_FIELDS)
    summary = {"bd_file": str(bd_file), "adv_dir": str(adv_dir), "gleif": str(gleif_zip),
               "broker_dealers": len(bds), "bd_with_crd": collections.Counter(b["crd_match"] for b in bds),
               "dual_registered": sum(1 for b in bds if b["ria_crd"]), "bd_affiliations": len(aff),
               "adv_lei_self_reported": sum(1 for a in adv.values() if a.get("lei")),
               "firm_lei": len(lei), "firm_lei_by_method": collections.Counter(r["method"] for r in lei)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    log(json.dumps(summary))
    return out


def fetch_bd(dest_dir=RAW / "broker_dealers"):
    ua = os.environ.get("SEC_UA")
    if not ua:
        raise SystemExit("set SEC_UA (the SEC asks for a declared User-Agent)")

    def get(url):
        return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=60).read()
    page = get(BD_PAGE).decode("utf-8", "replace")
    files = sorted({m.group(1): (m.group(4), m.group(2)) for m in BD_FILE_RE.finditer(page)}.items(),
                   key=lambda kv: kv[1])
    if not files:
        raise SystemExit(f"no broker-dealer files linked from {BD_PAGE}")
    name = files[-1][0]
    dest = Path(dest_dir) / name
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(get("https://www.sec.gov/files/data/broker-dealers/"
                             f"company-information-about-active-broker-dealers/{name}"))
    print(dest)
    return dest


def _newest_bd():
    files = list((RAW / "broker_dealers").glob("bd*.txt"))
    return max(files, key=lambda p: (p.stem[6:8], p.stem[2:4], p.stem[4:6])) if files else None  # bdMMDDYY


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--adv", help="Form ADV text folder (default: newest data/raw/adv_current/<date>)")
    b.add_argument("--bd", help="broker-dealer file (default: newest data/raw/broker_dealers/bd*.txt)")
    b.add_argument("--gleif", help="GLEIF golden copy zip (default: newest data/raw/gleif/*.zip)")
    b.add_argument("--date")
    b.add_argument("--out", default=str(ROOT / "data" / "firm_ids"))
    sub.add_parser("fetch-bd")
    a = ap.parse_args(argv)
    if a.cmd == "fetch-bd":
        fetch_bd()
        return
    adv = Path(a.adv) if a.adv else _newest("raw/adv_current/20*")
    bd = Path(a.bd) if a.bd else _newest_bd()
    gl = Path(a.gleif) if a.gleif else _newest("raw/gleif/*.zip")
    if not (adv and bd and gl):
        raise SystemExit(f"missing input: adv={adv} bd={bd} gleif={gl}")
    build(adv, bd, gl, ROOT / "data" / "events" / "snapshot" / "firms.json.gz",
          _newest("formd/20*/recipients.csv.gz"), a.out, a.date)


if __name__ == "__main__":
    main()
