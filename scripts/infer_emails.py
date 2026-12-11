"""Guess emails for team-page people who have none, from each firm's own email format.

Evidence: people.csv rows the crawler already matched to an email (e.g. Jane Doe -> jane.doe@acme.com).
The majority format per domain is applied to that domain's other people.

Writes data/enriched/<date>/guessed_emails.csv. Guesses are unverified: run them through the bounce checker.

Usage: .venv/bin/python scripts/infer_emails.py [--enriched data/enriched/2026-10-16]
"""
import argparse
import csv
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PATTERNS = {
    "first.last": lambda f, s: f"{f}.{s}",
    "first_last": lambda f, s: f"{f}_{s}",
    "firstlast": lambda f, s: f"{f}{s}",
    "flast": lambda f, s: f"{f[0]}{s}",
    "f.last": lambda f, s: f"{f[0]}.{s}",
    "firstl": lambda f, s: f"{f}{s[0]}",
    "first.l": lambda f, s: f"{f}.{s[0]}",
    "lastf": lambda f, s: f"{s}{f[0]}",
    "last.first": lambda f, s: f"{s}.{f}",
    "first": lambda f, s: f,
    "last": lambda f, s: s,
}
SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "esq"}
MIN_SHARE = 0.5  # majority format must explain at least half the evidence


def name_tokens(name):
    """'Jane A. Doe, Jr.' -> ('jane', 'doe'); None if no usable first + last."""
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    name = re.sub(r"\"[^\"]*\"|\([^)]*\)", " ", name.split(",")[0])
    tokens = []
    for t in name.split():
        t = re.sub(r"[^a-z]", "", t.lower())
        if len(t) > 1 and t not in SUFFIXES:
            tokens.append(t)
    return (tokens[0], tokens[-1]) if len(tokens) >= 2 else None


def render(pattern, first, last):
    return PATTERNS[pattern](first, last)


def detect_pattern(local, first, last):
    return next((p for p in PATTERNS if render(p, first, last) == local), None)


def learn_patterns(people):
    counts = defaultdict(Counter)
    email_domains = defaultdict(Counter)
    seen = Counter()
    for p in people:
        if not p.get("email"):
            continue
        toks = name_tokens(p["name"])
        if not toks:
            continue
        local, _, edom = p["email"].partition("@")
        pattern = detect_pattern(local, *toks)
        if pattern:
            seen[p["domain"]] += 1
            counts[p["domain"]][pattern] += 1
            email_domains[p["domain"]][edom] += 1
    learned = {}
    for dom, c in counts.items():
        pattern, n = c.most_common(1)[0]
        learned[dom] = {"pattern": pattern, "email_domain": email_domains[dom].most_common(1)[0][0],
                        "evidence": n, "seen": seen[dom]}
    return learned


def confidence(lp):
    share = lp["evidence"] / lp["seen"]
    if lp["evidence"] >= 3 and share >= 0.8:
        return "high"
    if lp["evidence"] >= 2 and share >= 0.6:
        return "medium"
    return "low"


def load_first_names(clean_dir, min_count=3):
    """Real first names, from ~900k licensed agents and advisors; filters out 'Frequently Asked Questions'."""
    counts = Counter()
    for name in ("agents.csv", "advisors.csv"):
        with open(Path(clean_dir) / name, newline="") as f:
            for r in csv.DictReader(f):
                counts[re.sub(r"[^a-z]", "", (r.get("first") or "").lower())] += 1
    return {n for n, c in counts.items() if c >= min_count and len(n) > 1}


def guess_emails(people, learned, first_names=None):
    out, done = [], set()
    for p in people:
        lp = learned.get(p["domain"])
        toks = name_tokens(p["name"])
        if p.get("email") or not lp or not toks or lp["evidence"] / lp["seen"] < MIN_SHARE:
            continue
        if first_names is not None and toks[0] not in first_names:
            continue
        email = f"{render(lp['pattern'], *toks)}@{lp['email_domain']}"
        if email in done:
            continue
        done.add(email)
        out.append({**{k: p.get(k, "") for k in ("domain", "name", "credentials", "title", "role")},
                    "guessed_email": email, "pattern": lp["pattern"], "evidence": lp["evidence"],
                    "evidence_seen": lp["seen"], "confidence": confidence(lp),
                    **{k: p.get(k, "") for k in ("source_url", "entity_type", "entity_id", "entity_name")}})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--enriched", help="enriched folder (default: newest data/enriched/<date>)")
    ap.add_argument("--clean", help="clean folder for the first-name list (default: data/clean/<enriched date>)")
    args = ap.parse_args()
    folder = Path(args.enriched) if args.enriched else sorted((ROOT / "data" / "enriched").iterdir())[-1]
    clean = Path(args.clean) if args.clean else ROOT / "data" / "clean" / folder.name

    with open(folder / "people.csv", newline="") as f:
        people = list({(r["domain"], r["name"].lower()): r for r in csv.DictReader(f)}.values())
    learned = learn_patterns(people)
    first_names = load_first_names(clean)
    guesses = guess_emails(people, learned, first_names)
    with open(folder / "guessed_emails.csv", "w", newline="") as f:
        if guesses:
            w = csv.DictWriter(f, fieldnames=list(guesses[0]))
            w.writeheader()
            w.writerows(guesses)

    conf = Counter(g["confidence"] for g in guesses)
    print(f"people without email: {sum(1 for p in people if not p['email']):,}")
    print(f"domains with a learned format: {len(learned):,}")
    print(f"guessed emails: {len(guesses):,} (high {conf['high']:,}, medium {conf['medium']:,}, low {conf['low']:,})")
    print("by role:", Counter(g["role"] for g in guesses).most_common())
    print("formats:", Counter(lp["pattern"] for lp in learned.values()).most_common(6))
    return 0


if __name__ == "__main__":
    sys.exit(main())
