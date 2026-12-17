"""RIA deals feed (derived; no new source): who bought whom, from Form ADV ownership and advisor movements.

Inputs:
  - data/adv/<date>/owners.csv.gz, successions.csv (adv_schedules.py: Form ADV Schedules A/B by firm and year,
    Section 4 successions)
  - data/iapd/<date>/reps.jsonl.gz (iapd.py: every rep's registration spells, firm + start + end)
  - data/events/snapshot/firms.json.gz (firms registered today, names)
  - data/aum/<date>/reports.csv.gz (aum_model.py: AUM per firm per report)

Kinds of deal (one row per target and deal):
  new_control_owner  an entity (not a person) newly owns 25%+ of the firm on Schedule A between two yearly filings
  new_parent         the direct owner is unchanged but a new entity owns 25%+ of it (Schedule B): the parent was
                     bought or recapitalized (e.g. CD&R taking Focus Financial private shows at every Focus firm)
  succession         Form ADV Section 4 (2011-2024): a new registrant took over another adviser's business
  absorbed           a firm that is no longer registered, whose final advisors (most of them, 2+) joined one firm
                     (registered there from 180 days before to 90 days after it ended): the usual footprint of a
                     tuck-in acquisition (or of a team lift-out)
The acquirer is the new owner most often seen buying firms (acquirer_deals = targets where it newly appears);
names with holding-vehicle words (HOLDINGS, ACQUISITION, INTERMEDIATE ...) are passed over when another fits.
confidence: high (serial acquirer: 3+ targets, or a registered firm as buyer, or Section 4) | medium | low (the new
owner's name shares a distinctive word with the firm: often the founders' own holding company).
pe_backed: a numbered fund or LP fund vehicle is among the new owners (heuristic).
Dates are when the owner says it acquired its stake (Schedule A, MM/YYYY), else the filing date. The SEC bulk data
covers 2011-2024 yearly; `current` (the live filing) is compared with 2024, so 2025-26 deals show as adv_year=current.

  build [--adv DIR] [--date YYYY-MM-DD]
  -> data/deals/<date>/deals.csv, summary.json
"""
import argparse
import bisect
import collections
import csv
import gzip
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from firm_ids import norm_name  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BAND = {"C": "25-50%", "D": "50-75%", "E": "75%+", "F": "GP/manager"}
CODE_RANK = {"F": 1, "C": 2, "D": 3, "E": 4}
ENTITY = {"DE", "FE"}
VEHICLE = re.compile(r"\b(HOLDINGS?|HOLDCO|ACQUISITION|INTERMEDIATE|PARENT|MIDCO|TOPCO|BUYER|MERGER|AGGREGATOR|"
                     r"BLOCKER|FEEDER)\b")
PE = re.compile(r"\bFUND\b.*\b(L\.? ?P\.?|LP)\b|\bFUND [IVXL]+\b|\b(PARTNERS|CAPITAL|EQUITY) [IVXL]+\b|"
                r"\bEQUITY PARTNERS\b|\bPRIVATE EQUITY\b")
GENERIC = set("""WEALTH MANAGEMENT CAPITAL ADVISORS ADVISERS ADVISORY FINANCIAL FINANCE INVESTMENT INVESTMENTS GROUP
PARTNERS PARTNER ASSET ASSETS HOLDINGS HOLDING SERVICES PLANNING PRIVATE GLOBAL ASSOCIATES COUNSEL COUNSELORS TRUST
FUND FUNDS FAMILY OFFICE AMERICA AMERICAN NATIONAL STRATEGIES STRATEGIC SECURITIES RETIREMENT SOLUTIONS FIRST
INVESTORS MANAGERS MANAGER LLC INC CORP COMPANY THE AND OF NEW GROUP CONSULTING INTERNATIONAL""".split())
COHORT_DAYS = 120
MOVE_DAYS = 90
EARLY_DAYS = 180


def _year_key(y):
    return 9999 if y == "current" else int(y)


def _ym(acquired):
    m = re.fullmatch(r"(\d{1,2})/(\d{4})", (acquired or "").strip())
    return f"{m.group(2)}-{int(m.group(1)):02d}" if m else ""


def _words(s):
    return {w for w in norm_name(s).split() if len(w) >= 3 and w not in GENERIC}


def ownership_deals(owners, names):
    """owners: adv_owners rows; names: crd -> firm name. -> deal dicts (new_control_owner / new_parent)."""
    by = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in owners:
        by[r["crd"]][r["year"]].append(r)
    firm_by_name = collections.defaultdict(set)
    for crd, n in names.items():
        if norm_name(n):
            firm_by_name[norm_name(n)].add(crd)
    raw = []
    for crd, years in by.items():
        ys = sorted(years, key=_year_key)
        for prev, cur in zip(ys, ys[1:]):
            seen = {norm_name(r["name"]) for r in years[prev]}
            new = [r for r in years[cur] if r["kind"] in ENTITY and r["code"] in BAND
                   and (r["schedule"] == "B" or r["code"] != "F") and norm_name(r["name"]) not in seen]
            if not new:
                continue
            uniq = {}
            for r in sorted(new, key=lambda r: (r["schedule"], -CODE_RANK[r["code"]])):
                uniq.setdefault(norm_name(r["name"]), r)
            new = list(uniq.values())
            raw.append((crd, prev, cur, new, years[cur][0].get("filed", "")))
    serial = collections.Counter()
    for crd, _, _, new, _ in raw:
        for n in {norm_name(r["name"]) for r in new}:
            serial[n] += 1
    out = []
    for crd, prev, cur, new, filed in raw:
        direct = [r for r in new if r["schedule"] == "A"]
        kind = "new_control_owner" if direct else "new_parent"

        def rank(r):
            n = norm_name(r["name"])
            return (serial[n] >= 3, not VEHICLE.search(r["name"].upper()) or serial[n] < 3, serial[n],
                    r["schedule"] == "A", CODE_RANK[r["code"]])
        acq = max(new, key=rank)
        a_crd = acq.get("owner_crd") or ""
        if not a_crd:
            hit = firm_by_name.get(norm_name(acq["name"]), set()) - {crd}
            a_crd = next(iter(hit)) if len(hit) == 1 else ""
        dated = [_ym(r.get("acquired")) for r in direct] or [_ym(acq.get("acquired"))]
        dated = [d for d in dated if d]
        when = max(dated) if dated else (filed or "")[:7]
        if cur != "current" and when and when[:4] > cur:
            when = (filed or "")[:7]
        n_serial = serial[norm_name(acq["name"])]
        firm_words = _words(names.get(crd))
        owned_by_self = firm_words and any(firm_words & _words(r["name"]) for r in new)
        stale = cur != "current" and when and when[:4] < prev or cur == "current" and when and when[:4] < "2024"
        if stale:
            conf = "low"
        elif n_serial >= 3 or (a_crd and a_crd != crd):
            conf = "high"
        elif owned_by_self:
            conf = "low"
        else:
            conf = "medium"
        parts = [f"{r['name']} (Schedule {r['schedule']}, {BAND[r['code']]}"
                 + (f", since {r['acquired']}" if r.get("acquired") and r["schedule"] == "A" else "") + ")"
                 for r in new]
        out.append({"date": when, "year": when[:4], "adv_year": cur, "kind": kind, "target_crd": crd,
                    "target_name": names.get(crd, ""), "acquirer_name": acq["name"], "acquirer_crd": a_crd,
                    "acquirer_deals": n_serial, "pe_backed": "true" if any(PE.search(r["name"].upper()) for r in new)
                    else "false", "confidence": conf,
                    "evidence": f"Form ADV {cur} vs {prev}: new owners " + "; ".join(parts)
                    + ("; stake dated before the previous filing (likely disclosed late)" if stale else "")})
    return out


def succession_deals(rows, names):
    out = []
    for r in rows:
        if not r.get("acquired_crd") or r["acquired_crd"] == r["crd"]:
            continue  # same CRD: a reorganization of the firm itself
        buyer = names.get(r["crd"], "")
        out.append({"date": r["filed"], "year": r["filed"][:4], "adv_year": r["year"], "kind": "succession",
                    "target_crd": r["acquired_crd"], "target_name": r["acquired_firm"], "acquirer_name": buyer,
                    "acquirer_crd": r["crd"], "acquirer_deals": 1, "pe_backed": "false", "confidence": "high",
                    "evidence": f"Form ADV Section 4 ({r['filed']}): {buyer or 'CRD ' + r['crd']} succeeded to the "
                                f"business of {r['acquired_firm']}"})
    return out


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def absorbed_deals(reps, live, names, min_reps=2, min_share=0.5):
    """Firms no longer registered whose final advisors mostly joined one firm (registered there from EARLY_DAYS before
    to MOVE_DAYS after leaving)."""
    spells = collections.defaultdict(list)  # firm -> [(rep, start, end)]
    nxt = {}  # (rep, firm, end) -> (next firm, start)
    for r in reps:
        ss = sorted((s for s in r["spells"] if s[1]), key=lambda s: s[1])
        for f, start, end in ss:
            spells[f].append((r["crd"], start, end))
            if end:
                # acquirers often register the advisors weeks or months before the old registration ends
                after = [s for s in ss if s[0] != f and -EARLY_DAYS <= _days(end, s[1]) <= MOVE_DAYS
                         and (s[2] is None or s[2] > end)]
                if after:
                    s = min(after, key=lambda s: abs(_days(end, s[1])))
                    nxt[(r["crd"], f, end)] = (s[0], s[1])
    out = []
    for f, ss in spells.items():
        if f in live or any(e is None for _, _, e in ss):
            continue
        last = max(e for _, _, e in ss)
        cohort = {(rep, e) for rep, _, e in ss if _days(e, last) <= COHORT_DAYS}
        dest = collections.Counter()
        for rep, e in cohort:
            if (rep, f, e) in nxt:
                dest[nxt[(rep, f, e)][0]] += 1
        if not dest:
            continue
        to, n = dest.most_common(1)[0]
        if n < min_reps or n / len(cohort) < min_share:
            continue
        same = _words(names.get(f)) & _words(names.get(to))
        out.append({"date": last, "year": last[:4], "adv_year": "", "kind": "absorbed", "target_crd": f,
                    "target_name": names.get(f, ""), "acquirer_name": names.get(to, ""), "acquirer_crd": to,
                    "acquirer_deals": 0, "pe_backed": "false", "confidence": "low" if same else "medium",
                    "evidence": f"Registration ended {last}; {n} of its last {len(cohort)} advisors joined "
                                f"{names.get(to) or 'CRD ' + to} around then"})
    absorbed = collections.Counter(d["acquirer_crd"] for d in out)
    for d in out:
        d["acquirer_deals"] = absorbed[d["acquirer_crd"]]
        if absorbed[d["acquirer_crd"]] >= 3 and d["confidence"] == "medium":
            d["confidence"] = "high"
    return out


def add_aum(deals, aum_rows):
    """target_aum_m: the target's last reported AUM before the deal month (else its first one after)."""
    hist = collections.defaultdict(list)
    for r in aum_rows:
        if r.get("aum_m") not in (None, "") and r.get("as_of"):
            hist[r["crd"]].append((r["as_of"], float(r["aum_m"])))
    for h in hist.values():
        h.sort()
    for d in deals:
        h = hist.get(d["target_crd"])
        if not h:
            d["target_aum_m"], d["aum_as_of"] = "", ""
            continue
        i = bisect.bisect_left([a for a, _ in h], (d.get("date") or "")[:7])
        pick = h[i - 1] if i > 0 else h[0]
        d["target_aum_m"], d["aum_as_of"] = pick[1], pick[0]
    return deals


FIELDS = ["date", "year", "kind", "target_crd", "target_name", "target_aum_m", "aum_as_of", "acquirer_name",
          "acquirer_crd", "acquirer_deals", "pe_backed", "confidence", "adv_year", "evidence"]


def _csv_rows(path):
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def build(adv_dir, reps_path, firms_json, aum_path, out_root, run_date=None, log=print):
    out = Path(out_root) / (run_date or date.today().isoformat())
    out.mkdir(parents=True, exist_ok=True)
    with gzip.open(firms_json, "rt") as fh:
        firms = json.load(fh)
    aum = _csv_rows(aum_path) if aum_path and Path(aum_path).exists() else []
    names = {}
    for r in sorted(aum, key=lambda r: r.get("as_of") or ""):
        if r.get("name"):
            names[r["crd"]] = r["name"]
    names.update({crd: f["name"] for crd, f in firms.items() if f.get("name")})
    owners = _csv_rows(Path(adv_dir) / "owners.csv.gz")
    deals = ownership_deals(owners, names)
    succ = Path(adv_dir) / "successions.csv"
    deals += succession_deals(_csv_rows(succ), names) if succ.exists() else []
    if reps_path and Path(reps_path).exists():
        with gzip.open(reps_path, "rt") as fh:
            reps = [json.loads(line) for line in fh]
        deals += absorbed_deals(reps, set(firms), names)
    add_aum(deals, aum)
    deals.sort(key=lambda d: (d["date"], d["target_crd"]), reverse=True)
    with open(out / "deals.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(deals)
    summary = {"adv": str(adv_dir), "reps": str(reps_path), "deals": len(deals),
               "by_kind": collections.Counter(d["kind"] for d in deals),
               "by_confidence": collections.Counter(d["confidence"] for d in deals)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    log(json.dumps(summary))
    return out


def _newest(pattern):
    c = sorted(p for p in (ROOT / "data").glob(pattern))
    return c[-1] if c else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--adv", help="adv_schedules.py output folder (default: newest data/adv/<date>)")
    b.add_argument("--date")
    b.add_argument("--out", default=str(ROOT / "data" / "deals"))
    a = ap.parse_args(argv)
    adv = Path(a.adv) if a.adv else (_newest("adv/20*/owners.csv.gz") or Path(".")).parent
    build(adv, _newest("iapd/20*/reps.jsonl.gz"), ROOT / "data" / "events" / "snapshot" / "firms.json.gz",
          _newest("aum/20*/reports.csv.gz"), a.out, a.date)


if __name__ == "__main__":
    main()
