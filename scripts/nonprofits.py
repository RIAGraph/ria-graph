"""Endowments and foundations: their size, officers and trustees, and the investment managers they pay.

Sources (all public, no key):
  - IRS TEOS e-file index and XML zips (apps.irs.gov/pub/epostcard/990/xml/<year>/): every e-filed Form 990 and
    990-PF. The zips are 0.1-0.5 GB each; `fetch` reads each zip's central directory and then only the filings it
    needs, one HTTP range request each. Some months come in extra zips the index never names (2025_TEOS_XML_05B),
    so `fetch` probes the next letters. The big zips use Deflate64 (needs the `inflate64` package).
  - IRS Exempt Organizations Business Master File (irs.gov/pub/irs-soi/eo1-4.csv): the universe, NTEE code,
    foundation code, assets. irs.gov drops connections mid-file, so each file is checked for completeness.
  - Form ADV (events/snapshot/firms.json.gz): investment managers named as contractors -> RIA crd.
  - Form 13F (raw/13f/*form13f.zip) and Form D (formd/<date>/{offerings,people}.csv.gz), optional: nonprofits that
    file 13F, and Form D offerings the nonprofit issued or is named on, matched by name and state.
  ProPublica's Nonprofit Explorer API is not used (non-commercial licence).

  .venv/bin/python scripts/nonprofits.py fetch [--data data] [--prefilter 20000000] [--workers 6]
  .venv/bin/python scripts/nonprofits.py build [--data data] --out data/nonprofits/<date> [--floor 25000000]

Raw files (data/raw/nonprofits/): index/index_<year>.csv.gz, bmf/<date>/bmf.csv.gz, xml/<object_id>.xml.gz,
selected.json ({ein: object_id of the latest 990 or 990-PF in the two newest index years}).
Outputs (money in $ millions):
  nonprofits.csv            ein, name, kind, ntee, foundation_code, city, state, phone, website, principal_officer,
                            return_type, tax_period, total_assets_m, book_assets_m, investments_public_m,
                            investments_other_m, endowment_eoy_m, endowment_boy_m, grants_paid_m, officers,
                            investment_managers, investment_fees_m, object_id
  nonprofit_officers.csv    ein, name, title, hours, compensation, is_trustee, is_officer, is_key_employee,
                            is_former, is_entity, tax_period (no addresses: 990-PF officer addresses are often homes)
                            cik_13f, f13_match, f13_period, f13_value_m (the nonprofit's own 13F, if it files one),
                            formd_vehicles
  nonprofit_contractors.csv ein, name, services, compensation, city, state, is_investment, crd, crd_match, tax_period
  nonprofit_formd.csv       ein, cik, issuer, link (issuer | related_entity), roles, offerings, first_filed,
                            last_filed, is_fund, fund_type, amount_sold_m
  summary.json
kind: private_foundation (990-PF, fair market value of assets >= floor) | endowment (990 with a Schedule D endowment
fund and total assets >= floor) | other (990, public + other securities >= floor).
"""
import argparse
import collections
import concurrent.futures
import csv
import gzip
import io
import json
import re
import string
import struct
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
csv.field_size_limit(10**8)

TEOS = "https://apps.irs.gov/pub/epostcard/990/xml"
BMF_URL = "https://www.irs.gov/pub/irs-soi/eo{}.csv"
BMF_COLS = ["EIN", "NAME", "ICO", "STREET", "CITY", "STATE", "ZIP", "GROUP", "SUBSECTION", "AFFILIATION",
            "CLASSIFICATION", "RULING", "DEDUCTIBILITY", "FOUNDATION", "ACTIVITY", "ORGANIZATION", "STATUS",
            "TAX_PERIOD", "ASSET_CD", "INCOME_CD", "FILING_REQ_CD", "PF_FILING_REQ_CD", "ACCT_PD", "ASSET_AMT",
            "INCOME_AMT", "REVENUE_AMT", "NTEE_CD", "SORT_NAME"]
SUBSECTIONS = {"03", "92"}  # 501(c)(3) charities and foundations; 4947(a)(1) charitable trusts (file 990-PF)
FORMS = {"990", "990PF"}
FLOOR = 25_000_000
PREFILTER = 20_000_000
UA = "Mozilla/5.0 (riagraph nonprofits.py)"


# ---------- parsing ----------

def _strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _txt(el, path):
    if el is None:
        return ""
    v = el.findtext(path)
    return " ".join(v.split()) if v else ""


def _num(el, *paths):
    for p in paths:
        v = _txt(el, p)
        if v:
            try:
                return int(round(float(v)))
            except ValueError:
                continue
    return None


def _sum(*vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) if vals else None


def _hours(el, path):
    v = _txt(el, path)
    try:
        return float(v) if v else None
    except ValueError:
        return None


def _name(el):
    """PersonNm, or BusinessName line 1 (+ line 2) -> (name, is_entity)."""
    p = _txt(el, "PersonNm") or _txt(el, "ContractorName/PersonNm")
    if p:
        return p, ""
    for base in ("BusinessName", "ContractorName/BusinessName"):
        n = " ".join(x for x in (_txt(el, f"{base}/BusinessNameLine1Txt"), _txt(el, f"{base}/BusinessNameLine2Txt"))
                     if x)
        if n:
            return n, "1"
    return "", ""


def _website(v):
    v = (v or "").strip().lower()
    if not v or v in {"n/a", "na", "none", "n a", "0"} or "." not in v:
        return ""
    return re.sub(r"^https?://", "", v).rstrip("/")


def _flag(el, path):
    return "1" if _txt(el, path).upper() in {"X", "1", "TRUE"} else ""


INVEST_RE = re.compile(
    r"\bINV(EST(MENT)?S?)?\b\.?|\bASSET MANAGEMENT\b|\bASSET MGMT\b|\bPORTFOLIO\b|\bOCIO\b|\bWEALTH\b|"
    r"\bTRUSTEE\b|\bFIDUCIARY\b|\bMONEY MANAGE", re.I)


def is_investment_service(desc):
    d = (desc or "").upper().replace(".", " ")
    if re.search(r"\bINVESTIGAT", d):
        return False
    return bool(INVEST_RE.search(d))


def parse(xml_bytes):
    root = _strip_ns(ET.fromstring(xml_bytes))
    hdr = root.find("ReturnHeader")
    filer = hdr.find("Filer") if hdr is not None else None
    rd = root.find("ReturnData")
    rtype = _txt(hdr, "ReturnTypeCd")
    name = " ".join(x for x in (_txt(filer, "BusinessName/BusinessNameLine1Txt"),
                                _txt(filer, "BusinessName/BusinessNameLine2Txt")) if x)
    org = {"ein": _txt(filer, "EIN"), "name": name, "return_type": rtype,
           "tax_period": _txt(hdr, "TaxPeriodEndDt")[:7],
           "city": (_txt(filer, "USAddress/CityNm") or _txt(filer, "ForeignAddress/CityNm")).upper(),
           "state": _txt(filer, "USAddress/StateAbbreviationCd"), "phone": _txt(filer, "PhoneNum"),
           "schema": root.get("returnVersion", ""), "principal_officer": "", "endowment_eoy": None,
           "endowment_boy": None, "grants_paid": None}
    officers, contractors = [], []
    if rtype == "990PF":
        f = rd.find("IRS990PF")
        bs = f.find("Form990PFBalanceSheetsGrp")
        org["total_assets"] = _num(f, "FMVAssetsEOYAmt") or _num(bs, "TotalAssetsEOYFMVAmt") or \
            _num(bs, "TotalAssetsEOYAmt")
        org["book_assets"] = _num(bs, "TotalAssetsEOYAmt")
        org["investments_public"] = _sum(_num(bs, "CorporateStockEOYFMVAmt"), _num(bs, "CorporateBondsEOYFMVAmt"),
                                         _num(bs, "USGovernmentObligationsEOYFMVAmt"))
        org["investments_other"] = _num(bs, "OtherInvestmentsEOYFMVAmt")
        org["grants_paid"] = _num(f, "AnalysisOfRevenueAndExpenses/ContriPaidRevAndExpnssAmt")
        org["website"] = _website(_txt(f, ".//WebsiteAddressTxt"))
        for g in f.iter("OfficerDirTrstKeyEmplGrp"):
            n, ent = _name(g)
            officers.append({"name": n, "title": _txt(g, "TitleTxt"),
                             "hours": _hours(g, "AverageHrsPerWkDevotedToPosRt"),
                             "compensation": _sum(_num(g, "CompensationAmt"), _num(g, "EmployeeBenefitProgramAmt"),
                                                  _num(g, "ExpenseAccountOtherAllwncAmt")),
                             "is_trustee": "", "is_officer": "", "is_key_employee": "", "is_former": "",
                             "is_entity": ent})
        for g in f.iter("CompensationOfHghstPdCntrctGrp"):
            n, _ = _name(g)
            svc = _txt(g, "ServiceTypeTxt")
            contractors.append({"name": n, "services": svc, "compensation": _num(g, "CompensationAmt"),
                                "city": _txt(g, "USAddress/CityNm").upper(),
                                "state": _txt(g, "USAddress/StateAbbreviationCd"),
                                "is_investment": "1" if is_investment_service(svc) else ""})
    else:
        f = rd.find("IRS990")
        org["total_assets"] = _num(f, "TotalAssetsEOYAmt", "TotalAssetsGrp/EOYAmt")
        org["book_assets"] = org["total_assets"]
        org["investments_public"] = _num(f, "InvestmentsPubTradedSecGrp/EOYAmt")
        org["investments_other"] = _num(f, "InvestmentsOtherSecuritiesGrp/EOYAmt")
        org["website"] = _website(_txt(f, "WebsiteAddressTxt"))
        org["principal_officer"] = _txt(f, "PrincipalOfficerNm")
        sd = rd.find("IRS990ScheduleD")
        org["endowment_eoy"] = _num(sd, "CYEndwmtFundGrp/EndYearBalanceAmt")
        org["endowment_boy"] = _num(sd, "CYEndwmtFundGrp/BeginningYearBalanceAmt")
        for g in f.iter("Form990PartVIISectionAGrp"):
            n, ent = _name(g)
            officers.append({"name": n, "title": _txt(g, "TitleTxt"), "hours": _hours(g, "AverageHoursPerWeekRt"),
                             "compensation": _sum(_num(g, "ReportableCompFromOrgAmt"),
                                                  _num(g, "ReportableCompFromRltdOrgAmt"),
                                                  _num(g, "OtherCompensationAmt")),
                             "is_trustee": _flag(g, "IndividualTrusteeOrDirectorInd") or
                             _flag(g, "InstitutionalTrusteeInd"),
                             "is_officer": _flag(g, "OfficerInd"),
                             "is_key_employee": _flag(g, "KeyEmployeeInd") or _flag(g, "HighestCompensatedEmployeeInd"),
                             "is_former": _flag(g, "FormerOfcrDirectorTrusteeInd"), "is_entity": ent})
        for g in f.iter("ContractorCompensationGrp"):
            n, _ = _name(g)
            svc = _txt(g, "ServicesDesc")
            contractors.append({"name": n, "services": svc, "compensation": _num(g, "CompensationAmt"),
                                "city": _txt(g, "ContractorAddress/USAddress/CityNm").upper(),
                                "state": _txt(g, "ContractorAddress/USAddress/StateAbbreviationCd"),
                                "is_investment": "1" if is_investment_service(svc) else ""})
    return {"org": org, "officers": [o for o in officers if o["name"]],
            "contractors": [c for c in contractors if c["name"]]}


def kind(org, floor=FLOOR):
    assets = org.get("total_assets") or 0
    if org["return_type"] == "990PF":
        return "private_foundation" if assets >= floor else None
    if (org.get("endowment_eoy") or 0) > 0 and assets >= floor:
        return "endowment"
    if (org.get("investments_public") or 0) + (org.get("investments_other") or 0) >= floor:
        return "other"
    return None


# ---------- RIA matching (contractors) ----------

NAME_DROP = {"THE", "INC", "LLC", "LP", "LLP", "LTD", "CO", "CORP", "AND", "PC", "NA", "PLLC"}
NAME_ABBREV = {"MGMT": "MANAGEMENT", "MGT": "MANAGEMENT", "MANAGMENT": "MANAGEMENT", "ADVISERS": "ADVISORS",
               "ADVISER": "ADVISOR", "ADV": "ADVISORS", "COMPANY": "CO", "CORPORATION": "CORP", "INVT": "INVESTMENT",
               "INVESTMENTS": "INVESTMENT", "CAP": "CAPITAL", "ASSOC": "ASSOCIATES", "SVCS": "SERVICES",
               "GRP": "GROUP", "INTL": "INTERNATIONAL", "PTNRS": "PARTNERS"}


def name_key(name):
    s = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper().replace("&", " AND "))
    words = [NAME_ABBREV.get(w, w) for w in s.split()]
    return " ".join(w for w in words if w not in NAME_DROP)


def ria_index(firms):
    idx = collections.defaultdict(list)
    for crd, f in firms.items():
        k = name_key(f.get("name"))
        if k:
            idx[(k, (f.get("state") or "").upper())].append(crd)
            idx[(k, "*")].append(crd)
    return idx


def match_ria(idx, name, city, state):
    """Same name in the same state -> name_state; else the only RIA by that name nationwide -> name."""
    k = name_key(name)
    if not k:
        return "", ""
    hits = idx.get((k, (state or "").upper()), [])
    if len(hits) == 1:
        return hits[0], "name_state"
    if not hits:
        anywhere = idx.get((k, "*"), [])
        if len(anywhere) == 1:
            return anywhere[0], "name"
    return "", ""


# ---------- links to 13F filers and Form D ----------

def words_key(name):
    """name_key with its words sorted: 'KELLOGG W K FOUNDATION TRUST' == 'W K KELLOGG FOUNDATION TRUST'."""
    return " ".join(sorted(name_key(name).split()))


def link_13f(orgs, f13):
    """{ein: {cik_13f, f13_match, f13_period, f13_value_m}} for nonprofits that file 13F themselves.

    Precision over recall: the same name in the same state (name_state), the same words in another order in the
    same state (words_state), or the same name in another state when it is the only filer and the only nonprofit by
    that name and has 2+ words (name). Several filers -> the newest 13F period.
    """
    by_name, by_words = collections.defaultdict(list), collections.defaultdict(list)
    for cik, x in f13.items():
        by_name[name_key(x["name"])].append(cik)
        by_words[words_key(x["name"])].append(cik)
    org_names = collections.Counter(name_key(o["name"]) for o in orgs)
    out = {}
    for o in orgs:
        k, st = name_key(o["name"]), (o.get("state") or "").upper()
        if not k:
            continue
        ciks, how = [c for c in by_name.get(k, []) if f13[c]["state"].upper() == st], "name_state"
        if not ciks:
            ciks, how = [c for c in by_words.get(words_key(o["name"]), []) if f13[c]["state"].upper() == st], \
                "words_state"
        if not ciks and len(by_name.get(k, [])) == 1 and org_names[k] == 1 and len(k.split()) >= 2:
            ciks, how = by_name[k], "name"
        if ciks:
            cik = max(ciks, key=lambda c: f13[c]["period"])
            x = f13[cik]
            out[o["ein"]] = {"cik_13f": cik, "f13_match": how, "f13_period": x["period"], "f13_value_m": x["value_m"]}
    return out


FORMD_COLS = ["ein", "cik", "issuer", "link", "roles", "offerings", "first_filed", "last_filed", "is_fund",
              "fund_type", "amount_sold_m"]


def link_formd(orgs, offerings, people):
    """Form D issuers tied to a nonprofit by name: the nonprofit is the issuer (link=issuer) or is named as a
    related company on the filing (link=related_entity, roles = its roles). Same name and same state; an issuer
    name needs 2+ words.
    Address matches are not used: foundations share addresses with law firms, banks and their founders' firms."""
    by_key = collections.defaultdict(list)
    for o in orgs:
        if k := name_key(o["name"]):
            by_key[(k, (o.get("state") or "").upper())].append(o["ein"])
    by_cik = collections.defaultdict(list)
    for r in offerings:
        by_cik[r["cik"]].append(r)
    links = {}
    for cik, rows in by_cik.items():
        k = name_key(rows[0]["issuer"])
        if len(k.split()) >= 2:  # one-word issuers ('PATH', 'UCAN') are mostly namesakes
            for ein in by_key.get((k, (rows[0].get("state") or "").upper()), []):
                links[(ein, cik)] = ("issuer", "")
    for p in people:
        if p.get("is_entity") != "1" or p["cik"] not in by_cik:
            continue
        for ein in by_key.get((name_key(p["name"]), (p.get("state") or "").upper()), []):
            links.setdefault((ein, p["cik"]), ("related_entity", p.get("roles", "")))
    out = []
    for (ein, cik), (link, roles) in links.items():
        rows = sorted(by_cik[cik], key=lambda r: r["last_filed"])
        sold = [float(r["amount_sold"]) for r in rows if r.get("amount_sold")]
        out.append({"ein": ein, "cik": cik, "issuer": rows[-1]["issuer"], "link": link, "roles": roles,
                    "offerings": len(rows), "first_filed": min(r["first_filed"] for r in rows),
                    "last_filed": rows[-1]["last_filed"], "is_fund": rows[-1].get("is_fund", ""),
                    "fund_type": rows[-1].get("fund_type", ""),
                    "amount_sold_m": round(sum(sold) / 1e6, 2) if sold else ""})
    return sorted(out, key=lambda r: (r["ein"], r["cik"]))


def load_13f(data):
    """{cik: {name, state, period, value_m}} from the newest 13F-HR of every filer; {} without 13F data."""
    raw = Path(data) / "raw" / "13f"
    if not any(raw.glob("*form13f.zip")):
        return {}
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import family_offices
    return family_offices.latest_13f(raw)


def load_formd(data):
    """(offerings, people) from the newest data/formd/<date>/; empty without Form D data."""
    dirs = sorted((Path(data) / "formd").glob("20*/offerings.csv.gz"))
    if not dirs:
        return [], []
    d = dirs[-1].parent
    rows = []
    for name in ("offerings.csv.gz", "people.csv.gz"):
        path = d / name
        if not path.exists():
            rows.append([])
            continue
        with gzip.open(path, "rt", newline="", encoding="utf-8", errors="replace") as fh:
            rows.append(list(csv.DictReader(fh)))
    return rows[0], rows[1]


# ---------- selection ----------

def candidates(bmf_rows, prefilter=PREFILTER):
    out = set()
    for r in bmf_rows:
        try:
            amt = int(r.get("ASSET_AMT") or 0)
        except ValueError:
            amt = 0
        if r.get("SUBSECTION") in SUBSECTIONS and amt >= prefilter:
            out.add(r["EIN"])
    return out


def latest_filings(index_rows, eins):
    best = {}
    for r in index_rows:
        if r["RETURN_TYPE"] not in FORMS or r["EIN"] not in eins:
            continue
        key = (r["TAX_PERIOD"], r["OBJECT_ID"])
        if r["EIN"] not in best or key > best[r["EIN"]]:
            best[r["EIN"]] = key
    return {e: k[1] for e, k in best.items()}


def bmf_complete(text):
    lines = text.splitlines()
    if not text.endswith("\n") or not lines or lines[0].split(",") != BMF_COLS:
        return False
    return all(len(row) == len(BMF_COLS) for row in csv.reader(io.StringIO("\n".join(lines[1:]))))


def all_batches(seen, exists):
    """Index batch names plus the extra letters after each (05A -> 05B, 05C ... until one is missing)."""
    out = set(seen)
    for b in seen:
        prefix, letter = b[:-1], b[-1]
        for nxt in string.ascii_uppercase[string.ascii_uppercase.index(letter) + 1:]:
            cand = prefix + nxt
            if cand in out:
                continue
            if not exists(cand):
                break
            out.add(cand)
    return sorted(out)


# ---------- remote zip ----------

class RemoteZip:
    """A zip read through range requests: fetch(start, end_inclusive) -> bytes."""

    def __init__(self, fetch, size):
        self.fetch, self.size = fetch, size

    def members(self):
        """{object_id: (header_offset, compress_size, method, name_len)} from the central directory."""
        tail = self.fetch(max(0, self.size - 65_558), self.size - 1)
        i = tail.rfind(b"PK\x05\x06")
        if i < 0:
            raise ValueError("no end of central directory")
        n_entries, cd_size, cd_off = struct.unpack("<HII", tail[i + 10:i + 20])
        if cd_off == 0xFFFFFFFF or n_entries == 0xFFFF:  # zip64
            j = tail.rfind(b"PK\x06\x07")
            (z64_off,) = struct.unpack("<Q", tail[j + 8:j + 16])
            rec = self.fetch(z64_off, z64_off + 55)
            n_entries, cd_size, cd_off = struct.unpack("<QQQ", rec[32:56])
        cd = self.fetch(cd_off, cd_off + cd_size - 1)
        out, p = {}, 0
        while p + 46 <= len(cd) and cd[p:p + 4] == b"PK\x01\x02":
            method = struct.unpack("<H", cd[p + 10:p + 12])[0]
            csize, _usize, nlen, elen, clen = struct.unpack("<IIHHH", cd[p + 20:p + 34])
            (off,) = struct.unpack("<I", cd[p + 42:p + 46])
            name = cd[p + 46:p + 46 + nlen].decode("utf-8", "replace")
            extra = cd[p + 46 + nlen:p + 46 + nlen + elen]
            if 0xFFFFFFFF in (csize, off):
                vals, q = [], 0
                while q + 4 <= len(extra):
                    hid, hlen = struct.unpack("<HH", extra[q:q + 4])
                    if hid == 1:
                        vals = list(struct.unpack(f"<{hlen // 8}Q", extra[q + 4:q + 4 + hlen - hlen % 8]))
                    q += 4 + hlen
                if _usize == 0xFFFFFFFF and vals:
                    vals.pop(0)
                if csize == 0xFFFFFFFF and vals:
                    csize = vals.pop(0)
                if off == 0xFFFFFFFF and vals:
                    off = vals.pop(0)
            oid = name.rsplit("/", 1)[-1].split("_", 1)[0]
            out[oid] = (off, csize, method, nlen)
            p += 46 + nlen + elen + clen
        return out

    def read(self, member):
        off, csize, method, nlen = member
        b = self.fetch(off, off + 30 + nlen + 512 + csize)
        if b[:4] != b"PK\x03\x04":
            raise ValueError("bad local header")
        n, e = struct.unpack("<HH", b[26:30])
        raw = b[30 + n + e:30 + n + e + csize]
        if len(raw) < csize:  # local extra field longer than guessed
            raw = self.fetch(off + 30 + n + e, off + 30 + n + e + csize - 1)
        if method == 8:
            return zlib.decompress(raw, -15)
        if method == 9:
            import inflate64
            return inflate64.Inflater().inflate(raw)
        if method == 0:
            return raw
        raise ValueError(f"compression method {method}")


def _req(url, headers=None, method="GET", tries=6):
    for i in range(tries):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, method=method,
                                                              headers={"User-Agent": UA, **(headers or {})}),
                                       timeout=120)
            return r, r.read() if method == "GET" else b""
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                raise
            err = e
        except Exception as e:  # noqa: BLE001  (network hiccups: retry)
            err = e
        time.sleep(2 * (i + 1))
    raise err


def _exists(url):
    try:
        r, _ = _req(url, method="HEAD", tries=3)
        return r.status == 200 and int(r.headers.get("Content-Length") or 0) > 0 and r.url.endswith(".zip")
    except urllib.error.HTTPError:
        return False


def _ranged(url):
    def fetch(start, end):
        r, body = _req(url, {"Range": f"bytes={start}-{end}"})
        if r.status != 206:
            raise ValueError(f"{url}: no range support")
        return body
    return fetch


def _full(url, check=None, tries=8):
    """A whole file; irs.gov cuts streams short, so retry until it's complete."""
    for _ in range(tries):
        try:
            r, body = _req(url, {"Accept-Encoding": "gzip"})
        except urllib.error.HTTPError:
            raise
        if r.headers.get("Content-Encoding") == "gzip":
            try:
                body = gzip.decompress(body)
            except (EOFError, OSError):
                continue
        want = r.headers.get("Content-Length")
        if want and r.headers.get("Content-Encoding") != "gzip" and len(body) != int(want):
            continue
        if check is None or check(body):
            return body
    raise SystemExit(f"could not download {url} completely")


# ---------- fetch ----------

def _index_years(today):
    found = []
    for y in (today.year, today.year - 1, today.year - 2):
        r = None
        try:
            r, _ = _req(f"{TEOS}/{y}/index_{y}.csv", method="HEAD", tries=3)
        except urllib.error.HTTPError:
            pass
        if r is not None and r.status == 200 and r.url.endswith(".csv"):
            found.append(y)
        if len(found) == 2:
            break
    return sorted(found)


def fetch(data, prefilter=PREFILTER, workers=6, today=None):
    today = today or date.today()
    raw = Path(data) / "raw" / "nonprofits"
    (raw / "index").mkdir(parents=True, exist_ok=True)
    (raw / "xml").mkdir(parents=True, exist_ok=True)

    bmf_dir = raw / "bmf" / today.isoformat()
    bmf_path = bmf_dir / "bmf.csv.gz"
    if not bmf_path.exists():
        bmf_dir.mkdir(parents=True, exist_ok=True)
        parts = []
        for i in (1, 2, 3, 4):
            text = _full(BMF_URL.format(i), check=lambda b: bmf_complete(b.decode("latin-1"))).decode("latin-1")
            parts.append(text if i == 1 else text.split("\n", 1)[1])
            print(f"bmf eo{i}: {text.count(chr(10)) - 1} rows", flush=True)
        bmf_path.write_bytes(gzip.compress("".join(parts).encode("utf-8")))
    with gzip.open(bmf_path, "rt", newline="") as fh:
        eins = candidates(csv.DictReader(fh), prefilter)
    print(f"candidates (501(c)(3)/4947 with BMF assets >= ${prefilter:,}): {len(eins)}", flush=True)

    years = _index_years(today)
    index_rows, seen = [], set()
    for y in years:
        path = raw / "index" / f"index_{y}.csv.gz"
        url = f"{TEOS}/{y}/index_{y}.csv"
        r, _ = _req(url, method="HEAD")
        size = int(r.headers.get("Content-Length") or 0)
        meta = path.with_suffix(".size")
        if not path.exists() or not meta.exists() or meta.read_text() != str(size):
            body = _full(url, check=lambda b, size=size: not size or len(b) == size)
            path.write_bytes(gzip.compress(body))
            meta.write_text(str(size))
        with gzip.open(path, "rt", encoding="latin-1", newline="") as fh:
            for row in csv.DictReader(fh):
                if row["RETURN_TYPE"] in FORMS:
                    index_rows.append(row)
                    seen.add(row["XML_BATCH_ID"])
    selected = latest_filings(index_rows, eins)
    print(f"index years {years}: {len(index_rows)} 990/990-PF filings; latest for {len(selected)} candidates",
          flush=True)

    def zurl(b):
        return f"{TEOS}/{b[:4]}/{b}.zip"

    batches = all_batches(seen, lambda b: _exists(zurl(b)))
    need = {oid for oid in selected.values() if not (raw / "xml" / f"{oid}.xml.gz").exists()}
    print(f"{len(batches)} zips; {len(need)} filings to download", flush=True)
    done = failed = 0
    for b in batches:
        if not need:
            break
        url = zurl(b)
        r, _ = _req(url, method="HEAD")
        rz = RemoteZip(_ranged(url), int(r.headers["Content-Length"]))
        members = rz.members()
        todo = [oid for oid in need if oid in members]

        def get(oid, rz=rz, members=members):
            try:
                xml = rz.read(members[oid])
                (raw / "xml" / f"{oid}.xml.gz").write_bytes(gzip.compress(xml))
                return oid, True
            except Exception as e:  # noqa: BLE001
                print(f"  {oid}: {type(e).__name__}: {e}", file=sys.stderr)
                return oid, False

        with concurrent.futures.ThreadPoolExecutor(workers) as ex:
            for oid, ok in ex.map(get, todo):
                if ok:
                    need.discard(oid)
                    done += 1
                else:
                    failed += 1
        print(f"  {b}: {len(members)} filings, {len(todo)} wanted; {done} downloaded so far", flush=True)
    (raw / "selected.json").write_text(json.dumps(selected))
    summary = {"candidates": len(eins), "selected": len(selected), "downloaded": done, "failed": failed,
               "missing": len(need), "years": years, "zips": len(batches)}
    print(json.dumps(summary), flush=True)
    return summary


# ---------- build ----------

def _m(v):
    return "" if v is None else round(v / 1e6, 2)


def _newest_dir(base):
    dirs = sorted(p for p in base.iterdir() if p.is_dir()) if base.exists() else []
    if not dirs:
        raise SystemExit(f"nothing under {base}; run the fetch first")
    return dirs[-1]


ORG_COLS = ["ein", "name", "kind", "ntee", "foundation_code", "city", "state", "phone", "website",
            "principal_officer", "return_type", "tax_period", "total_assets_m", "book_assets_m",
            "investments_public_m", "investments_other_m", "endowment_eoy_m", "endowment_boy_m", "grants_paid_m",
            "officers", "investment_managers", "investment_fees_m", "cik_13f", "f13_match", "f13_period",
            "f13_value_m", "formd_vehicles", "object_id"]
OFFICER_COLS = ["ein", "name", "title", "hours", "compensation", "is_trustee", "is_officer", "is_key_employee",
                "is_former", "is_entity", "tax_period"]
CONTRACTOR_COLS = ["ein", "name", "services", "compensation", "city", "state", "is_investment", "crd", "crd_match",
                   "tax_period"]


def build(data, out, floor=FLOOR):
    data, out = Path(data), Path(out)
    raw = data / "raw" / "nonprofits"
    selected = json.loads((raw / "selected.json").read_text())
    with gzip.open(_newest_dir(raw / "bmf") / "bmf.csv.gz", "rt", newline="") as fh:
        bmf = {r["EIN"]: r for r in csv.DictReader(fh) if r["EIN"] in selected}
    with gzip.open(data / "events" / "snapshot" / "firms.json.gz", "rt") as fh:
        idx = ria_index(json.load(fh))

    orgs, officers, contractors = [], [], []
    bad = missing = 0
    for ein, oid in sorted(selected.items()):
        path = raw / "xml" / f"{oid}.xml.gz"
        if not path.exists():
            missing += 1
            continue
        try:
            p = parse(gzip.decompress(path.read_bytes()))
        except (ET.ParseError, AttributeError, OSError) as e:
            print(f"{oid}: {type(e).__name__}: {e}", file=sys.stderr)
            bad += 1
            continue
        o = p["org"]
        k = kind(o, floor)
        if not k:
            continue
        b = bmf.get(ein, {})
        inv = [c for c in p["contractors"] if c["is_investment"]]
        orgs.append({"ein": ein, "name": o["name"], "kind": k, "ntee": b.get("NTEE_CD", ""),
                     "foundation_code": b.get("FOUNDATION", ""), "city": o["city"], "state": o["state"],
                     "phone": o["phone"], "website": o["website"], "principal_officer": o["principal_officer"],
                     "return_type": o["return_type"], "tax_period": o["tax_period"],
                     "total_assets_m": _m(o["total_assets"]), "book_assets_m": _m(o["book_assets"]),
                     "investments_public_m": _m(o["investments_public"]),
                     "investments_other_m": _m(o["investments_other"]), "endowment_eoy_m": _m(o["endowment_eoy"]),
                     "endowment_boy_m": _m(o["endowment_boy"]), "grants_paid_m": _m(o["grants_paid"]),
                     "officers": len(p["officers"]), "investment_managers": "; ".join(c["name"] for c in inv),
                     "investment_fees_m": _m(_sum(*(c["compensation"] for c in inv))), "object_id": oid})
        for x in p["officers"]:
            officers.append({"ein": ein, **{c: x[c] for c in OFFICER_COLS[1:-1]}, "tax_period": o["tax_period"]})
        for c in p["contractors"]:
            crd, how = match_ria(idx, c["name"], c["city"], c["state"]) if c["is_investment"] else ("", "")
            contractors.append({"ein": ein, **{k2: c[k2] for k2 in CONTRACTOR_COLS[1:7]}, "crd": crd,
                                "crd_match": how, "tax_period": o["tax_period"]})

    f13 = link_13f(orgs, load_13f(data))
    formd = link_formd(orgs, *load_formd(data))
    vehicles = collections.Counter(r["ein"] for r in formd)
    for r in orgs:
        r.update(f13.get(r["ein"], {}))
        r["formd_vehicles"] = vehicles.get(r["ein"], 0)

    out.mkdir(parents=True, exist_ok=True)
    for name, cols, rows in (("nonprofits.csv", ORG_COLS, orgs), ("nonprofit_officers.csv", OFFICER_COLS, officers),
                             ("nonprofit_contractors.csv", CONTRACTOR_COLS, contractors),
                             ("nonprofit_formd.csv", FORMD_COLS, formd)):
        with open(out / name, "w", newline="") as fh:
            w = csv.DictWriter(fh, cols, restval="")
            w.writeheader()
            w.writerows({k: ("" if v is None else v) for k, v in r.items()} for r in rows)
    inv = [c for c in contractors if c["is_investment"]]
    summary = {"nonprofits": len(orgs), "by_kind": dict(collections.Counter(r["kind"] for r in orgs)),
               "officers": len(officers), "contractors": len(contractors), "investment_contractors": len(inv),
               "matched_ria": sum(1 for c in inv if c["crd"]),
               "with_investment_manager": sum(1 for r in orgs if r["investment_managers"]),
               "total_assets_b": round(sum(float(r["total_assets_m"] or 0) for r in orgs) / 1000, 1),
               "with_13f": len(f13), "f13_by_match": dict(collections.Counter(v["f13_match"] for v in f13.values())),
               "with_formd": len(vehicles), "formd_links": len(formd),
               "formd_by_link": dict(collections.Counter(r["link"] for r in formd)),
               "floor": floor, "selected": len(selected), "missing_xml": missing, "unparsed": bad}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--data", type=Path, default=ROOT / "data")
    f.add_argument("--prefilter", type=int, default=PREFILTER)
    f.add_argument("--workers", type=int, default=6)
    b = sub.add_parser("build")
    b.add_argument("--data", type=Path, default=ROOT / "data")
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--floor", type=int, default=FLOOR)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        fetch(a.data, a.prefilter, a.workers)
    else:
        print(json.dumps(build(a.data, a.out, a.floor), indent=2))


if __name__ == "__main__":
    main()
