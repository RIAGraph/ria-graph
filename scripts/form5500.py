"""DOL Form 5500: who advises each large retirement plan (matched to an RIA CRD), who keeps its records, and when
either changes.

Source: the free EFAST2 bulk files at askebsa.dol.gov (one folder per filing year). Schedule C, the service provider
list, is only filed by large plans (100+ participants) and only lists providers paid $5,000 or more, so small plans
(Form 5500-SF) never show an advisor.

  .venv/bin/python scripts/form5500.py fetch --years 2016-2025
  .venv/bin/python scripts/form5500.py build [--out data/form5500/<date>]

Form 5500-SF (small plans) adds plan rows with form = 5500-SF: assets, broker fees (line 10e) and admin fees, but no
Schedule C, so no advisor or recordkeeper. Welfare-only SF filings are skipped. Fees over $100M are typos: blanked.

  Both commands take --data <folder> (default: this repo's data/), e.g. build --data ../fin-leads/data

build writes:
  ins_brokers.csv.gz  Schedule A insurance brokers per plan year and contract: carrier, broker, commissions, fees
                      (broker crd only for agent/broker and investment adviser codes)
  providers.csv.gz  one row per plan year and service provider: role, codes, compensation, matched RIA CRD
  plans.csv.gz      one row per plan year: sponsor, participants, assets, 401(k) flag, advisors, recordkeepers
  switches.csv      advisor added / dropped / replaced and recordkeeper replaced between consecutive plan years;
                    mass moves (acquisitions, rebrands) are tagged advisor_migrated / recordkeeper_migrated
  ria_plans.csv     per RIA CRD and plan year: plans, participants, plan assets, plans won, plans lost
  summary.json      counts and match rates
"""
import argparse
import collections
import csv
import datetime as dt
import gzip
import io
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "form5500"
OUT_ROOT = ROOT / "data" / "form5500"
SEC_DIR = ROOT / "data" / "raw" / "sec_ria_history"
NAMES_CACHE = SEC_DIR / "firm_names_all.json.gz"
BASE_URL = "https://askebsa.dol.gov/FOIA%20Files/{year}/Latest/{name}_{year}_Latest.zip"
FILES = ("F_5500", "F_SCH_C_PART1_ITEM2", "F_SCH_C_PART1_ITEM2_CODES", "F_SCH_C_PART1_ITEM1", "F_SCH_H", "F_5500_SF",
         "F_SCH_A", "F_SCH_A_PART1")

# Schedule C element (b) service codes, 2023 instructions.
ADVISOR_CODES = {"26", "27"}  # investment advisory (participants), (plan)
CONSULTANT_CODES = {"17", "70"}  # consulting (pension), consulting fees
RECORDKEEPER_CODES = {"15", "64"}  # recordkeeping and information management, recordkeeping fees

# Providers coded as advisors that sell recordkeeper-run managed accounts or advice engines, not plan advice.
MANAGED_ACCOUNT = re.compile(
    r"^(?:STRATEGIC ADVISERS|STRATEGIC ADVISORS|MORNINGSTAR|WILSHIRE|EMPOWER|VOYA|ADP|PAYCHEX|TIAA|VANGUARD|"
    r"SCHWAB RETIREMENT|FIDELITY|PRINCIPAL|TRANSAMERICA|JOHN HANCOCK|NATIONWIDE|FINANCIAL ENGINES|"
    r"EDELMAN FINANCIAL ENGINES|GUIDEDCHOICE|ALIGHT|ASCENSUS|PRUDENTIAL|MASSMUTUAL|LINCOLN NATIONAL|"
    r"LINCOLN FINANCIAL|LINCOLN LIFE|AMERICAN UNITED|"
    r"ONEAMERICA|NEWPORT GROUP|NEWPORT TRUST|T ROWE PRICE|MUTUAL OF AMERICA|SECURIAN|STANDARD INSURANCE|STANCORP|"
    r"CAPITAL BANK AND TRUST|AMERICAN FUNDS|AMERICAN CENTURY|BLACKROCK)\b")

SUFFIXES = {"LLC", "L L C", "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LP", "LLP", "LTD",
            "PLLC", "PC", "NA", "N A", "THE", "LIMITED"}
GENERIC_FIRST = {"AMERICAN", "NATIONAL", "FIRST", "UNITED", "NORTHERN", "GREAT", "NEW", "CAPITAL", "FINANCIAL",
                 "SECURITY", "STATE", "MUTUAL", "INVESTMENT", "RETIREMENT"}


def norm_name(s):
    s = (s or "").upper().replace("&", " AND ")
    s = re.sub(r"[^A-Z0-9 ]+", " ", s.replace(".", ""))
    toks = s.split()
    toks = ["ADVISORS" if t == "ADVISERS" else "ADVISOR" if t == "ADVISER" else t for t in toks]
    # Drop entity words anywhere at the ends (and a leading THE).
    while toks and toks[0] == "THE":
        toks = toks[1:]
    while toks and (toks[-1] in SUFFIXES or (len(toks) >= 2 and " ".join(toks[-2:]) in SUFFIXES)):
        toks = toks[:-2] if len(toks) >= 2 and " ".join(toks[-2:]) in SUFFIXES else toks[:-1]
    return " ".join(toks)


def pension_codes(s):
    s = (s or "").strip()
    return [s[i:i + 2] for i in range(0, len(s) - 1, 2)]


def is_401k(s):
    return "2J" in pension_codes(s)


def role(codes):
    codes = set(codes)
    if codes & RECORDKEEPER_CODES:
        return "recordkeeper"
    if codes & ADVISOR_CODES:
        return "advisor"
    if codes & CONSULTANT_CODES:
        return "consultant"
    return ""


def is_managed_account(name):
    return bool(MANAGED_ACCOUNT.match(norm_name(name)))


def rk_family(name):
    toks = norm_name(name).split()
    if not toks:
        return ""
    return " ".join(toks[:2]) if toks[0] in GENERIC_FIRST and len(toks) > 1 else toks[0]


def adv_family(name):
    """First two words of the normalized name: groups entity variants of one firm (MORGAN STANLEY [SMITH BARNEY])."""
    return " ".join(norm_name(name).split()[:2])


DBA = re.compile(r"\s+(?:D\s?/?B\s?/?A\b|-\s).*$", re.I)


class FirmIndex:
    """Normalized firm name -> {crd: states}, keyed three ways: full name, the first 35 raw characters (Schedule C
    cuts names there), and every leading run of 2+ words (for short names like "MERRILL LYNCH").

    aum: optional {crd: largest AUM seen}; when several firms share a name, one with 5x the AUM of the next wins.
    """

    AUM_LEAD = 5.0

    def __init__(self, firms, aum=None):
        self.aum = aum or {}
        tree = lambda: collections.defaultdict(lambda: collections.defaultdict(set))  # noqa: E731
        self.full, self.cut, self.prefix = tree(), tree(), tree()
        for crd, name, state in firms:
            key = norm_name(name)
            if not key or not crd:
                continue
            self.full[key][crd].add(state or "")
            if len(name.strip()) > 35:
                self.cut[norm_name(name.strip()[:35])][crd].add(state or "")
            toks = key.split()
            for i in range(2, len(toks)):
                self.prefix[" ".join(toks[:i])][crd].add(state or "")

    def _leader(self, crds):
        ranked = sorted(crds, key=lambda c: -self.aum.get(c, 0.0))
        top = self.aum.get(ranked[0], 0.0)
        nxt = self.aum.get(ranked[1], 0.0) if len(ranked) > 1 else 0.0
        return ranked[0] if top > 0 and top >= self.AUM_LEAD * nxt else None

    def _pick(self, cands, state, how):
        if len(cands) == 1:
            return next(iter(cands)), how
        hits = [crd for crd, states in cands.items() if state and state in states]
        if len(hits) == 1:
            return hits[0], how + "+state" if how == "name" else how
        lead = self._leader(hits or list(cands))
        if lead:
            return lead, how + "+aum" if how == "name" else how
        return None, "ambiguous"

    def match(self, name, state):
        key = norm_name(name)
        if not key:
            return None, ""
        if key in self.full:
            return self._pick(self.full[key], state, "name")
        if len(name.strip()) >= 34 and key in self.cut:
            return self._pick(self.cut[key], state, "truncated")
        short = DBA.sub("", name.strip())
        if short != name.strip() and norm_name(short):
            crd, _ = self.match(short, state)
            if crd:
                return crd, "dba"
        if len(key.split()) >= 2 and key in self.prefix:
            crd, _ = self._pick(self.prefix[key], state, "prefix")
            if crd:
                return crd, "prefix"
        return None, ""


def propagate_by_ein(rows):
    """Give unmatched rows the CRD that every matched row with the same EIN agrees on."""
    by_ein = collections.defaultdict(set)
    for r in rows:
        if r.get("ein") and r.get("crd"):
            by_ein[r["ein"]].add(r["crd"])
    for r in rows:
        if r.get("ein") and not r.get("crd") and len(by_ein.get(r["ein"], ())) == 1:
            r["crd"], r["match"] = next(iter(by_ein[r["ein"]])), "ein"


def plan_key(r):
    return r["SPONS_DFE_EIN"], r["SPONS_DFE_PN"], (r["FORM_PLAN_YEAR_BEGIN_DATE"] or "")[:4]


def dedupe_filings(rows):
    best = {}
    for r in rows:
        k = plan_key(r)
        cur = best.get(k)
        if cur is None or (r["DATE_RECEIVED"], r["ACK_ID"]) > (cur["DATE_RECEIVED"], cur["ACK_ID"]):
            best[k] = r
    return list(best.values())


def find_switches(plans, family=None):
    """plans: {plan_key: {year: {"advisors": set, "recordkeepers": set}}} -> switch rows between consecutive years.

    Only years where both filings list providers are compared, so a missing Schedule C is never read as a drop.
    family: optional {advisor id: family key}; ids of one family (entity variants of one firm) count as the same.
    """
    family = family or {}

    def fams(ids):
        return {family.get(i, i) for i in ids}
    out = []
    for key, years in plans.items():
        for y in sorted(years):
            prev, cur = years.get(y - 1), years[y]
            if prev is None or not (prev["advisors"] or prev["recordkeepers"]) or not (cur["advisors"]
                                                                                        or cur["recordkeepers"]):
                continue
            a0, a1 = prev["advisors"], cur["advisors"]
            f0, f1 = fams(a0), fams(a1)
            base = {"plan": key, "year": y}
            if a0 and a1 and not (f0 & f1):
                out.append({**base, "kind": "advisor_replaced", "from": ";".join(sorted(a0)), "to": ";".join(sorted(a1))})
            else:
                new = {i for i in a1 if family.get(i, i) not in f0}
                gone = {i for i in a0 if family.get(i, i) not in f1}
                if new:
                    out.append({**base, "kind": "advisor_added", "from": ";".join(sorted(a0)),
                                "to": ";".join(sorted(new))})
                if gone:
                    out.append({**base, "kind": "advisor_dropped", "from": ";".join(sorted(gone)),
                                "to": ";".join(sorted(a1))})
            r0, r1 = prev["recordkeepers"], cur["recordkeepers"]
            if r0 and r1 and not (r0 & r1):
                out.append({**base, "kind": "recordkeeper_replaced", "from": ";".join(sorted(r0)),
                            "to": ";".join(sorted(r1))})
    return out


def provider_plan_counts(plans):
    """{(role, year, provider id): plans} from the per-plan sets that find_switches reads."""
    out = collections.Counter()
    for years in plans.values():
        for y, sets in years.items():
            for i in sets["advisors"]:
                out[("advisor", y, i)] += 1
            for i in sets["recordkeepers"]:
                out[("recordkeeper", y, i)] += 1
    return out


MIGRATION_SHARE, MIGRATION_MIN = 0.3, 10


def flag_migrations(switches, base):
    """Retag replacements that are really acquisitions or rebrands: at least 30% (and 10) of one provider's plans
    moving to the same new provider in one year (Great-West -> Empower, an RIA bought by another)."""
    pairs = collections.Counter((s["year"], s["kind"], s["from"], s["to"]) for s in switches
                                if s["kind"] in ("advisor_replaced", "recordkeeper_replaced") and ";" not in s["from"])
    migrated = set()
    for (y, kind, frm, to), n in pairs.items():
        prior = base.get((kind.split("_")[0], y - 1, frm), 0)
        if n >= MIGRATION_MIN and prior and n / prior >= MIGRATION_SHARE:
            migrated.add((kind, frm, to))
    for s in switches:  # once a pair is a migration in one year, it is one in every year
        if (s["kind"], s["from"], s["to"]) in migrated:
            s["kind"] = s["kind"].split("_")[0] + "_migrated"


def ria_book(plan_rows, switches):
    """Per RIA CRD and plan year: plans advised, participants, plan assets, plans won and lost."""
    book = collections.defaultdict(lambda: {"plans": 0, "participants": 0, "plan_assets": 0.0, "plans_won": 0,
                                            "plans_lost": 0})
    for r in plan_rows:
        for crd in filter(None, (r.get("advisor_crds") or "").split(";")):
            b = book[(crd, r["year"])]
            b["plans"] += 1
            b["participants"] += int(r.get("participants") or 0)
            b["plan_assets"] += float(r.get("assets") or 0)
    for s in switches:
        if not s["kind"].startswith("advisor"):
            continue
        won = s["to"] if s["kind"] in ("advisor_replaced", "advisor_added") else ""
        lost = s["from"] if s["kind"] in ("advisor_replaced", "advisor_dropped") else ""
        for ident in filter(None, won.split(";")):
            if ident.startswith("crd:"):
                book[(ident[4:], s["year"])]["plans_won"] += 1
        for ident in filter(None, lost.split(";")):
            if ident.startswith("crd:"):
                book[(ident[4:], s["year"])]["plans_lost"] += 1
    return [{"crd": crd, "year": y, **v} for (crd, y), v in sorted(book.items())]


# --- I/O ------------------------------------------------------------------------------

def fetch(years):
    for y in years:
        (RAW / str(y)).mkdir(parents=True, exist_ok=True)
        for name in FILES:
            dest = RAW / str(y) / f"{name}_{y}_Latest.zip"
            if dest.exists() and dest.stat().st_size:
                continue
            part = dest.with_suffix(".zip.part")
            url = BASE_URL.format(year=y, name=name)
            r = subprocess.run(["curl", "-sfL", "--retry", "3", "-A", "Mozilla/5.0", "-o", str(part), url])
            if r.returncode == 0:
                part.rename(dest)
                print(f"fetched {dest.name}")
            else:
                print(f"FAILED {url}")


def zip_rows(path):
    zf = zipfile.ZipFile(path)
    name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
    yield from csv.DictReader(io.TextIOWrapper(zf.open(name), encoding="latin-1", newline=""))


def year_files(name):
    return sorted(RAW.glob(f"*/{name}_[0-9][0-9][0-9][0-9]_Latest.zip"))


def sec_firm_names():
    """(crd, name, state) for every primary and legal name in the SEC quarterly files and the IAPD firm feeds."""
    if NAMES_CACHE.exists():
        with gzip.open(NAMES_CACHE, "rt") as fh:
            return [tuple(x) for x in json.load(fh)]
    import iapd as lm
    seen = set()
    for p in sorted(SEC_DIR.iterdir()):
        if p.suffix not in (".zip", ".xlsx") or not lm.sec_ria_file_month(p.name):
            continue
        try:
            rows = lm.firm_file_rows(p)
        except Exception as e:  # one unreadable quarter shouldn't stop the build
            print(f"names: skipped {p.name}: {e!r}")
            continue
        cols = rows.fieldnames or []

        def col(prefix, cols=cols):
            return next((c for c in cols if c.strip().startswith(prefix)), None)
        crd_c, st_c = col("Organization CRD"), col("Main Office State")
        name_cs = [c for c in (col("Primary Business Name"), col("Legal Name")) if c]
        if not crd_c:
            continue
        for r in rows:
            crd = (r.get(crd_c) or "").strip()
            for c in name_cs:
                nm = (r.get(c) or "").strip()
                if crd and nm:
                    seen.add((crd, nm, (r.get(st_c) or "").strip() if st_c else ""))
    for p in sorted(ROOT.glob("data/raw/*/iapd_firms_*.xml.gz")):
        with gzip.open(p, "rb") as fh:
            for _, el in ET.iterparse(fh):
                if el.tag != "Firm":
                    continue
                info, addr = el.find("Info"), el.find("MainAddr")
                st = (addr.get("State") if addr is not None else "") or ""
                for nm in (info.get("BusNm"), info.get("LegalNm")):
                    if nm:
                        seen.add((info.get("FirmCrdNb"), nm.strip(), st))
                el.clear()
    out = sorted(seen)
    with gzip.open(NAMES_CACHE, "wt") as fh:
        json.dump(out, fh)
    return out


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


def write_csv(path, rows, cols):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


FILING_COLS = ("ACK_ID", "FORM_PLAN_YEAR_BEGIN_DATE", "DATE_RECEIVED", "SPONS_DFE_EIN", "SPONS_DFE_PN", "PLAN_NAME",
               "SPONSOR_DFE_NAME", "SPONS_DFE_MAIL_US_CITY", "SPONS_DFE_MAIL_US_STATE", "SPONS_DFE_MAIL_US_ZIP",
               "SPONS_DFE_PHONE_NUM", "BUSINESS_CODE", "TOT_PARTCP_BOY_CNT", "TYPE_PENSION_BNFT_CODE",
               "SCH_C_ATTACHED_IND")
SF_COLS = {"ACK_ID": "ACK_ID", "FORM_PLAN_YEAR_BEGIN_DATE": "SF_PLAN_YEAR_BEGIN_DATE", "DATE_RECEIVED": "DATE_RECEIVED",
           "SPONS_DFE_EIN": "SF_SPONS_EIN", "SPONS_DFE_PN": "SF_PLAN_NUM", "PLAN_NAME": "SF_PLAN_NAME",
           "SPONSOR_DFE_NAME": "SF_SPONSOR_NAME", "SPONS_DFE_MAIL_US_CITY": "SF_SPONS_US_CITY",
           "SPONS_DFE_MAIL_US_STATE": "SF_SPONS_US_STATE", "SPONS_DFE_MAIL_US_ZIP": "SF_SPONS_US_ZIP",
           "SPONS_DFE_PHONE_NUM": "SF_SPONS_PHONE_NUM", "BUSINESS_CODE": "SF_BUSINESS_CODE",
           "TOT_PARTCP_BOY_CNT": "SF_TOT_PARTCP_BOY_CNT", "TYPE_PENSION_BNFT_CODE": "SF_TYPE_PENSION_BNFT_CODE",
           "NET_ASSETS_EOY_AMT": "SF_NET_ASSETS_EOY_AMT", "BROKER_FEES_PAID_AMT": "SF_BROKER_FEES_PAID_AMT",
           "ADMIN_FEES_AMT": "SF_ADMIN_SRVC_PROVIDERS_AMT"}
# The bulk files leave preparer, trustee and custodian names blank (DOL redacts them), so they aren't read.
FEE_CAP = 100_000_000  # one broker's or one small plan's fees above $100M are typos ($563 trillion in 2024)


def amount(s):
    """A fee or commission in $, or None when blank or past FEE_CAP."""
    s = (s or "").strip()
    if not s:
        return None
    v = _num(s)
    return v if v <= FEE_CAP else None


def full_filing(r):
    """A Form 5500 row -> the filing columns we keep (columns a year's file lacks read as blank)."""
    return {**{c: (r.get(c) or "") for c in FILING_COLS}, "FORM": "5500"}


def sf_filing(r):
    """A Form 5500-SF row (small plans, under 100 participants) -> the same columns as full_filing, plus the SF's
    own assets, broker fees (line 10e) and administrative fees. None for welfare-only plans."""
    if not (r.get("SF_TYPE_PENSION_BNFT_CODE") or "").strip():
        return None
    out = {c: (r.get(src) or "") for c, src in SF_COLS.items()}
    out.update(SCH_C_ATTACHED_IND="", FORM="5500-SF")
    return out


# Schedule A line 2(e) organization codes.
BROKER_TYPES = {"1": "bank", "2": "trust company", "3": "insurance agent or broker", "4": "agent or broker",
                "5": "third party administrator", "6": "investment company", "7": "investment adviser",
                "8": "labor union", "9": "foreign entity", "0": "other"}
BROKER_RIA_CODES = {"4", "7"}  # only these are matched to RIA CRDs; insurance agencies share too many names
BROKER_COLS = ["year", "ack_id", "sponsor_ein", "plan_num", "sponsor_name", "sponsor_state", "benefit", "carrier",
               "carrier_naic", "covered", "broker", "broker_type", "broker_city", "broker_state", "broker_zip",
               "commissions", "fees", "crd"]


def schedule_a_brokers(sch_a, part1, by_ack, index=None):
    """Schedule A (insurance contracts) brokers paid commissions or fees, one row per filing, contract and broker.
    benefit = pension (an annuity or other pension contract) or welfare (health, life, disability ...)."""
    contracts = {}
    for c in sch_a:
        if c["ACK_ID"] in by_ack:
            welfare = any((v or "") == "1" for k, v in c.items() if k.startswith("WLFR_BNFT_") and k.endswith("_IND"))
            contracts[(c["ACK_ID"], c["FORM_ID"])] = (c, "welfare" if welfare else "pension")
    out = []
    for b in part1:
        f = by_ack.get(b["ACK_ID"])
        name = (b.get("INS_BROKER_NAME") or "").strip()
        if f is None or not name:
            continue
        c, benefit = contracts.get((b["ACK_ID"], b["FORM_ID"]), ({}, ""))
        code, state = (b.get("INS_BROKER_CODE") or "").strip(), (b.get("INS_BROKER_US_STATE") or "").strip()
        crd = index.match(name, state)[0] if index and code in BROKER_RIA_CODES else None
        out.append({"year": int(f["FORM_PLAN_YEAR_BEGIN_DATE"][:4]), "ack_id": b["ACK_ID"],
                    "sponsor_ein": f["SPONS_DFE_EIN"], "plan_num": f["SPONS_DFE_PN"],
                    "sponsor_name": f.get("SPONSOR_DFE_NAME", ""), "sponsor_state": f.get("SPONS_DFE_MAIL_US_STATE", ""),
                    "benefit": benefit, "carrier": (c.get("INS_CARRIER_NAME") or "").strip(),
                    "carrier_naic": (c.get("INS_CARRIER_NAIC_CODE") or "").strip(),
                    "covered": int(_num(c.get("INS_PRSN_COVERED_EOY_CNT"))) if c else "",
                    "broker": name, "broker_type": BROKER_TYPES.get(code, ""),
                    "broker_city": (b.get("INS_BROKER_US_CITY") or "").strip(), "broker_state": state,
                    "broker_zip": (b.get("INS_BROKER_US_ZIP") or "").strip(),
                    "commissions": amount(b.get("INS_BROKER_COMM_PD_AMT")),
                    "fees": amount(b.get("INS_BROKER_FEES_PD_AMT")),
                    "crd": crd or ""})
    return out


def broker_comp_by_ack(brokers):
    out = collections.defaultdict(float)
    for b in brokers:
        out[b["ack_id"]] += (b["commissions"] or 0.0) + (b["fees"] or 0.0)
    return dict(out)


def build(out_dir, first_year=2016):
    out_dir.mkdir(parents=True, exist_ok=True)
    # 1. Filings: one per plan and plan year, latest received wins.
    def recent(f):
        y = f["FORM_PLAN_YEAR_BEGIN_DATE"][:4]
        return y.isdigit() and int(y) >= first_year
    filings = [f for p in year_files("F_5500") for r in zip_rows(p) if recent(f := full_filing(r))]
    n_full = len(filings)
    filings += [f for p in year_files("F_5500_SF") for r in zip_rows(p) if (f := sf_filing(r)) and recent(f)]
    print(f"filings read: {n_full:,} Form 5500, {len(filings) - n_full:,} Form 5500-SF")
    filings = dedupe_filings(filings)
    by_ack = {r["ACK_ID"]: r for r in filings}
    print(f"filings: {len(filings):,} plan years")
    assets = {}
    for p in year_files("F_SCH_H"):
        for r in zip_rows(p):
            if r["ACK_ID"] in by_ack:
                assets[r["ACK_ID"]] = _num(r.get("NET_ASSETS_EOY_AMT"))
    # 2. Providers with their service codes.
    codes = collections.defaultdict(set)
    for p in year_files("F_SCH_C_PART1_ITEM2_CODES"):
        for r in zip_rows(p):
            if r["ACK_ID"] in by_ack:
                codes[(r["ACK_ID"], r["ROW_ORDER"])].add(r["SERVICE_CODE"].strip())
    import iapd as lm
    aum = {crd: max((v[0] or 0.0) for v in hist.values()) for crd, hist in lm.load_firm_history().items() if hist}
    index = FirmIndex(sec_firm_names(), aum=aum)
    providers = []
    for p in year_files("F_SCH_C_PART1_ITEM2"):
        for r in zip_rows(p):
            f = by_ack.get(r["ACK_ID"])
            if f is None:
                continue
            c = codes.get((r["ACK_ID"], r["ROW_ORDER"]), set())
            rl = role(c)
            if not rl:
                continue
            name, state = r["PROVIDER_OTHER_NAME"].strip(), r["PROVIDER_OTHER_US_STATE"].strip()
            crd, how = (None, "")
            if rl in ("advisor", "consultant"):
                crd, how = index.match(name, state)
            providers.append({
                "ack_id": r["ACK_ID"], "sponsor_ein": f["SPONS_DFE_EIN"], "plan_num": f["SPONS_DFE_PN"],
                "year": int(f["FORM_PLAN_YEAR_BEGIN_DATE"][:4]), "name": name,
                "ein": r["PROVIDER_OTHER_EIN"].strip(), "city": r["PROVIDER_OTHER_US_CITY"].strip(), "state": state,
                "codes": " ".join(sorted(c)), "role": rl, "relation": r["PROVIDER_OTHER_RELATION"].strip(),
                "direct_comp": _num(r["PROVIDER_OTHER_DIRECT_COMP_AMT"]),
                "indirect_comp": _num(r["PROV_OTHER_TOT_IND_COMP_AMT"]),
                "managed_account": int(rl == "advisor" and is_managed_account(name)),
                "crd": crd or "", "match": how if crd else ("ambiguous" if how == "ambiguous" else "")})
    adv_like = [p for p in providers if p["role"] in ("advisor", "consultant")]
    propagate_by_ein(adv_like)
    for p in providers:  # a consultant counts as the plan's advisor only when it is a registered adviser
        if p["role"] == "consultant" and p["crd"]:
            p["role"] = "advisor"
        if p["role"] == "advisor" and p["crd"] and is_managed_account(p["name"]):
            p["managed_account"] = 1
    print(f"providers: {len(providers):,}")
    write_csv(out_dir / "providers.csv.gz", providers, list(providers[0]))

    # 2b. Schedule A insurance brokers (full 5500 only; the SF reports a total, line 10e).
    sch_a = [r for p in year_files("F_SCH_A") for r in zip_rows(p) if r["ACK_ID"] in by_ack]
    brokers = schedule_a_brokers(sch_a, (r for p in year_files("F_SCH_A_PART1") for r in zip_rows(p)), by_ack, index)
    del sch_a
    write_csv(out_dir / "ins_brokers.csv.gz", brokers, BROKER_COLS)
    broker_comp = broker_comp_by_ack(brokers)
    print(f"insurance broker rows: {len(brokers):,}")

    # 3. Plan-year rows and the per-plan sets used for switches.
    per_ack = collections.defaultdict(list)
    for p in providers:
        per_ack[p["ack_id"]].append(p)
    plan_rows, plans = [], collections.defaultdict(dict)
    for ack, f in by_ack.items():
        provs = per_ack.get(ack, [])
        advs = [p for p in provs if p["role"] == "advisor" and not p["managed_account"]]
        rks = [p for p in provs if p["role"] == "recordkeeper"]
        year = int(f["FORM_PLAN_YEAR_BEGIN_DATE"][:4])
        row = {
            "year": year, "ack_id": ack, "sponsor_ein": f["SPONS_DFE_EIN"], "plan_num": f["SPONS_DFE_PN"],
            "plan_name": f["PLAN_NAME"], "sponsor_name": f["SPONSOR_DFE_NAME"],
            "city": f["SPONS_DFE_MAIL_US_CITY"], "state": f["SPONS_DFE_MAIL_US_STATE"],
            "zip": f["SPONS_DFE_MAIL_US_ZIP"], "phone": f["SPONS_DFE_PHONE_NUM"],
            "business_code": f["BUSINESS_CODE"], "participants": int(_num(f["TOT_PARTCP_BOY_CNT"])),
            "assets": assets.get(ack, "") if f["FORM"] == "5500" else _num(f["NET_ASSETS_EOY_AMT"]),
            "is_401k": int(is_401k(f["TYPE_PENSION_BNFT_CODE"])),
            "pension_codes": f["TYPE_PENSION_BNFT_CODE"], "sch_c": f["SCH_C_ATTACHED_IND"],
            "advisors": " | ".join(p["name"] for p in advs),
            "advisor_crds": ";".join(sorted({p["crd"] for p in advs if p["crd"]})),
            "advisor_comp": sum(p["direct_comp"] + p["indirect_comp"] for p in advs),
            "managed_account": " | ".join(p["name"] for p in provs if p["managed_account"]),
            "recordkeepers": " | ".join(p["name"] for p in rks), "form": f["FORM"],
            "broker_comp": (amount(f["BROKER_FEES_PAID_AMT"]) if f["FORM"] == "5500-SF" else broker_comp.get(ack, 0.0)),
            "admin_fees": amount(f["ADMIN_FEES_AMT"]) if f["FORM"] == "5500-SF" else ""}
        plan_rows.append(row)
        if provs:
            plans[(f["SPONS_DFE_EIN"], f["SPONS_DFE_PN"])][year] = {
                "advisors": {advisor_id(p) for p in advs},
                "recordkeepers": {rk_family(p["name"]) for p in rks if rk_family(p["name"])}}
    plan_rows.sort(key=lambda r: (r["year"], r["sponsor_ein"], r["plan_num"]))
    write_csv(out_dir / "plans.csv.gz", plan_rows, list(plan_rows[0]))

    # 4. Switches and the per-RIA book.
    names = {}
    for p in providers:
        names.setdefault(advisor_id(p), p["name"])
    info = {(r["sponsor_ein"], r["plan_num"], r["year"]): r for r in plan_rows}
    family = {i: adv_family(n) for i, n in names.items()}
    switches = find_switches(plans, family)
    flag_migrations(switches, provider_plan_counts(plans))
    for s in switches:
        r = info[(s["plan"][0], s["plan"][1], s["year"])]
        s.update(sponsor_ein=s["plan"][0], plan_num=s["plan"][1], sponsor_name=r["sponsor_name"],
                 plan_name=r["plan_name"], state=r["state"], participants=r["participants"], assets=r["assets"],
                 is_401k=r["is_401k"], from_name=_names(s["from"], names), to_name=_names(s["to"], names))
    switches.sort(key=lambda s: (s["year"], s["kind"], s["sponsor_ein"]))
    write_csv(out_dir / "switches.csv", switches,
              ["year", "kind", "sponsor_ein", "plan_num", "sponsor_name", "plan_name", "state", "participants",
               "assets", "is_401k", "from", "from_name", "to", "to_name"])
    book = ria_book(plan_rows, switches)
    write_csv(out_dir / "ria_plans.csv", book, ["crd", "year", "plans", "participants", "plan_assets", "plans_won",
                                                "plans_lost"])

    advisor_rows = [p for p in providers if p["role"] == "advisor" and not p["managed_account"]]
    summary = {
        "built": dt.date.today().isoformat(), "plan_years": len(plan_rows),
        "plan_years_by_form": dict(collections.Counter(r["form"] for r in plan_rows)),
        "ins_broker_rows": len(brokers), "ins_broker_rows_by_benefit": dict(collections.Counter(b["benefit"] for b in brokers)),
        "ins_broker_rows_with_crd": sum(1 for b in brokers if b["crd"]),
        "plan_years_by_year": dict(sorted(collections.Counter(r["year"] for r in plan_rows).items())),
        "providers": len(providers), "advisor_rows": len(advisor_rows),
        "advisor_rows_matched": sum(1 for p in advisor_rows if p["crd"]),
        "match_methods": dict(collections.Counter(p["match"] for p in advisor_rows)),
        "managed_account_rows": sum(p["managed_account"] for p in providers),
        "plans_with_ria_advisor_by_year": dict(sorted(collections.Counter(
            r["year"] for r in plan_rows if r["advisor_crds"]).items())),
        "switches_by_year_kind": {f"{y} {k}": n for (y, k), n in sorted(collections.Counter(
            (s["year"], s["kind"]) for s in switches).items())},
        "rias_with_plans": len({b["crd"] for b in book if b["plans"]})}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return summary


def advisor_id(p):
    if p["crd"]:
        return "crd:" + p["crd"]
    if p["ein"]:
        return "ein:" + p["ein"]
    return "name:" + norm_name(p["name"])


def _names(ids, names):
    return " | ".join(names.get(i, i) for i in filter(None, ids.split(";")))


def use_data(data):
    global RAW, SEC_DIR, NAMES_CACHE
    import iapd
    RAW, SEC_DIR = Path(data) / "raw" / "form5500", Path(data) / "raw" / "sec_ria_history"
    NAMES_CACHE = SEC_DIR / "firm_names_all.json.gz"
    iapd.FIRM_HIST_CACHE = SEC_DIR / "firm_history.json.gz"


def parse_years(s):
    a, _, b = s.partition("-")
    return list(range(int(a), int(b or a) + 1))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--years", default=f"2016-{dt.date.today().year - 1}")
    b = sub.add_parser("build")
    b.add_argument("--out", type=Path, default=OUT_ROOT / dt.date.today().isoformat())
    b.add_argument("--first-year", type=int, default=2016)
    b.add_argument("--refresh-names", action="store_true", help="rebuild the SEC/IAPD firm name cache")
    for x in (f, b):
        x.add_argument("--data", type=Path, help="data folder (default: this repo's data/)")
    a = ap.parse_args(argv)
    if a.data:
        use_data(a.data)
    if a.cmd == "fetch":
        fetch(parse_years(a.years))
    else:
        if a.refresh_names and NAMES_CACHE.exists():
            NAMES_CACHE.unlink()
        build(a.out, a.first_year)


if __name__ == "__main__":
    main()
