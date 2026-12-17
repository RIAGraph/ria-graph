"""Form ADV schedules: owners and officers, advisor roles, custodians, private funds and their service providers,
wrap programs, offices and successions.

Sources:
  - SEC bulk Form ADV Part 1 data 2011-11-05..2024-12-31 (data/raw/adv_bulk/adv-filing-data-*-part{1,2}.zip):
    the last filing of each firm in each year.
  - Current filings (2025-26) as text from adv_fetch.py (data/raw/adv_current/<date>/<crd>.txt.gz), parsed here.

  build --current data/raw/adv_current/<date> --out data/adv/<date>
Outputs (one row per firm and year for history, `year` = "current" for the IAPD text):
  owners.csv.gz          Schedule A (direct owners, executive officers) and B (indirect owners)
  owner_changes.csv      owners (5%+) added or removed between a firm's consecutive years
  roles.csv.gz           every IAPD advisor at a registered firm: owner | officer | advisor, book_owner (Estimate)
  custodians.csv.gz      5.K.(3) custodians holding 10%+ of separately managed account assets, with $ amounts
  private_funds.csv.gz   7.B.(1) funds with gross asset value, auditors, administrators, custodians, prime brokers, marketers
  wrap_programs.csv.gz   5.I.(2) wrap programs the firm manages money in, with sponsor
  offices.csv.gz         1.F other offices, with advisory headcount
  successions.csv        Section 4 (bulk only): firms that took over another adviser's business
  items.csv.gz           Items 5D/5E/5G/5I/5K(1)/6A/7A: services, client types, fees, other businesses, affiliations,
                         SMA asset mix and short search tags. `current` comes from the newest SEC monthly
                         registered-adviser file (data/raw/sec_ria_history/iaMMDDYY.zip; SEC-registered firms only)
                         plus, for the firms it skips (state-registered), the IAPD PDF read with its checkboxes by
                         adv_state_items.py (newest data/raw/adv_marked/<date>, or --marked). Newer filing wins.
"""
import argparse
import collections
import csv
import gzip
import io
import json
import re
import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BULK = ROOT / "data" / "raw" / "adv_bulk"
MONTHLY_DIR = ROOT / "data" / "raw" / "sec_ria_history"
PEOPLE = ROOT / "data" / "events" / "snapshot" / "people.json.gz"
FIRMS = ROOT / "data" / "events" / "snapshot" / "firms.json.gz"
OWNER_CODES = {"A", "B", "C", "D", "E", "F"}  # 5%+ (F: GP/trustee/manager on Schedule B)
CODE_BAND = {"NA": "<5%", "A": "5-10%", "B": "10-25%", "C": "25-50%", "D": "50-75%", "E": "75%+", "F": "GP/trustee"}
SUPPORT_TITLE = re.compile(r"\b(COMPLIANCE|CCO|COO|CFO|FINOP|OPERATIONS|COUNSEL|SECRETARY|TREASURER|CONTROLLER|"
                           r"ADMINISTRAT|HUMAN RESOURCES|MARKETING|TECHNOLOGY|CTO|CIO)\b")
BOOK_MIN_YRS = 5

# --- current filings (pdftotext -layout text) ---------------------------------------------------------------------

ROW = re.compile(r"^(?P<name>\S.*?)\s+(?P<kind>I|DE|FE)\s{2,}(?P<mid>.*?)\s+(?P<acq>\d{2}/\d{4})\s+"
                 r"(?P<code>NA|[A-F])\s+(?P<ctl>[YN])\s+(?P<pr>[YN])(?:\s+(?P<crd>\S+))?\s*$")
STOP = re.compile(r"^(Schedule [A-Z]\b|SECTION |Item \d|DRP Pages|Execution Pages)")


def _schedule_lines(text, which):
    lines, on, table = [], False, False
    for ln in text.splitlines():
        s = ln.strip()
        if ln.rstrip() == f"Schedule {which}":
            on, table = True, False
            continue
        if on and STOP.match(ln) and ln.rstrip() != f"Schedule {which}":
            break
        if on and s.startswith("FULL LEGAL NAME"):
            table = True
            continue
        if on and table:
            lines.append(ln)
    return lines


def parse_owners(text):
    """Schedule A and B rows -> [{schedule, name, kind, title, entity, acquired, code, control, pr, owner_crd}].
    Long names, titles and (Schedule B) entity names wrap onto the next lines; each wrapped piece goes to the column it
    sits under."""
    out = []
    for sched in ("A", "B"):
        last, cols = None, None
        for ln in _schedule_lines(text, sched):
            if not ln.strip() or "No Information Filed" in ln:
                continue
            m = ROW.match(ln)
            if m:
                pieces = [(x.start() + m.start("mid"), x.group()) for x in re.finditer(r"\S+(?: \S+)*", m["mid"])]
                status_col = pieces[1][0] if sched == "B" and len(pieces) > 1 else None
                if status_col is None:
                    entity, title = "", " ".join(t for _, t in pieces)
                else:
                    entity = " ".join(t for c, t in pieces if c < status_col)
                    title = " ".join(t for c, t in pieces if c >= status_col)
                cols = (m.start("kind"), m.start("mid"), status_col, m.start("acq"))
                last = {"schedule": sched, "name": m["name"].strip(), "kind": m["kind"], "title": title,
                        "entity": entity, "acquired": m["acq"], "code": m["code"], "control": m["ctl"], "pr": m["pr"],
                        "owner_crd": m["crd"] if (m["crd"] or "").isdigit() else ""}
                out.append(last)
            elif last is not None and not re.search(r"Name\)|Name, First|No\.\s*$|FULL LEGAL", ln):
                kind_c, mid_c, status_c, acq_c = cols
                for x in re.finditer(r"\S+(?: \S+)*", ln):
                    c, t = x.start(), x.group()
                    if c < kind_c - 1:
                        last["name"] = f"{last['name']} {t}"
                    elif mid_c - 2 <= c < acq_c - 1:
                        if status_c is not None and c < status_c - 1:
                            last["entity"] = f"{last['entity']} {t}".strip()
                        else:
                            last["title"] = f"{last['title']} {t}".strip()
    return out


def _section(text, start, stop=r"^(SECTION |Item \d|Schedule [A-Z]\b)"):
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith(start):
            out = []
            for ln2 in lines[i + 1:]:
                if re.match(stop, ln2):
                    break
                out.append(ln2)
            return out
    return []


def _value_after(lines, i):
    for ln in lines[i + 1:i + 6]:
        s = ln.strip()
        if s and not s.startswith("(include"):
            return s
    return ""


def _money(s):
    s = s.replace("$", "").replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def parse_custodians(text):
    """5.K.(3) -> [{custodian, sec_number, amount}]."""
    out, cur = [], None
    lines = _section(text, "SECTION 5.K.(3)")
    for i, ln in enumerate(lines):
        if "Legal name of custodian:" in ln:
            cur = {"custodian": _value_after(lines, i), "sec_number": "", "amount": None}
            out.append(cur)
        elif cur and "provide its SEC registration number" in ln:
            v = _value_after(lines, i)
            cur["sec_number"] = v.replace(" ", "") if re.match(r"^\d+ ?- ?\d+$", v) else ""
        elif cur and "is held at the custodian?" in ln:
            cur["amount"] = _money(_value_after(lines, i))
    return out


FUND_LABELS = {"Name of the auditing firm:": "auditors", "Name of administrator:": "administrators",
               "Legal name of custodian:": "custodians", "Name of the prime broker:": "prime_brokers",
               "Name of the marketer:": "marketers"}


def parse_funds(text):
    """7.B.(1) -> [{fund, fund_id, gav, auditors, administrators, custodians, prime_brokers, marketers}]."""
    out, cur = [], None
    lines = _section(text, "SECTION 7.B.(1)", stop=r"^(SECTION 7\.B\.\(2\)|SECTION [89]|Item \d|Schedule [A-Z]\b)")
    for i, ln in enumerate(lines):
        if "(a) Name of the private fund:" in ln:
            cur = {"fund": _value_after(lines, i), "fund_id": "", "gav": None, **{k: [] for k in FUND_LABELS.values()}}
            out.append(cur)
        elif cur is None:
            continue
        elif "(b) Private fund identification number:" in ln and not cur["fund_id"]:
            cur["fund_id"] = _value_after(lines, i)
        elif "Current gross asset value of the private fund:" in ln:
            cur["gav"] = _money(_value_after(lines, i))
        else:
            for label, k in FUND_LABELS.items():
                if label in ln:
                    v = _value_after(lines, i)
                    if v and v not in cur[k]:
                        cur[k].append(v)
    return out


def parse_wrap(text):
    out, cur = [], None
    lines = _section(text, "SECTION 5.I.(2)")
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s == "Name of Wrap Fee Program":
            cur = {"program": _value_after(lines, i), "sponsor": "", "sponsor_crd": ""}
            out.append(cur)
        elif cur and s == "Name of Sponsor":
            cur["sponsor"] = _value_after(lines, i)
        elif cur and s.startswith("Sponsor's CRD Number"):
            v = _value_after(lines, i)
            cur["sponsor_crd"] = v if v.isdigit() else ""
    return out


def parse_offices(text):
    out, cur = [], None
    lines = _section(text, "SECTION 1.F.")
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("City:") and "State:" in s:
            parts = re.split(r"\s{2,}", _value_after(lines, i))
            cur = {"city": parts[0] if parts else "", "state": parts[1] if len(parts) > 1 else "",
                   "country": parts[2] if len(parts) > 2 else "", "zip": parts[3] if len(parts) > 3 else "",
                   "employees": None}
            out.append(cur)
        elif cur and s.startswith("How many employees perform investment advisory functions"):
            v = _value_after(lines, i)
            cur["employees"] = int(v) if v.isdigit() else None
    return out


def parse_current(text):
    return {"owners": parse_owners(text), "custodians": parse_custodians(text), "funds": parse_funds(text),
            "wrap": parse_wrap(text), "offices": parse_offices(text)}


# --- bulk 2011-2024 -----------------------------------------------------------------------------------------------

def _zip_csv(zpath, suffix):
    """Rows of the one CSV in a bulk zip whose name ends with suffix (latin-1)."""
    with zipfile.ZipFile(zpath) as z:
        name = next(n for n in z.namelist() if n.endswith(suffix))
        with z.open(name) as fh:
            yield from csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1", newline=""))


def _bulk_zips():
    return sorted(BULK.glob("adv-filing-data-*.zip"))


def _bulk_table(suffix):
    for z in _bulk_zips():
        with zipfile.ZipFile(z) as zz:
            if any(n.endswith(suffix) for n in zz.namelist()):
                return _zip_csv(z, suffix)
    raise FileNotFoundError(suffix)


def _mdy(s):
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s or "")
    return f"{m[3]}-{m[1]}-{m[2]}" if m else ""


def latest_filings(base_rows):
    """Base_A rows -> {FilingID: (crd, year, date)} keeping the last filing of each firm in each calendar year."""
    best = {}
    for r in base_rows:
        crd, d = (r.get("1E1") or "").strip(), _mdy(r.get("DateSubmitted"))
        if not crd or not d:
            continue
        k = (crd, d[:4])
        if k not in best or (d, int(r["FilingID"])) > (best[k][1], int(best[k][0])):
            best[k] = (r["FilingID"], d)
    return {fid: (crd, y, d) for (crd, y), (fid, d) in best.items()}


def bulk_owner_rows(rows, picks):
    out = []
    for r in rows:
        p = picks.get(r["FilingID"])
        if p:
            out.append({"crd": p[0], "year": p[1], "filed": p[2], "schedule": r.get("Schedule", ""),
                        "name": r.get("Full Legal Name", "").strip(), "kind": r.get("DE/FE/I", ""),
                        "title": r.get("Title or Status", "").strip(), "entity": r.get("Entity in Which", "").strip(),
                        "acquired": r.get("Status Acquired", ""), "code": r.get("Ownership Code", "").strip(),
                        "control": r.get("Control Person", ""), "owner_crd": (r.get("OwnerID") or "").strip()})
    return out


def _year_order(y):
    return (1, 0) if y == "current" else (0, int(y))


def _owner_key(r):
    if r["kind"] == "I" and r["owner_crd"]:
        return r["owner_crd"]
    return re.sub(r"[^A-Z0-9]", "", r["name"].upper())


def owner_changes(owner_rows):
    """Owners with code A-F, compared year to year per firm -> [{crd, year, change, name, code}]."""
    by = collections.defaultdict(lambda: collections.defaultdict(dict))
    for r in owner_rows:
        if r["code"] in OWNER_CODES:
            by[r["crd"]][r["year"]][_owner_key(r)] = r
    out = []
    for crd, years in by.items():
        ys = sorted(years, key=_year_order)
        for a, b in zip(ys, ys[1:]):
            for k in years[b].keys() - years[a].keys():
                out.append({"crd": crd, "year": b, "change": "added", "name": years[b][k]["name"],
                            "code": years[b][k]["code"]})
            for k in years[a].keys() - years[b].keys():
                out.append({"crd": crd, "year": b, "change": "removed", "name": years[a][k]["name"],
                            "code": years[a][k]["code"]})
    return out


def roles(people, firms, owners_current, today=None):
    """IAPD advisors at registered firms -> [{crd, name, firm_crd, firm_name, role, title, owner_code, book_owner}].
    role: owner (Schedule A/B code A-F), officer (Schedule A executive, <5%), advisor (everyone else).
    book_owner (Estimate): owners, and advisors or officers with BOOK_MIN_YRS+ at the firm whose title isn't support."""
    today = today or date.today().isoformat()
    sched = collections.defaultdict(dict)
    for r in owners_current:
        if r["owner_crd"] and r["kind"] == "I":
            k = (r["crd"], r["owner_crd"])
            prev = sched.get(k)
            if prev is None or (r["code"] in OWNER_CODES and prev["code"] not in OWNER_CODES):
                sched[k] = r
    out = []
    for crd, p in people.items():
        for firm, (start, org) in p["cur"].items():
            f = firms.get(firm)
            if not f or f["kind"] == "era":
                continue
            s = sched.get((firm, crd))
            role = "owner" if s and s["code"] in OWNER_CODES else "officer" if s else "advisor"
            title = s["title"] if s else ""
            yrs = (date.fromisoformat(today) - date.fromisoformat(start)).days / 365.25
            book = role == "owner" or (yrs >= BOOK_MIN_YRS and not SUPPORT_TITLE.search(title))
            out.append({"crd": crd, "name": p["name"], "firm_crd": firm, "firm_name": f["name"], "role": role,
                        "title": title, "owner_code": s["code"] if s else "", "ownership": CODE_BAND.get(
                            s["code"], "") if s else "", "yrs_at_firm": round(yrs, 1), "book_owner": int(book)})
    return out


# --- build --------------------------------------------------------------------------------------------------------

def _write(path, rows, fields=None):
    fields = fields or (list(rows[0]) if rows else ["crd"])
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _join(xs):
    return "; ".join(xs)


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None



# --- Items 5/6/7: services, clients, fees, other businesses, affiliations, SMA asset mix (firm tags) ---------------

SERVICES = ["financial planning", "portfolio management (individuals)", "portfolio management (investment companies)",
            "portfolio management (pooled vehicles)", "portfolio management (institutions)", "pension consulting",
            "selection of other advisers", "newsletters", "security ratings or pricing", "market timing",
            "educational seminars", "other"]
COMPENSATION = ["percent of AUM", "hourly charges", "subscription fees", "fixed fees", "commissions",
                "performance fees", "other"]
CLIENTS = dict(zip("abcdefghijklmn", [
    "individuals", "high net worth individuals", "banks or thrifts", "investment companies",
    "business development companies", "pooled investment vehicles", "pension and profit sharing plans",
    "charitable organizations", "state or municipal governments", "other investment advisers", "insurance companies",
    "sovereign wealth funds", "corporations or other businesses", "other"]))
OTHER_BUSINESS = ["broker-dealer", "registered representative of a broker-dealer",
                  "commodity pool operator or trading adviser", "futures commission merchant",
                  "real estate broker, dealer or agent", "insurance broker or agent", "bank", "trust company",
                  "municipal advisor", "security-based swap dealer", "major security-based swap participant",
                  "accountant or accounting firm", "lawyer or law firm", "other financial product salesperson"]
AFFILIATIONS = ["broker-dealer", "other investment adviser", "municipal advisor", "security-based swap dealer",
                "major security-based swap participant", "commodity pool operator or trading adviser",
                "futures commission merchant", "bank or thrift", "trust company", "accountant or accounting firm",
                "lawyer or law firm", "insurance company or agency", "pension consultant",
                "real estate broker or dealer", "sponsor of limited partnerships",
                "sponsor of pooled investment vehicles"]
ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"]
SMA = {"equity": ["i", "ii"], "fixed_income": ["iii", "iv", "v", "vi", "vii"], "derivatives": ["viii"],
       "funds": ["ix"], "private_funds": ["x"], "cash": ["xi"], "other": ["xii"]}
SMA_TAG = {"equity": "equities", "fixed_income": "fixed income", "funds": "mutual funds/etfs",
           "private_funds": "private funds", "derivatives": "derivatives", "cash": "cash"}
SERVICE_TAG = {1: "financial planning", 2: "portfolio management", 3: "fund management", 4: "private funds",
               5: "institutional", 6: "pension consulting", 7: "manager selection", 8: "newsletters",
               11: "seminars"}
COMP_TAG = {1: "aum fee", 2: "hourly fee", 3: "subscription fee", 4: "flat fee", 5: "commissions",
            6: "performance fee"}
CLIENT_TAG = {"b": "high net worth", "f": "private funds", "g": "retirement plans", "h": "charities",
              "i": "government"}
# hybrid = the firm itself is a broker-dealer (6A1/6A2), or it advises individuals (5G1/5G2) and has employees who
# are BD reps (5B2 > 0). Without the individuals test, fund managers' wholesalers count. Set in items_row. An
# affiliated broker-dealer (7A1, often a fund distributor) gets its own tag.
FLAG_TAGS = [("affiliated broker-dealer", ["7A1"]), ("insurance", ["6A6", "7A12"]),
             ("bank/trust", ["6A7", "6A8", "7A8", "7A9"]), ("cpa firm", ["6A12", "7A10"]),
             ("law firm", ["6A13", "7A11"]), ("real estate", ["6A5", "7A14"]), ("private funds", ["7A16"])]
SMA_TAG_MIN = 10
ITEM_FIELDS = ["crd", "year", "filed", "services", "services_other", "client_types", "compensation",
               "other_business", "affiliations", "broker_dealer", "bd_affiliate", "bd_reps", "insurance", "wrap",
               *[f"sma_{k}_pct" for k in SMA], "tags"]


def _amount(s):
    s = (s or "").replace(",", "").replace("$", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def bulk_getter(base, k1):
    """Key lookup over one bulk Base_A row (+ its Schedule D 5K(1) row). Keys: '5G1', '5G12-Other', '5D.a.1',
    'SMA.vi'."""
    k1 = k1 or {}

    def get(key):
        if key.startswith("5D."):
            _, letter, part = key.split(".")
            return base.get(f"5D{part}{letter}", "")
        if key.startswith("SMA."):
            r = key[4:]
            for k in (f"5K(1)(a)({r})EOY", f"5K(1)(a){r})EOY", f"5K(1)(b)({r})"):
                if k1.get(k, "").strip():
                    return k1[k]
            return ""
        return base.get(key, "")
    return get


def monthly_getter(row):
    """Same keys over one row of the SEC monthly registered-adviser file (iaMMDDYY.csv)."""
    def get(key):
        if key.startswith("5D."):
            _, letter, part = key.split(".")
            return row.get(f"5D({letter})({part})", "")
        if key.startswith("SMA."):
            r = key[4:]
            for k in (f"5.K.(1)(a)({r}) end year percentage", f"5.K.(1)(b)({r}) end year percentage"):
                if (row.get(k) or "").strip():
                    return row[k]
            return ""
        m = re.match(r"(\d[A-Z])(\d+)(-Other)?$", key)
        return row.get(f"{m[1]}({m[2]}){m[3] or ''}", "") if m else row.get(key, "")
    return get


def items_row(get):
    """Form ADV Items 5D/5E/5G/5I/5K(1)/6A/7A -> one adv_items row (without crd/year/filed)."""
    def yes(key):
        return (get(key) or "").strip().upper() == "Y"

    def picked(item, labels):
        return [lab for i, lab in enumerate(labels, 1) if yes(f"{item}{i}")]

    def has_client(letter):
        n, few, aum = (get(f"5D.{letter}.{p}") or "" for p in (1, 2, 3))
        return (_amount(n) or 0) > 0 or (_amount(aum) or 0) > 0 or few.strip().upper() in ("Y", "FEWER THAN 5 CLIENTS")

    sma = {}
    for k, romans in SMA.items():
        vals = [v for v in (_amount(get(f"SMA.{r}")) for r in romans) if v is not None]
        sma[k] = round(sum(vals), 1) if vals else None
    clients = [lab for letter, lab in CLIENTS.items() if has_client(letter)]
    bd_reps = _amount(get("5B2"))
    bd_reps = int(bd_reps) if bd_reps is not None else None
    hybrid = yes("6A1") or yes("6A2") or ((bd_reps or 0) > 0 and (yes("5G1") or yes("5G2")))
    tags = [t for i, t in SERVICE_TAG.items() if yes(f"5G{i}")]
    tags += [t for i, t in COMP_TAG.items() if yes(f"5E{i}")]
    tags += [t for letter, t in CLIENT_TAG.items() if has_client(letter)]
    tags += ["hybrid"] if hybrid else []
    tags += [t for t, keys in FLAG_TAGS if any(yes(k) for k in keys)]
    tags += ["wrap programs"] if yes("5I1") else []
    tags += [SMA_TAG[k] for k in SMA_TAG if (sma[k] or 0) >= SMA_TAG_MIN]
    return {"services": _join(picked("5G", SERVICES)), "services_other": (get("5G12-Other") or "").strip(),
            "client_types": _join(clients), "compensation": _join(picked("5E", COMPENSATION)),
            "other_business": _join(picked("6A", OTHER_BUSINESS)), "affiliations": _join(picked("7A", AFFILIATIONS)),
            "broker_dealer": int(yes("6A1") or yes("6A2")), "bd_affiliate": int(yes("7A1")), "bd_reps": bd_reps,
            "insurance": int(yes("6A6") or yes("7A12")), "wrap": int(yes("5I1")),
            **{f"sma_{k}_pct": v for k, v in sma.items()}, "tags": _join(dict.fromkeys(tags))}


def bulk_items(base_rows, k1_rows, picks):
    """adv_items rows for the picked bulk filings (last filing per firm and year)."""
    k1 = {r.get("FilingID") or r.get("Filing ID"): r for r in k1_rows
          if (r.get("FilingID") or r.get("Filing ID")) in picks}
    out = []
    for r in base_rows:
        p = picks.get(r.get("FilingID"))
        if p:
            out.append({"crd": p[0], "year": p[1], "filed": p[2], **items_row(bulk_getter(r, k1.get(r["FilingID"])))})
    return out


def _monthly_key(path):
    m = re.match(r"ia(\d{2})(\d{2})(\d{2}|\d{4})\.zip$", path.name)
    if not m:
        return None
    yy = int(m[3])
    return (yy + 2000 if yy < 100 else yy), int(m[1]), int(m[2])


def latest_monthly(folder):
    """Newest SEC monthly registered-adviser zip (iaMMDDYY.zip / iaMMDDYYYY.zip; exempt files skipped)."""
    files = [(k, p) for p in Path(folder).glob("ia*.zip") if (k := _monthly_key(p))]
    return max(files)[1] if files else None


def monthly_items(zpath):
    """adv_items rows (year='current') for every SEC-registered firm in one monthly file."""
    with zipfile.ZipFile(zpath) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        with z.open(name) as fh:
            rows = list(csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1", newline="")))
    out = []
    for r in rows:
        crd = (r.get("Organization CRD#") or "").strip()
        if crd:
            out.append({"crd": crd, "year": "current", "filed": _mdy(r.get("Latest ADV Filing Date")),
                        **items_row(monthly_getter(r))})
    return out


def merge_current_items(items, extra):
    """Add `extra` current rows to `items`; for a firm with a current row in both, the newer `filed` wins (tie: items)."""
    cur = {r["crd"]: r for r in items if r["year"] == "current"}
    for r in extra:
        old = cur.get(r["crd"])
        if old is None or (r["filed"] or "") > (old["filed"] or ""):
            cur[r["crd"]] = r
    return [r for r in items if r["year"] != "current"] + list(cur.values())


def bulk_tables(picks):
    """Bulk schedule rows for the picked filings -> dict of lists in the same shape as the current-filing outputs."""
    def pick(suffix):
        for r in _bulk_table(suffix):
            p = picks.get(r.get("FilingID") or r.get("Filing ID"))
            if p:
                yield p, r
    t = {"owners": bulk_owner_rows(_bulk_table("IA_Schedule_A_B_20111105_20241231.csv"), picks)}
    print(f"bulk owners {len(t['owners']):,}", flush=True)
    t["custodians"] = [{"crd": p[0], "year": p[1], "filed": p[2], "custodian": r.get("5K(3)(a)", "").strip(),
                        "sec_number": r.get("5K(3)(e)", ""), "amount": _num(r.get("5K(3)(g)"))}
                       for p, r in pick("IA_Schedule_D_5K3_20111105_20241231.csv")]
    t["wrap"] = [{"crd": p[0], "year": p[1], "filed": p[2], "program": r["Wrap Fee Program"].strip(),
                  "sponsor": r["Sponsor"].strip(), "sponsor_crd": r.get("Sponsor CRD Number", "")}
                 for p, r in pick("IA_Schedule_D_5I2_20111105_20241231.csv")]
    t["offices"] = [{"crd": p[0], "year": p[1], "filed": p[2], "city": r["City"], "state": r["State"],
                     "country": r["Country"], "zip": r["Postal Code"], "employees": r.get("Employees", "")}
                    for p, r in pick("IA_Schedule_D_1F_20111105_20241231.csv")]
    t["successions"] = [{"crd": p[0], "year": p[1], "filed": p[2], "acquired_firm": r["Acquired Firm"].strip(),
                         "acquired_crd": r.get("CRD Number", "")}
                        for p, r in pick("IA_Schedule_D_4_20111105_20241231.csv")]
    funds = {}
    for p, r in pick("IA_Schedule_D_7B1_20111105_20241231.csv"):
        funds[(r["FilingID"], r["ReferenceID"])] = {
            "crd": p[0], "year": p[1], "filed": p[2], "fund": r["Fund Name"].strip(), "fund_id": r["Fund ID"],
            "fund_type": r.get("Fund Type", ""), "gav": _num(r.get("Gross Asset Value")),
            **{k: [] for k in FUND_LABELS.values()}}
    for suffix, col, k in (("7B1A23", "Name of Auditing Firm", "auditors"),
                           ("7B1A26", "Name of Administrator", "administrators"),
                           ("7B1A25", "Legal Name of Custodian", "custodians"),
                           ("7B1A24", "Name of Prime Broker", "prime_brokers"),
                           ("7B1A28", "Name of Marketer", "marketers")):
        for r in _bulk_table(f"IA_Schedule_D_{suffix}_20111105_20241231.csv"):
            f = funds.get((r["FilingID"], r["ReferenceID"]))
            v = (r.get(col) or "").strip()
            if f is not None and v and v not in f[k]:
                f[k].append(v)
    t["funds"] = list(funds.values())
    print(f"bulk funds {len(t['funds']):,}", flush=True)
    return t


def current_tables(cur_dir, filed=""):
    t = {k: [] for k in ("owners", "custodians", "funds", "wrap", "offices")}
    n = 0
    for p in sorted(Path(cur_dir).glob("*.txt.gz")):
        crd = p.name.split(".")[0]
        try:
            text = gzip.open(p, "rt", errors="replace").read()
        except (OSError, EOFError):
            continue
        n += 1
        for k, rows in parse_current(text).items():
            for r in rows:
                t[k].append({"crd": crd, "year": "current", "filed": filed, **r})
    print(f"current filings parsed: {n:,}", flush=True)
    return t, n


def build(cur_dir, out, with_bulk=True, monthly_dir=None, marked_dir=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    cur, n_cur = current_tables(cur_dir, filed=Path(cur_dir).name)
    tables = {k: [] for k in ("owners", "custodians", "funds", "wrap", "offices", "successions")}
    if with_bulk:
        picks = latest_filings(_bulk_table("IA_ADV_Base_A_20111105_20241231.csv"))
        print(f"bulk filings picked {len(picks):,}", flush=True)
        for k, rows in bulk_tables(picks).items():
            tables[k] += rows
        items = bulk_items(_bulk_table("IA_ADV_Base_A_20111105_20241231.csv"),
                           _bulk_table("IA_Schedule_D_5K1_20111105_20241231.csv"), picks)
    else:
        items = []
    monthly = latest_monthly(monthly_dir or MONTHLY_DIR)
    if monthly:
        items += monthly_items(monthly)
    import adv_state_items
    marked = Path(marked_dir) if marked_dir else adv_state_items.latest_marked()
    n_marked = 0
    if marked:
        extra = adv_state_items.state_items(marked)
        n_marked = len(extra)
        items = merge_current_items(items, extra)
    print(f"items rows {len(items):,} (current from {monthly.name if monthly else 'none'} + "
          f"{n_marked:,} marked PDFs)", flush=True)
    for k, rows in cur.items():
        tables[k] += rows
    for f in tables["funds"]:
        for k in FUND_LABELS.values():
            f[k] = _join(f[k])
    with gzip.open(PEOPLE, "rt") as fh:
        people = json.load(fh)
    with gzip.open(FIRMS, "rt") as fh:
        firms = json.load(fh)
    role_rows = roles(people, firms, cur["owners"])
    changes = owner_changes(tables["owners"])
    _write(out / "owners.csv.gz", tables["owners"],
           ["crd", "year", "filed", "schedule", "name", "kind", "title", "entity", "acquired", "code", "control",
            "owner_crd"])
    _write(out / "owner_changes.csv", changes, ["crd", "year", "change", "name", "code"])
    _write(out / "roles.csv.gz", role_rows)
    _write(out / "custodians.csv.gz", tables["custodians"], ["crd", "year", "filed", "custodian", "sec_number", "amount"])
    _write(out / "private_funds.csv.gz", tables["funds"],
           ["crd", "year", "filed", "fund", "fund_id", "fund_type", "gav", *FUND_LABELS.values()])
    _write(out / "wrap_programs.csv.gz", tables["wrap"], ["crd", "year", "filed", "program", "sponsor", "sponsor_crd"])
    _write(out / "offices.csv.gz", tables["offices"], ["crd", "year", "filed", "city", "state", "country", "zip",
                                                       "employees"])
    _write(out / "successions.csv", tables["successions"], ["crd", "year", "filed", "acquired_firm", "acquired_crd"])
    _write(out / "items.csv.gz", items, ITEM_FIELDS)
    rc = collections.Counter(r["role"] for r in role_rows)
    summary = {"built": date.today().isoformat(), "current_dir": str(cur_dir), "current_filings": n_cur,
               **{k: len(v) for k, v in tables.items()}, "items": len(items),
               "items_current": sum(r["year"] == "current" for r in items),
               "items_monthly_file": monthly.name if monthly else "", "items_marked_dir": str(marked.resolve() if marked else ""),
               "items_marked_filings": n_marked, "owner_changes": len(changes), "roles": len(role_rows),
               "roles_by_type": dict(rc), "book_owners": sum(r["book_owner"] for r in role_rows),
               "current_firms_with_owner_rows": len({r["crd"] for r in cur["owners"]})}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--current", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--no-bulk", action="store_true")
    b.add_argument("--monthly", help="folder of SEC monthly adviser files (default data/raw/sec_ria_history)")
    b.add_argument("--marked", help="folder of marked IAPD PDF text from adv_state_items.py (default: newest "
                                    "data/raw/adv_marked/<date>)")
    a = ap.parse_args(argv)
    build(a.current, a.out, not a.no_bulk, a.monthly, a.marked)


if __name__ == "__main__":
    sys.exit(main())
