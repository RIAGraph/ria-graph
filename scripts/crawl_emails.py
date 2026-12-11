"""Crawl firm and IMO websites for emails, LinkedIn links, and team-page people.

Targets: firms.csv websites + agencies.csv (imo_tier likely/possible) websites derived from their
email domain. Per domain: homepage + up to 5 contact/about/team pages, robots.txt respected.

Writes data/enriched/<date>/ (append-only, resumable; re-run to continue):
  emails.csv     domain, email, type (generic/personal), on_domain, source_url, entity_*
  people.csv     domain, name, credentials, title, role, email, source_url, entity_*
  linkedin.csv   domain, linkedin_url, entity_*
  crawl_log.csv  one row per domain: status, pages, counts
  pages/<domain>.txt  text of the contact/team pages (for a later AI extraction pass)

Usage:
  .venv/bin/python scripts/crawl_emails.py [--clean data/clean/2026-10-16] [--limit 200] [--workers 40]
  .venv/bin/python scripts/crawl_emails.py --stealth      # retry blocked domains in a real browser
"""
import argparse
import asyncio
import csv
import html as htmllib
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse, urldefrag

ROOT = Path(__file__).resolve().parents[1]

# Every quantifier is bounded: unbounded \s* / + on huge pages (330k-char whitespace runs) is quadratic
# and froze the whole crawl for hours.
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}")
CF_RE = re.compile(r'data-cfemail="([0-9a-fA-F]{4,512})"')
AT_RE = re.compile(r"[ \t]{0,3}[\[\(\{][ \t]{0,3}at[ \t]{0,3}[\]\)\}][ \t]{0,3}", re.I)
DOT_RE = re.compile(r"[ \t]{0,3}[\[\(\{][ \t]{0,3}dot[ \t]{0,3}[\]\)\}][ \t]{0,3}", re.I)
MAX_PAGE_CHARS = 3_000_000
JUNK_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js", "ico", "bmp", "tif", "tiff", "mp4", "pdf"}
JUNK_DOMAINS = ("example.com", "sentry.io", "wixpress.com", "sentry-next.wixpress.com", "domain.com", "email.com",
                "yourdomain.com", "yoursite.com", "test.com", "sentry.wixpress.com", "godaddy.com", "squarespace.com")
FREE_PROVIDERS = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "me.com", "mac.com", "msn.com",
    "live.com", "comcast.net", "att.net", "sbcglobal.net", "verizon.net", "bellsouth.net", "cox.net", "charter.net",
    "earthlink.net", "protonmail.com", "proton.me", "ymail.com", "gmx.com", "mail.com", "rocketmail.com",
    "optonline.net", "frontier.com", "windstream.net", "centurylink.net", "q.com", "juno.com", "netzero.net",
}
GENERIC_LOCALS = (
    "info", "contact", "office", "admin", "hello", "support", "service", "client", "compliance", "marketing", "sales",
    "team", "mail", "inquir", "enquir", "help", "operations", "ops", "licensing", "contracting", "hr", "career",
    "jobs", "billing", "accounting", "webmaster", "noreply", "no-reply", "general", "frontdesk", "reception",
    "advisors", "invest", "wealth", "privacy", "legal", "media", "press", "events", "newbusiness", "new.business",
)
LINK_WEIGHTS = [("contact", 10), ("team", 8), ("staff", 8), ("people", 8), ("leadership", 7), ("advisor", 6),
                ("professionals", 6), ("meet", 6), ("bio", 5), ("about", 5), ("who-we-are", 5), ("agents", 5),
                ("recruit", 5), ("join", 4), ("careers", 3), ("locations", 3), ("offices", 3)]
SKIP_EXT = re.compile(r"\.(pdf|jpe?g|png|gif|svg|zip|docx?|xlsx?|mp4|mp3)$", re.I)
LINKEDIN_RE = re.compile(r"linkedin\.com/(in|company)/([^/?#\s\"']+)", re.I)

NAME_TOKEN_RE = re.compile(r"^(?:[A-Z]\.|[A-Z][A-Za-z'’\-]*\.?)$")
CRED_RE = re.compile(r"^(?:[A-Z][A-Za-z]{1,5}[®™]?|[A-Z]{2,6}[®™]?)$")
NAME_STOPWORDS = {
    "our", "services", "service", "contact", "us", "team", "wealth", "management", "planning", "retirement",
    "financial", "group", "llc", "inc", "about", "home", "meet", "the", "and", "of", "for", "insurance",
    "investment", "investments", "advisors", "advisor", "partners", "client", "clients", "news", "blog", "menu",
    "login", "today", "free", "consultation", "learn", "more", "read", "privacy", "policy", "terms", "resources",
    "careers", "leadership", "staff", "office", "offices", "estate", "tax", "solutions", "capital", "strategies",
    "who", "we", "are", "why", "how", "what", "your", "my", "a", "to", "in", "on", "at", "with", "schedule", "call",
    "now", "get", "started", "view", "all", "bio", "full", "profile", "location", "locations", "phone", "email",
    "fax", "address", "events", "podcast", "videos", "faq", "faqs", "income", "annuities", "life", "health",
    "medicare", "security", "social", "college", "business", "family", "office", "portal", "account", "access",
}
TITLE_RE = re.compile(
    r"advisor|adviser|planner|president|ceo|cfo|coo|cmo|cco|founder|owner|partner|principal|director|manager|"
    r"\bvp\b|vice president|officer|recruit|marketing|associate|analyst|agent|consultant|specialist|coordinator|"
    r"assistant|administrator|chief|head of|executive|wholesaler|producer|broker|representative|counsel|"
    r"paraplanner|operations|development|chairman|chair\b|lead\b|strategist|trader|portfolio|controller",
    re.I)
ROLE_RULES = [
    ("recruiter", re.compile(r"recruit|talent|business development|advisor (growth|transitions?)|transition", re.I)),
    ("compliance", re.compile(r"complian|\bcco\b|legal|counsel|risk", re.I)),
    ("marketing", re.compile(r"marketing|\bcmo\b|brand|communications|digital|social media|events", re.I)),
    ("leadership", re.compile(r"founder|owner|president|\bceo\b|\bcoo\b|\bcfo\b|chief|principal|managing "
                              r"(partner|director)|partner|chair|executive director|head of", re.I)),
    ("advisor", re.compile(r"advisor|adviser|planner|wealth|portfolio|agent|producer|broker|representative|"
                           r"wholesaler", re.I)),
    ("operations", re.compile(r"operations|service|associate|assistant|administrator|coordinator|manager|"
                              r"analyst|paraplanner|specialist", re.I)),
]


# ---------- pure helpers ----------

def domain_of(url):
    host = urlparse(url if "://" in url else "http://" + url).netloc.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _decode_cf(hexstr):
    key = int(hexstr[:2], 16)
    return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))


def extract_emails(page_html):
    text = htmllib.unescape((page_html or "")[:MAX_PAGE_CHARS])
    found = {_decode_cf(h) for h in CF_RE.findall(text)}
    text = DOT_RE.sub(".", AT_RE.sub("@", text))
    found |= set(EMAIL_RE.findall(text))
    out = set()
    for e in found:
        e = e.lower().strip(".")
        local, _, dom = e.partition("@")
        if not local or not dom or len(local) > 64 or dom.rsplit(".", 1)[-1] in JUNK_TLDS:
            continue
        if any(dom == j or dom.endswith("." + j) for j in JUNK_DOMAINS):
            continue
        if re.fullmatch(r"[0-9a-f]{16,}", local):  # tracking ids
            continue
        out.add(e)
    return out


def classify_email(email, site_domain):
    local, _, dom = email.partition("@")
    site = domain_of(site_domain)
    kind = "generic" if local.startswith(GENERIC_LOCALS) else "personal"
    return kind, dom == site or dom.endswith("." + site)


def pick_contact_links(base_url, hrefs, limit=5):
    site = domain_of(base_url)
    scored = {}
    for h in hrefs:
        if not h or h.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urldefrag(urljoin(base_url, h))[0]
        u = urlparse(url)
        if u.scheme not in ("http", "https") or domain_of(url) != site or SKIP_EXT.search(u.path):
            continue
        path = u.path.lower().rstrip("/")
        if not path or path.count("/") > 3:
            continue
        score = max((w for k, w in LINK_WEIGHTS if k in path), default=0)
        if score and url.rstrip("/") != base_url.rstrip("/"):
            scored[url] = max(score, scored.get(url, 0))
    ranked = sorted(scored, key=lambda x: (-scored[x], len(x)))
    return ranked[:limit]


def linkedin_links(hrefs):
    out = set()
    for h in hrefs:
        m = LINKEDIN_RE.search(h or "")
        if m:
            out.add(f"https://www.linkedin.com/{m.group(1).lower()}/{m.group(2).rstrip('/')}")
    return out


def website_from_email(email):
    dom = (email or "").strip().lower().partition("@")[2]
    return "" if not dom or dom in FREE_PROVIDERS else f"http://{dom}"


def _split_credentials(line):
    """'Jane A. Doe, CFP®, ChFC' -> ('Jane A. Doe', 'CFP®, ChFC')."""
    parts = [p.strip() for p in line.split(",")]
    name, creds = parts[0], [p for p in parts[1:] if p]
    if creds and not all(CRED_RE.match(c) for c in creds):
        return line.strip(), ""
    return name, ", ".join(creds)


def is_person_name(line):
    line = (line or "").strip()
    if not line or len(line) > 45 or "@" in line or any(ch.isdigit() for ch in line):
        return False
    name, _ = _split_credentials(line)
    tokens = name.split()
    if not 2 <= len(tokens) <= 4:
        return False
    if any(len(t.strip(".")) > 1 and t.lower().strip(".") in NAME_STOPWORDS for t in tokens):
        return False
    if TITLE_RE.search(name):  # "Marketing Coordinator" is a title, not a person
        return False
    return all(NAME_TOKEN_RE.match(t) for t in tokens) and sum(len(t.strip(".")) > 1 for t in tokens) >= 2


def role_category(title):
    for role, rx in ROLE_RULES:
        if rx.search(title or ""):
            return role
    return "other"


def _is_title(line):
    return bool(line) and len(line) <= 90 and "@" not in line and bool(TITLE_RE.search(line)) \
        and not is_person_name(line)


def extract_people(text):
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    people, seen, i = [], set(), 0
    while i < len(lines):
        if is_person_name(lines[i]):
            title = next((lines[j] for j in range(i + 1, min(i + 3, len(lines))) if _is_title(lines[j])), "")
            if title:
                name, creds = _split_credentials(lines[i])
                if name.lower() not in seen:
                    seen.add(name.lower())
                    people.append({"name": name, "credentials": creds, "title": title,
                                   "role": role_category(title)})
                i += 2
                continue
        i += 1
    return people


def match_email(name, emails):
    tokens = [re.sub(r"[^a-z]", "", t.lower()) for t in name.split()]
    tokens = [t for t in tokens if len(t) > 1]
    if len(tokens) < 2:
        return ""
    first, last = tokens[0], tokens[-1]
    patterns = [f"{first}.{last}", f"{first}_{last}", f"{first}{last}", f"{first[0]}{last}", f"{first[0]}.{last}",
                f"{first}{last[0]}", f"{first}.{last[0]}", f"{last}{first[0]}", f"{last}.{first}", first, last]
    by_local = {e.partition("@")[0]: e for e in emails if not e.partition("@")[0].startswith(GENERIC_LOCALS)}
    return next((by_local[p] for p in patterns if p in by_local), "")


def build_targets(clean_dir):
    clean_dir = Path(clean_dir)
    targets, seen = [], set()

    def add(url, etype, eid, ename):
        dom = domain_of(url) if url else ""
        if dom and dom not in seen:
            seen.add(dom)
            targets.append({"domain": dom, "url": url, "entity_type": etype, "entity_id": eid, "entity_name": ename})

    with open(clean_dir / "firms.csv", newline="") as f:
        for r in csv.DictReader(f):
            add(r["website"], "firm", r["crd"], r["name"])
    with open(clean_dir / "agencies.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r["imo_tier"] in ("likely", "possible"):
                add(website_from_email(r["email"]), "agency", r["npn"], r["name"])
    return targets


def load_targets_csv(path):
    """Custom target list (domain,url,entity_type,entity_id,entity_name), e.g. recruiting firms."""
    targets, seen = [], set()
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            dom = domain_of(r["url"] or r["domain"])
            if dom and dom not in seen:
                seen.add(dom)
                targets.append({"domain": dom, "url": r["url"] or f"https://{dom}", "entity_type": r["entity_type"],
                                "entity_id": r["entity_id"], "entity_name": r["entity_name"]})
    return targets


# ---------- crawling ----------

class Sink:
    """Append-only CSV writers so an interrupted crawl can resume."""
    COLS = {
        "emails": ["domain", "email", "type", "on_domain", "source_url", "entity_type", "entity_id", "entity_name"],
        "people": ["domain", "name", "credentials", "title", "role", "email", "source_url", "entity_type",
                   "entity_id", "entity_name"],
        "linkedin": ["domain", "linkedin_url", "entity_type", "entity_id", "entity_name"],
        "crawl_log": ["domain", "status", "final_url", "pages", "emails", "people", "linkedin", "fetcher"],
    }

    def __init__(self, out):
        self.out = out
        (out / "pages").mkdir(parents=True, exist_ok=True)
        self.files, self.writers = {}, {}
        for name, cols in self.COLS.items():
            path = out / f"{name}.csv"
            new = not path.exists()
            self.files[name] = open(path, "a", newline="")
            self.writers[name] = csv.DictWriter(self.files[name], fieldnames=cols)
            if new:
                self.writers[name].writeheader()

    def write(self, name, row):
        self.writers[name].writerow(row)

    def flush(self):
        for f in self.files.values():
            f.flush()


def done_domains(out):
    path = out / "crawl_log.csv"
    if not path.exists():
        return set()
    with open(path, newline="") as f:
        return {r["domain"] for r in csv.DictReader(f)}


async def _get(url, stealth):
    from scrapling.fetchers import AsyncFetcher, StealthyFetcher
    if stealth:
        return await StealthyFetcher.async_fetch(url, headless=True, network_idle=True, timeout=30000)
    return await AsyncFetcher.get(url, timeout=15, retries=1, stealthy_headers=True, follow_redirects=True,
                                  verify=False)


async def _robots(base, stealth):
    from protego import Protego
    try:
        r = await _get(urljoin(base, "/robots.txt"), stealth=False)
        if r.status == 200 and "html" not in (r.headers.get("content-type") or "").lower():
            return Protego.parse(r.body.decode("utf-8", "replace") if isinstance(r.body, bytes) else str(r.body))
    except Exception:
        pass
    return None


def _status(r):
    if r.status in (401, 403, 429, 503):
        return "blocked"
    if r.status >= 400:
        return f"http_{r.status}"
    return "ok"


async def crawl_domain(t, sink, stealth):
    entity = {k: t[k] for k in ("entity_type", "entity_id", "entity_name")}
    log = {"domain": t["domain"], "status": "", "final_url": "", "pages": 0, "emails": 0, "people": 0,
           "linkedin": 0, "fetcher": "stealth" if stealth else "http"}
    home = None
    for url in dict.fromkeys([t["url"], f"https://{t['domain']}", f"https://www.{t['domain']}"]):
        try:
            home = await _get(url, stealth)
            if _status(home) == "ok":
                break
        except Exception as e:
            log["status"] = f"error:{type(e).__name__}"
            home = None
    if home is None or _status(home) != "ok":
        log["status"] = _status(home) if home is not None else (log["status"] or "error")
        sink.write("crawl_log", log)
        return
    base = str(home.url)
    robots = await _robots(base, stealth)
    pages = [home]
    for link in pick_contact_links(base, home.css("a::attr(href)").getall()):
        if robots and not robots.can_fetch(link, "*"):
            continue
        try:
            r = await _get(link, stealth)
            if _status(r) == "ok":
                pages.append(r)
        except Exception:
            continue

    emails, people, links, texts = {}, {}, set(), []
    for p in pages:
        src = str(p.url)
        for e in extract_emails(p.html_content):
            emails.setdefault(e, src)
        hrefs = p.css("a::attr(href)").getall()
        links |= linkedin_links(hrefs)
        text = p.get_all_text(separator="\n", ignore_tags=("script", "style", "noscript"))
        if p is not home:
            texts.append(f"=== {src}\n{text}")
        for person in extract_people(text):
            people.setdefault(person["name"].lower(), {**person, "source_url": src})

    for e, src in emails.items():
        kind, on_dom = classify_email(e, t["domain"])
        sink.write("emails", {"domain": t["domain"], "email": e, "type": kind, "on_domain": on_dom,
                              "source_url": src, **entity})
    for person in people.values():
        person["email"] = match_email(person["name"], set(emails))
        sink.write("people", {"domain": t["domain"], **person, **entity})
    for link in sorted(links):
        sink.write("linkedin", {"domain": t["domain"], "linkedin_url": link, **entity})
    if texts:
        (sink.out / "pages" / f"{t['domain']}.txt").write_text("\n\n".join(texts))
    log.update(status="ok", final_url=base, pages=len(pages), emails=len(emails), people=len(people),
               linkedin=len(links))
    sink.write("crawl_log", log)


async def run(targets, sink, workers, stealth):
    queue = asyncio.Queue()
    for t in targets:
        queue.put_nowait(t)
    total, done = len(targets), 0

    async def worker():
        nonlocal done
        while not queue.empty():
            t = queue.get_nowait()
            try:
                await asyncio.wait_for(crawl_domain(t, sink, stealth), timeout=150 if stealth else 90)
            except Exception as e:
                sink.write("crawl_log", {"domain": t["domain"], "status": f"error:{type(e).__name__}",
                                         "final_url": "", "pages": 0, "emails": 0, "people": 0, "linkedin": 0,
                                         "fetcher": "stealth" if stealth else "http"})
            done += 1
            if done % 25 == 0 or done == total:
                sink.flush()
                print(f"{done:,}/{total:,} domains", flush=True)

    await asyncio.gather(*(worker() for _ in range(workers)))
    sink.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", help="clean folder (default: newest data/clean/<date>)")
    ap.add_argument("--limit", type=int, help="only crawl the first N pending domains")
    ap.add_argument("--workers", type=int, default=40)
    ap.add_argument("--stealth", action="store_true", help="retry blocked/error domains with a real browser")
    ap.add_argument("--targets", help="custom targets CSV (domain,url,entity_type,entity_id,entity_name)")
    ap.add_argument("--out", help="output folder (default: data/enriched/<clean date>)")
    args = ap.parse_args()
    import scrapling.fetchers  # noqa: F401  (its logger is configured on import; quiet it afterwards)
    logging.getLogger("scrapling").setLevel(logging.ERROR)
    logging.getLogger("asyncio").setLevel(logging.CRITICAL)

    if args.targets:
        out = Path(args.out) if args.out else ROOT / "data" / "enriched" / Path(args.targets).stem
        targets = load_targets_csv(args.targets)
    else:
        clean = Path(args.clean) if args.clean else sorted((ROOT / "data" / "clean").iterdir())[-1]
        out = Path(args.out) if args.out else ROOT / "data" / "enriched" / clean.name
        targets = build_targets(clean)
    out.mkdir(parents=True, exist_ok=True)
    if args.stealth:
        with open(out / "crawl_log.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        blocked = {r["domain"] for r in rows if r["status"] == "blocked" and r["fetcher"] == "http"}
        stealth_tried = {r["domain"] for r in rows if r["fetcher"] == "stealth"}
        pending = [t for t in targets if t["domain"] in blocked - stealth_tried]
        workers = min(args.workers, 4)
    else:
        skip = done_domains(out)
        pending = [t for t in targets if t["domain"] not in skip]
        workers = args.workers
    if args.limit:
        pending = pending[:args.limit]
    print(f"{len(targets):,} target domains; {len(pending):,} to crawl now -> {out}", flush=True)
    asyncio.run(run(pending, Sink(out), workers, args.stealth))
    return 0


if __name__ == "__main__":
    sys.exit(main())
