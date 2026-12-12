"""Emails firms publish in their Form ADV Part 2A brochures, with the rep each one belongs to.

Pure extraction: every (firm, email) found in the firm's brochures, taken from the newest brochure that holds it.
What ships is decided in riagraph/release.py (free-mail, regulators, third parties and opt-outs are dropped there).

  .venv/bin/python scripts/brochure_emails.py build --rows data/raw/sec_brochures_current/<date>/rows.jsonl \
      --snapshot data/events/snapshot --out data/brochure_emails/<date>

Inputs: rows.jsonl from brochure_current.py (crd, brochure_id, date, firm_name, text); people.json.gz from events.py
(current reps per firm). Output: emails.csv.gz with crd, firm_name, email, kind (person = matched to a current rep
at the firm | role = info@-style | other), rep_crd, rep_name, brochure_id, brochure_date, source_url.
"""
import argparse
import csv
import gzip
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crawl_emails import extract_emails  # noqa: E402
from infer_emails import detect_pattern, name_tokens  # noqa: E402

BROCHURE_URL = "https://files.adviserinfo.sec.gov/IAPD/Content/Common/crd_iapd_Brochure.aspx?BRCHR_VRSN_ID="
ROLE_WORDS = {
    "info", "information", "contact", "contactus", "office", "admin", "hello", "support", "service", "services",
    "client", "clients", "clientservice", "clientservices", "compliance", "marketing", "sales", "team", "mail",
    "inquiry", "inquiries", "enquiries", "help", "operations", "ops", "hr", "careers", "jobs", "billing",
    "accounting", "webmaster", "noreply", "no-reply", "general", "frontdesk", "reception", "advisors", "invest",
    "investments", "investor", "investors", "ir", "wealth", "privacy", "legal", "media", "press", "events",
    "newbusiness", "investorrelations", "bd", "trading", "trade", "trades", "cco", "complaints", "questions", "feedback", "planning",
    "portfolio", "accounts", "custody", "reports", "statements", "fees", "brochure", "adv", "regulatory", "risk",
}
FIELDS = ["crd", "firm_name", "email", "kind", "rep_crd", "rep_name", "brochure_id", "brochure_date", "source_url"]


def kind_of(local):
    """'role' when the local part is a role word (info, compliance.dept, client-services); otherwise 'other'."""
    parts = [p for p in re.split(r"[._+\-0-9]+", local.lower()) if p]
    return "role" if parts and (parts[0] in ROLE_WORDS or "".join(parts) in ROLE_WORDS) else "other"


def match_rep(local, reps):
    """The one rep (crd, name) whose name fits the local part by a common email format; None if none or several."""
    hits = {(crd, name) for crd, name in reps
            if (t := name_tokens(name)) and detect_pattern(local.lower(), *t)}
    return hits.pop() if len(hits) == 1 else None


def load_reps(snapshot):
    """firm crd -> [(rep crd, name)] for current reps."""
    with gzip.open(Path(snapshot) / "people.json.gz", "rt") as fh:
        people = json.load(fh)
    by_firm = defaultdict(list)
    for crd, p in people.items():
        for firm in p.get("cur", {}):
            by_firm[firm].append((crd, p.get("name") or ""))
    return by_firm


def build(rows_path, snapshot, out_dir):
    best = {}  # (crd, email) -> brochure row (newest date, then highest brochure id)
    n = 0
    with open(rows_path) as fh:
        for line in fh:
            r = json.loads(line)
            n += 1
            for email in extract_emails(r.get("text") or ""):
                key, cur = (r["crd"], email), best.get((r["crd"], email))
                rank = (r.get("date") or "", int(r.get("brochure_id") or 0))
                if cur is None or rank > (cur.get("date") or "", int(cur.get("brochure_id") or 0)):
                    best[key] = {k: r.get(k) for k in ("crd", "brochure_id", "date", "firm_name")}
    reps = load_reps(snapshot)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    kinds = defaultdict(int)
    with gzip.open(out_dir / "emails.csv.gz", "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(FIELDS)
        for (crd, email), b in sorted(best.items()):
            local = email.split("@")[0]
            kind = kind_of(local)
            rep = match_rep(local, reps.get(crd, ())) if kind == "other" else None
            kinds["person" if rep else kind] += 1
            w.writerow([crd, b["firm_name"], email, "person" if rep else kind, rep[0] if rep else "",
                        rep[1] if rep else "", b["brochure_id"], b["date"], BROCHURE_URL + str(b["brochure_id"])])
    stats = {"brochures": n, "emails": len(best), "firms": len({c for c, _ in best}), "kinds": dict(kinds)}
    (out_dir / "summary.json").write_text(json.dumps(stats, indent=2))
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--rows", required=True, help="rows.jsonl from brochure_current.py")
    b.add_argument("--snapshot", default="data/events/snapshot", help="folder holding people.json.gz")
    b.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    print(json.dumps(build(a.rows, a.snapshot, a.out), indent=2))


if __name__ == "__main__":
    main()
