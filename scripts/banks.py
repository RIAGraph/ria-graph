"""Banks and trust companies with trust powers, and their fiduciary assets every quarter since 2001.

Sources (all public, no key):
  - FFIEC CDR bulk Call Reports (cdr.ffiec.gov): Schedule RC-T (fiduciary and related services) and the POR file
    (name, address, FDIC cert) per quarter. Banks with over $250M fiduciary assets (or large trust income) file
    RC-T every quarter; the rest file it in Q4 only. The download page is an ASP.NET form; `fetch-cdr` drives it.
  - FFIEC NIC (ffiec.gov/npw) attributes and relationships, keyed by RSSD: charter type, regulator, website, parent
    holding company. NIC is the only public list of non-depository state trust companies (they file no Call
    Report). ffiec.gov refuses scripts (403), so the zips are fetched in a Chrome tab and posted to `serve-nic`.
    NIC also lists the OCC national trust banks, so no separate OCC list is needed.
  - FDIC BankFind API (api.fdic.gov): trust-powers code, website and holding company for insured banks.
  - Form ADV (events/snapshot/firms.json.gz): trust companies that are also registered advisers -> crd.

  .venv/bin/python scripts/banks.py fetch-cdr [--data data] [--since 2001]   (skips quarters already fetched)
  .venv/bin/python scripts/banks.py fetch-fdic [--data data]
  .venv/bin/python scripts/banks.py serve-nic [--data data]   then, in a Chrome tab on
      https://www.ffiec.gov/npw/FinancialReport/DataDownload, run the snippet `banks.py js` prints (DevTools console)
  .venv/bin/python scripts/banks.py build [--data data] --out data/banks/<date>

Raw files: data/raw/banks/cdr/<YYYYMMDD>/{rct,por}.tsv.gz, data/raw/banks/fdic/<date>/institutions.json.gz,
data/raw/banks/nic/<date>/{CSV_ATTRIBUTES_ACTIVE,CSV_RELATIONSHIPS}.zip
Outputs (money in $ millions; RC-T reports $ thousands):
  banks_trust.csv          rssd, name, charter, regulator, entity_type, parent_rssd, parent, city, state, website,
                           fdic_cert, trust_powers, rct_period, fiduciary_assets_m, managed_m, non_managed_m,
                           managed_accounts, non_managed_accounts, custody_m, fiduciary_income_m, crd, crd_match
  bank_trust_quarters.csv.gz  rssd, period, fiduciary_assets_m, managed_m, non_managed_m, managed_accounts,
                           non_managed_accounts, custody_m, personal_trust_m, retirement_m, ira_m,
                           foundation_endowment_m, fiduciary_income_m
  summary.json
"""
import argparse
import collections
import concurrent.futures
import csv
import gzip
import html
import http.cookiejar
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
csv.field_size_limit(10**8)

CDR_URL = "https://cdr.ffiec.gov/public/PWS/DownloadBulkData.aspx"
CDR_PRODUCT = "ReportingSeriesSinglePeriod"
FDIC_URL = "https://api.fdic.gov/banks/institutions"
FDIC_FIELDS = ["CERT", "FED_RSSD", "NAME", "CITY", "STALP", "WEBADDR", "TRUST", "BKCLASS", "REGAGNT", "RSSDHCR",
               "NAMEHCR", "ACTIVE", "ASSET"]
NIC_ORIGIN = "https://www.ffiec.gov"
NIC_FILES = {"attributes_active": "/npw/FinancialReport/ReturnAttributesActiveZipFileCSV",
             "relationships": "/npw/FinancialReport/ReturnRelationshipsZipFileCSV"}
NIC_PORT = 8767
UA = "Mozilla/5.0 (riagraph banks.py)"


# ---------- fetch: FFIEC CDR ----------

def _form_fields(page):
    return {n: html.unescape(v) for n, v in
            re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', page)}


def cdr_periods(page):
    """Options of the dates list after the product is picked -> [(value, 'YYYYMMDD')], newest first."""
    sel = page.split('id="DatesDropDownList"', 1)[-1].split("</select>", 1)[0]
    out = []
    for value, label in re.findall(r'<option[^>]*value="([^"]+)"[^>]*>\s*([^<]+?)\s*<', sel):
        m = re.match(r"(\d{2})/(\d{2})/(\d{4})$", label)
        if m:
            out.append((value, f"{m[3]}{m[1]}{m[2]}"))
    return out


def keep_rct_por(zbytes):
    """Bulk 'all schedules' zip -> (rct_text, por_text); RC-T comes split in parts that share IDRSSD rows."""
    with zipfile.ZipFile(io.BytesIO(zbytes)) as z:
        names = z.namelist()
        por = next(n for n in names if " POR " in n)
        parts = sorted(n for n in names if "Schedule RCT " in n)
        return [z.read(n).decode("latin-1") for n in parts], z.read(por).decode("latin-1")


class CDR:
    P = "ctl00$MainContentHolder$"

    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.op.addheaders = [("User-Agent", UA)]
        self.page = self.op.open(CDR_URL, timeout=120).read().decode()

    def _post(self, data):
        f = _form_fields(self.page)
        f.update(data)
        return self.op.open(CDR_URL, urllib.parse.urlencode(f).encode(), timeout=600)

    def periods(self):
        self.page = self._post({"__EVENTTARGET": self.P + "ListBox1", self.P + "ListBox1": CDR_PRODUCT}).read().decode()
        return cdr_periods(self.page)

    def download(self, value):
        base = {self.P + "ListBox1": CDR_PRODUCT, self.P + "DatesDropDownList": value}
        self.page = self._post({**base, "__EVENTTARGET": self.P + "DatesDropDownList"}).read().decode()
        base[self.P + "FormatType"] = "TSVRadioButton"
        self.page = self._post({**base, "__EVENTTARGET": self.P + "TSVRadioButton"}).read().decode()
        r = self._post({**base, "__EVENTTARGET": "", self.P + "TabStrip1$Download_0": "Download"})
        if "zip" not in (r.headers.get("Content-Type", "") + r.headers.get("Content-Disposition", "")):
            raise RuntimeError(f"CDR returned {r.headers.get('Content-Type')} for period {value}")
        return r.read()


def _fetch_quarter(value, d):
    for attempt in range(3):
        try:
            cdr = CDR()
            cdr.periods()
            rct, por = keep_rct_por(cdr.download(value))
            break
        except Exception as e:  # noqa: BLE001 - retry any network/form hiccup with a fresh session
            print(f"{d.name}: {e}; retrying", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    else:
        raise RuntimeError(f"{d.name}: CDR download failed 3 times")
    d.mkdir(parents=True, exist_ok=True)
    for i, part in enumerate(rct, 1):
        with gzip.open(d / f"rct{i}.tsv.gz", "wt", encoding="utf-8") as fh:
            fh.write(part)
    with gzip.open(d / "por.tsv.gz", "wt", encoding="utf-8") as fh:  # written last: marks the quarter done
        fh.write(por)
    print(f"{d.name}: {len(rct)} RC-T part(s)", file=sys.stderr)


def fetch_cdr(data, since="2001", workers=3):
    """Every quarter since `since` not fetched yet; each download takes minutes on CDR's side, so run a few at once."""
    base = data / "raw" / "banks" / "cdr"
    todo = [(v, base / ymd) for v, ymd in CDR().periods() if ymd[:4] >= since and not (base / ymd / "por.tsv.gz").exists()]
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        for f in concurrent.futures.as_completed([ex.submit(_fetch_quarter, v, d) for v, d in todo]):
            f.result()


# ---------- fetch: FDIC ----------

def fetch_fdic(data, today=None):
    out = data / "raw" / "banks" / "fdic" / (today or date.today().isoformat())
    out.mkdir(parents=True, exist_ok=True)
    rows, offset = [], 0
    while True:
        q = urllib.parse.urlencode({"filters": "ACTIVE:1", "fields": ",".join(FDIC_FIELDS), "limit": 10000,
                                    "offset": offset, "format": "json"})
        req = urllib.request.Request(f"{FDIC_URL}?{q}", headers={"User-Agent": UA})
        page = json.load(urllib.request.urlopen(req, timeout=120))
        batch = [d["data"] for d in page["data"]]
        rows += batch
        offset += len(batch)
        if not batch or offset >= page["meta"]["total"]:
            break
    with gzip.open(out / "institutions.json.gz", "wt") as fh:
        json.dump(rows, fh)
    print(f"FDIC: {len(rows)} active institutions -> {out}", file=sys.stderr)


# ---------- fetch: NIC through Chrome ----------

def nic_js():
    files = json.dumps(NIC_FILES)
    return (f"(async () => {{ const files = {files};\n"
            f"  for (const [name, path] of Object.entries(files)) {{\n"
            f"    const b = await (await fetch(path)).blob();\n"
            f"    const r = await fetch('http://127.0.0.1:{NIC_PORT}/file?name=' + name, "
            f"{{method: 'POST', body: b}});\n"
            f"    console.log(name, b.size, r.status); }}\n"
            f"  return 'done'; }})()")


def serve_nic(data, today=None):
    out = data / "raw" / "banks" / "nic" / (today or date.today().isoformat())
    out.mkdir(parents=True, exist_ok=True)
    got = set()

    class H(BaseHTTPRequestHandler):
        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", NIC_ORIGIN)
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def do_OPTIONS(self):  # noqa: N802
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_POST(self):  # noqa: N802
            name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0]
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            ok = name in NIC_FILES and body[:2] == b"PK"
            if ok:
                (out / f"{name}.zip").write_bytes(body)
                got.add(name)
                print(f"saved {name}.zip ({len(body):,} bytes)", file=sys.stderr)
            self.send_response(200 if ok else 400)
            self._cors()
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", NIC_PORT), H)
    print(f"waiting on 127.0.0.1:{NIC_PORT}; run `banks.py js` output in a Chrome tab on {NIC_ORIGIN}/npw/",
          file=sys.stderr)
    while got != set(NIC_FILES):
        srv.handle_request()
    print(f"NIC -> {out}", file=sys.stderr)


# ---------- build ----------

# RC-T items (RCFD = consolidated, filed by banks with foreign offices; RCON = domestic; RCFD wins when present).
AMOUNTS = {  # $ thousands -> $ millions
    "managed_m": ["B894"], "non_managed_m": ["B895"], "custody_m": ["B898"],
    "personal_trust_m": ["B868", "B869"],
    "retirement_m": ["B872", "B873", "B876", "B877", "B880", "B881"],
    "ira_m": ["J259", "J260"], "foundation_endowment_m": ["J255", "J256"],
}
COUNTS = {"managed_accounts": ["B896"], "non_managed_accounts": ["B897"]}
QUARTER_COLS = ["fiduciary_assets_m", "managed_m", "non_managed_m", "managed_accounts", "non_managed_accounts",
                "custody_m", "personal_trust_m", "retirement_m", "ira_m", "foundation_endowment_m",
                "fiduciary_income_m"]
TRUST_COLS = ["rssd", "name", "charter", "regulator", "entity_type", "parent_rssd", "parent", "city", "state",
              "website", "fdic_cert", "fiduciary_powers", "rct_period", "fiduciary_assets_m", "managed_m",
              "non_managed_m", "managed_accounts", "non_managed_accounts", "custody_m", "fiduciary_income_m", "crd",
              "crd_match"]


def _tsv_rows(text):
    """CDR tab file -> dict rows; the second line describes each column and is skipped."""
    lines = text.splitlines()
    if len(lines) < 2:
        return []
    header = [h.strip('"') for h in lines[0].split("\t")]
    out = []
    for line in lines[2:]:
        vals = line.split("\t")
        if vals and vals[0].strip():
            out.append(dict(zip(header, (v.strip() for v in vals))))
    return out


def _item(r, code):
    for prefix in ("RCFD", "RCON"):
        v = r.get(prefix + code, "")
        if v != "":
            return float(v)
    return None


def _sum(r, codes):
    vals = [_item(r, c) for c in codes]
    vals = [v for v in vals if v is not None]
    return sum(vals) if vals else None


def parse_rct(parts):
    """RC-T part files of one quarter -> {rssd: {powers, exercised, activity, amounts in $M, counts, income}}."""
    merged = {}
    for text in parts:
        for r in _tsv_rows(text):
            merged.setdefault(r["IDRSSD"], {}).update(r)
    out = {}
    for rssd, r in merged.items():
        row = {"powers": r.get("RCONA345") or r.get("RCFDA345", ""),
               "exercised": r.get("RCONA346") or r.get("RCFDA346", ""),
               "activity": r.get("RCONB867") or r.get("RCFDB867", "")}
        for k, codes in AMOUNTS.items():
            v = _sum(r, codes)
            row[k] = None if v is None else round(v / 1000, 3)
        for k, codes in COUNTS.items():
            v = _sum(r, codes)
            row[k] = None if v is None else int(v)
        m, n = row["managed_m"], row["non_managed_m"]
        row["fiduciary_assets_m"] = None if m is None and n is None else round((m or 0) + (n or 0), 3)
        inc = r.get("RIAD4070", "")
        row["fiduciary_income_m"] = round(float(inc) / 1000, 3) if inc != "" else None
        out[rssd] = row
    return out


def charter(a):
    """NIC charter type (+ federal/state authority) -> our label; None for credit unions, holding companies etc."""
    t, federal = a.get("CHTR_TYPE_CD", ""), a.get("CHTR_AUTH_CD", "") == "1"
    if t == "200":
        return "national bank" if federal else "state bank"
    if t == "250":
        return "national trust" if federal else "state trust"
    if t in ("300", "310", "320"):
        return "savings"
    if t == "340":
        return "state bank"
    return None


def parents(rels):
    """NIC relationships -> {offspring rssd: direct controlling parent rssd} (current links, highest equity)."""
    best = {}
    for r in rels:
        if r.get("RELN_LVL") != "1" or r.get("CTRL_IND") != "1" or r.get("DT_END") != "99991231":
            continue
        child, pct = r["ID_RSSD_OFFSPRING"], float(r.get("PCT_EQUITY") or 0)
        if child not in best or pct > best[child][0]:
            best[child] = (pct, r["#ID_RSSD_PARENT"])
    return {k: v[1] for k, v in best.items()}


US_STATES = set("""AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC
ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU AS MP""".split())
NAME_DROP = {"THE", "INC", "LLC", "LTD", "CORP", "CORPORATION", "NA", "N A", "NATIONAL ASSOCIATION", "FSB", "SSB"}
NAME_ABBREV = {"COMPANY": "CO", "TR": "TRUST", "BK": "BANK", "NATL": "NATIONAL", "ASSN": "ASSOCIATION"}


def name_key(name):
    s = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper().replace("N.A.", " NA ").replace("&", " AND "))
    s = re.sub(r"\bNATIONAL ASSOCIATION\b", " ", s)
    words = [NAME_ABBREV.get(w, w) for w in s.split()]
    return " ".join(w for w in words if w not in NAME_DROP)


def ria_index(firms):
    idx = collections.defaultdict(list)
    for crd, f in firms.items():
        idx[(name_key(f.get("name")), (f.get("state") or "").upper())].append((crd, (f.get("city") or "").upper()))
    return idx


def match_ria(idx, name, city, state):
    """Same name in the same state -> (crd, how); a city match breaks ties; anything still ambiguous -> no match."""
    hits = idx.get((name_key(name), (state or "").upper()), [])
    if len(hits) == 1:
        return hits[0][0], "name_state"
    same_city = [c for c, cy in hits if cy == (city or "").upper().strip()]
    if len(same_city) == 1:
        return same_city[0], "name_state_city"
    return "", ""


def _zip_csv(path):
    with zipfile.ZipFile(path) as z:
        name = z.namelist()[0]
        with z.open(name) as fh:
            yield from csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1", newline=""))


def _newest_dir(base):
    dirs = sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
    if not dirs:
        raise SystemExit(f"nothing under {base}; run the fetch first")
    return dirs[-1]


def _gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return fh.read()


def _iso(ymd):
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"


def _clean(v):
    v = (v or "").strip()
    return "" if v == "0" else v


def _fmt(v):
    return "" if v is None else v


def build(data, out):
    data, out = Path(data), Path(out)
    raw = data / "raw" / "banks"
    nic_dir = _newest_dir(raw / "nic")
    attrs = {r["#ID_RSSD"]: r for r in _zip_csv(nic_dir / "attributes_active.zip")}
    parent_of = parents(_zip_csv(nic_dir / "relationships.zip"))
    fdic = {str(r.get("FED_RSSD")): r for r in json.loads(_gz(_newest_dir(raw / "fdic") / "institutions.json.gz"))}
    with gzip.open(data / "events" / "snapshot" / "firms.json.gz", "rt") as fh:
        idx = ria_index(json.load(fh))

    quarters, latest, last_q4, por_name = [], {}, {}, {}
    qdirs = sorted(d for d in (raw / "cdr").iterdir() if (d / "por.tsv.gz").exists())
    newest_q = qdirs[-1].name if qdirs else ""
    flags = {}
    for d in qdirs:
        period = _iso(d.name)
        for r in _tsv_rows(_gz(d / "por.tsv.gz")):
            por_name[r["IDRSSD"]] = (r.get("Financial Institution Name", ""), r.get("Financial Institution City", ""),
                                     r.get("Financial Institution State", ""), r.get("FDIC Certificate Number", ""))
        rct = parse_rct([_gz(p) for p in sorted(d.glob("rct*.tsv.gz"))])
        for rssd, r in rct.items():
            if d.name == newest_q:
                flags[rssd] = r["powers"]
            if d.name.endswith("1231") and r["fiduciary_income_m"] is not None:
                last_q4[rssd] = r["fiduciary_income_m"]
            if r["fiduciary_assets_m"] is None:
                continue
            q = {"rssd": rssd, "period": period, **{k: r[k] for k in QUARTER_COLS}}
            quarters.append(q)
            latest[rssd] = q

    rows = []
    for rssd, a in attrs.items():
        kind = charter(a)
        if not kind:
            continue
        if not (kind.endswith("trust") or flags.get(rssd) == "true"):
            continue
        name = _clean(a.get("NM_LGL")) or por_name.get(rssd, ("",))[0]
        city, state = _clean(a.get("CITY")), _clean(a.get("STATE_ABBR_NM"))
        if state not in US_STATES:  # foreign trust subsidiaries of US banks
            continue
        f = fdic.get(rssd, {})
        website = (_clean(a.get("URL")) or f.get("WEBADDR") or "").lower()
        reg = _clean(a.get("PRIM_FED_REG")) or "state"
        parent = parent_of.get(rssd, "")
        q = latest.get(rssd, {})
        crd, how = match_ria(idx, name, city, state)
        cert = _clean(a.get("ID_FDIC_CERT")) or (str(f.get("CERT")) if f.get("CERT") else "")
        rows.append({
            "rssd": rssd, "name": name, "charter": kind, "regulator": reg, "entity_type": _clean(a.get("ENTITY_TYPE")),
            "parent_rssd": parent, "parent": _clean(attrs.get(parent, {}).get("NM_LGL")) if parent else "",
            "city": city, "state": state, "website": website, "fdic_cert": cert,
            "fiduciary_powers": flags.get(rssd, ""), "rct_period": q.get("period", ""),
            **{k: _fmt(q.get(k)) for k in ["fiduciary_assets_m", "managed_m", "non_managed_m", "managed_accounts",
                                           "non_managed_accounts", "custody_m"]},
            "fiduciary_income_m": _fmt(last_q4.get(rssd)), "crd": crd, "crd_match": how})
    rows.sort(key=lambda r: -float(r["fiduciary_assets_m"] or 0))
    keep = {r["rssd"] for r in rows}
    quarters = sorted((q for q in quarters if q["rssd"] in keep), key=lambda q: (int(q["rssd"]), q["period"]))

    out.mkdir(parents=True, exist_ok=True)
    with open(out / "banks_trust.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, TRUST_COLS)
        w.writeheader()
        w.writerows(rows)
    with gzip.open(out / "bank_trust_quarters.csv.gz", "wt", newline="") as fh:
        w = csv.DictWriter(fh, ["rssd", "period", *QUARTER_COLS])
        w.writeheader()
        w.writerows({k: _fmt(v) for k, v in q.items()} for q in quarters)
    summary = {"institutions": len(rows), "quarters": len(qdirs), "quarter_rows": len(quarters),
               "with_fiduciary_assets": sum(1 for r in rows if r["fiduciary_assets_m"] != ""),
               "by_charter": dict(collections.Counter(r["charter"] for r in rows)),
               "matched_ria": sum(1 for r in rows if r["crd"]),
               "fiduciary_assets_b": round(sum(float(r["fiduciary_assets_m"] or 0) for r in rows) / 1000, 1),
               "latest_quarter": _iso(newest_q) if newest_q else "", "nic": nic_dir.name}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ["fetch-cdr", "fetch-fdic", "serve-nic", "build"]:
        p = sub.add_parser(name)
        p.add_argument("--data", type=Path, default=ROOT / "data")
        if name == "fetch-cdr":
            p.add_argument("--since", default="2001")
        if name == "build":
            p.add_argument("--out", type=Path, required=True)
    sub.add_parser("js")
    a = ap.parse_args(argv)
    if a.cmd == "fetch-cdr":
        fetch_cdr(a.data, a.since)
    elif a.cmd == "fetch-fdic":
        fetch_fdic(a.data)
    elif a.cmd == "serve-nic":
        serve_nic(a.data)
    elif a.cmd == "js":
        print(nic_js())
    elif a.cmd == "build":
        print(json.dumps(build(a.data, a.out), indent=2))


if __name__ == "__main__":
    main()
