"""Lead enrichment from public data only: rep -> work email (prototype).

Path: firm website from its current Form ADV (Item 1.I) -> crawl the site (crawl_emails.py) -> learn the firm's email
format from emails that match its own IAPD reps (or team-page people) -> found email, or a guess from the format.
Optional: score the results against a CSV of known emails you already hold (columns crd, email).

  sample  --n 500 [--seed 42] --adv data/raw/adv_current/<date> --roles data/adv/<date>/roles.csv.gz --out DIR
          -> DIR/targets.csv (for crawl_emails.py --targets) and DIR/reps.csv
  crawl:  .venv/bin/python scripts/crawl_emails.py --targets DIR/targets.csv --out DIR/crawl
  build   --dir DIR [--truth known.csv]  -> DIR/results.csv, DIR/summary.json
  verify  --dir DIR [--limit 300]  -> MillionVerifier single checks (1 credit each, needs MILLIONVERIFIER_API_KEY)
  probe   --dir DIR [--limit 150]  -> for reps with nothing: try flast/first/first.last, keep the one MV says ok
"""
import argparse
import collections
import csv
import gzip
import json
import os
import random
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crawl_emails import FREE_PROVIDERS, GENERIC_LOCALS, domain_of  # noqa: E402
from infer_emails import detect_pattern, name_tokens, render  # noqa: E402

WEB_RE = re.compile(r"Publicly Available Social Media Platform:\s+(\S+)")
SOCIAL = ("linkedin.", "facebook.", "twitter.", "x.com", "instagram.", "youtube.", "tiktok.", "vimeo.")
MIN_SHARE = 0.5
MAX_REPS = 50


def adv_website(text):
    for m in WEB_RE.finditer(text):
        url = m.group(1).lower()
        if not any(s in url for s in SOCIAL):
            return url
    return None


def _on_domain(edom, site):
    return edom == site or edom.endswith("." + site) or site.endswith("." + edom)


def enrich_firm(site, reps, emails, people=()):
    """reps: [{crd, name}]; emails: crawled addresses; people: [{name, email}] from team pages."""
    emails = {e.lower() for e in emails}
    own = {e for e in emails if not e.split("@")[0].startswith(GENERIC_LOCALS)
           and e.split("@")[1] not in FREE_PROVIDERS and _on_domain(e.split("@")[1], site)}
    toks = {r["crd"]: name_tokens(r["name"]) for r in reps}
    found, patterns, edoms = {}, collections.Counter(), collections.Counter()
    for e in own:
        local, edom = e.split("@")
        for crd, t in toks.items():
            if t and (p := detect_pattern(local, *t)):
                found[crd] = e
                patterns[p] += 1
                edoms[edom] += 1
    for p in people:
        e = (p.get("email") or "").lower()
        t = name_tokens(p.get("name", ""))
        if e in own and t and e not in found.values() and (pat := detect_pattern(e.split("@")[0], *t)):
            patterns[pat] += 1
            edoms[e.split("@")[1]] += 1
    pattern, n = patterns.most_common(1)[0] if patterns else (None, 0)
    ok = pattern and n / sum(patterns.values()) >= MIN_SHARE
    out = []
    for r in reps:
        t = toks[r["crd"]]
        if r["crd"] in found:
            row = {"email": found[r["crd"]], "method": "found"}
        elif ok and t:
            row = {"email": f"{render(pattern, *t)}@{edoms.most_common(1)[0][0]}", "method": "pattern"}
        else:
            row = {"email": "", "method": "none"}
        out.append({"crd": r["crd"], **row, "pattern": pattern or "", "evidence": n})
    return out


PROBE_PATTERNS = ("flast", "first", "first.last")  # the most common work-email formats at small RIAs


def candidates(name, domain):
    t = name_tokens(name)
    return [f"{render(p, *t)}@{domain}" for p in PROBE_PATTERNS] if t else []


def pick_verified(checks):
    """checks: {email: MillionVerifier result} -> (email, status). One 'ok' wins; catch-all domains can't be told."""
    ok = [e for e, r in checks.items() if r == "ok"]
    if len(ok) == 1:
        return ok[0], "ok"
    if len(ok) > 1:
        return "", "ambiguous"
    if any(r == "catch_all" for r in checks.values()):
        return "", "catch_all"
    return "", "invalid" if all(r == "invalid" for r in checks.values()) else "unknown"


def mv_check(email):
    url = "https://api.millionverifier.com/api/v3/?" + urllib.parse.urlencode(
        {"api": os.environ["MILLIONVERIFIER_API_KEY"], "email": email, "timeout": 20})
    return json.load(urllib.request.urlopen(url, timeout=40)).get("result", "")


def probe(d, limit, seed=2):
    """Guess + verify for reps the crawl gave nothing for (method none, site crawled ok). Resumable."""
    d = Path(d)
    rows = [r for r in _csv(d / "results.csv") if r["method"] == "none" and r["crawl"] == "ok"]
    random.Random(seed).shuffle(rows)
    out_path = d / "probe.csv"
    done = {r["crd"] for r in _csv(out_path)} if out_path.exists() else set()
    catch_all = {r["domain"] for r in _csv(out_path) if r["status"] == "catch_all"} if out_path.exists() else set()
    new = not out_path.exists()
    with open(out_path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["crd", "name", "domain", "email", "status", "checks", "credits"])
        if new:
            w.writeheader()
        for r in rows[:limit]:
            if r["crd"] in done:
                continue
            checks = {}
            if r["domain"] not in catch_all:
                for e in candidates(r["name"], r["domain"]):
                    checks[e] = mv_check(e)
                    if checks[e] == "catch_all":
                        catch_all.add(r["domain"])
                        break
            email, status = pick_verified(checks) if checks else ("", "catch_all" if r["domain"] in catch_all
                                                                     else "no_name")
            w.writerow({"crd": r["crd"], "name": r["name"], "domain": r["domain"], "email": email, "status": status,
                        "checks": json.dumps(checks), "credits": len(checks)})
            fh.flush()
    res = _csv(out_path)
    print(json.dumps({"reps": len(res), "status": dict(collections.Counter(r["status"] for r in res)),
                      "credits": sum(int(r["credits"]) for r in res)}, indent=2))


def score(results, truth):
    by = collections.defaultdict(lambda: {"n": 0, "compared": 0, "agree": 0})
    s = {"reps": len(results), "with_email": 0, "with_truth": sum(1 for r in results if r["crd"] in truth),
         "compared": 0, "agree": 0}
    for r in results:
        b = by[r["method"]]
        b["n"] += 1
        if not r["email"]:
            continue
        s["with_email"] += 1
        if r["crd"] in truth:
            hit = r["email"].lower() in truth[r["crd"]]
            s["compared"] += 1
            s["agree"] += hit
            b["compared"] += 1
            b["agree"] += hit
    s["by_method"] = dict(by)
    return s


def _csv(path):
    op = gzip.open if str(path).endswith(".gz") else open
    with op(path, "rt", newline="") as fh:
        return list(csv.DictReader(fh))


def _write(path, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def sample(n, seed, adv_dir, roles_path, out):
    reps_at = collections.defaultdict(list)
    for r in _csv(roles_path):
        reps_at[r["firm_crd"]].append(r)
    pool = []
    for f in sorted(reps_at):
        p = Path(adv_dir) / f"{f}.txt.gz"
        if len(reps_at[f]) > MAX_REPS or not p.exists():
            continue
        pool.append(f)
    random.Random(seed).shuffle(pool)
    targets, reps = [], []
    for f in pool:
        url = adv_website(gzip.open(Path(adv_dir) / f"{f}.txt.gz", "rt").read())
        if not url:
            continue
        url = url if url.startswith("http") else "https://" + url
        dom = domain_of(url)
        if not dom or any(t["domain"] == dom for t in targets):
            continue
        targets.append({"domain": dom, "url": url, "entity_type": "firm", "entity_id": f,
                        "entity_name": reps_at[f][0]["firm_name"]})
        reps += [{"crd": r["crd"], "name": r["name"], "role": r["role"], "firm_crd": f, "domain": dom}
                 for r in reps_at[f]]
        if len(targets) == n:
            break
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "targets.csv", targets)
    _write(out / "reps.csv", reps)
    print(f"{len(targets)} firms, {len(reps)} reps ({len(pool):,} firms in pool) -> {out}")


def load_truth(path):
    truth = collections.defaultdict(set)
    for r in _csv(path):
        if r.get("crd") and r.get("email"):
            truth[r["crd"]].add(r["email"].lower())
    return truth


def build(d, truth=None):
    d = Path(d)
    reps = _csv(d / "reps.csv")
    emails, people = collections.defaultdict(set), collections.defaultdict(list)
    for r in _csv(d / "crawl" / "emails.csv"):
        emails[r["domain"]].add(r["email"])
    for r in _csv(d / "crawl" / "people.csv"):
        if r["email"]:
            people[r["domain"]].append(r)
    crawled = {r["domain"]: r["status"] for r in _csv(d / "crawl" / "crawl_log.csv")}
    by_dom = collections.defaultdict(list)
    for r in reps:
        by_dom[r["domain"]].append(r)
    results = []
    for dom, rs in by_dom.items():
        for r, e in zip(rs, enrich_firm(dom, rs, emails[dom], people[dom])):
            results.append({**r, **e, "crawl": crawled.get(dom, "not_crawled")})
    _write(d / "results.csv", results)
    firms = collections.defaultdict(set)
    for r in results:
        firms[r["method"]].add(r["domain"])
    summary = {"firms": len(by_dom), "crawl_status": dict(collections.Counter(crawled.values())),
               "firms_with_any_email": len(firms["found"] | firms["pattern"]),
               "methods": dict(collections.Counter(r["method"] for r in results))}
    if truth:
        summary["vs_truth"] = score(results, load_truth(truth))
    (d / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


def verify(d, limit, seed=1):
    d = Path(d)
    rows = [r for r in _csv(d / "results.csv") if r["email"]]
    random.Random(seed).shuffle(rows)
    out_path = d / "verify.csv"
    done = {r["email"] for r in _csv(out_path)} if out_path.exists() else set()
    new = not out_path.exists()
    with open(out_path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["crd", "email", "method", "result", "subresult"])
        if new:
            w.writeheader()
        for r in rows[:limit]:
            if r["email"] in done:
                continue
            w.writerow({"crd": r["crd"], "email": r["email"], "method": r["method"], "result": mv_check(r["email"]),
                        "subresult": ""})
            fh.flush()
    res = _csv(out_path)
    tab = collections.Counter((r["method"], r["result"]) for r in res)
    print(json.dumps({f"{m}:{x}": n for (m, x), n in sorted(tab.items())}, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--n", type=int, default=500)
    s.add_argument("--seed", type=int, default=42)
    s.add_argument("--adv", required=True)
    s.add_argument("--roles", required=True)
    s.add_argument("--out", required=True)
    b = sub.add_parser("build")
    b.add_argument("--dir", required=True)
    b.add_argument("--truth", help="CSV with crd,email you already hold, to score against")
    v = sub.add_parser("verify")
    v.add_argument("--dir", required=True)
    v.add_argument("--limit", type=int, default=300)
    pr = sub.add_parser("probe")
    pr.add_argument("--dir", required=True)
    pr.add_argument("--limit", type=int, default=150)
    a = ap.parse_args(argv)
    if a.cmd == "sample":
        sample(a.n, a.seed, a.adv, a.roles, a.out)
    elif a.cmd == "build":
        build(a.dir, a.truth)
    elif a.cmd == "probe":
        probe(a.dir, a.limit)
    else:
        verify(a.dir, a.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
