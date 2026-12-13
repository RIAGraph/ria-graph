"""Which brochure emails may ship in the release: the policy, kept in one place so it can be audited.

Dropped: free-mail addresses, government and regulator addresses, third-party addresses (not on the firm's own Form
ADV websites, and either the domain turns up at 3+ firms or the address itself at 2+: compliance consultants, fund
administrators) and opt-outs.
Opt-outs are stored as sha256 hashes of a lowercased email or of "@domain", so the opt-out list publishes nothing; the list ships
inside the package (riagraph/data/email_optout.txt) so every installed copy honors it.
"""

import hashlib
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

FREE_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "me.com",
    "mac.com", "msn.com", "live.com", "comcast.net", "att.net", "sbcglobal.net", "verizon.net", "bellsouth.net",
    "cox.net", "charter.net", "earthlink.net", "protonmail.com", "proton.me", "ymail.com", "gmx.com", "mail.com",
    "rocketmail.com", "optonline.net", "frontier.com", "windstream.net", "centurylink.net", "q.com", "juno.com",
    "netzero.net", "roadrunner.com", "rr.com", "twc.com", "zoho.com", "fastmail.com", "hey.com",
}
REGULATORS = {"sec.gov", "finra.org", "nasaa.org", "sipc.org", "msrb.org", "nfa.futures.org", "cftc.gov"}
GOV_RE = re.compile(r"(\.gov|\.mil|(^|\.)state\.[a-z]{2}\.us)$")
THIRD_PARTY_FIRMS = 3
OPTOUT = Path(__file__).resolve().parent / "data" / "email_optout.txt"  # ships in the wheel


def optout_hash(email_or_domain):
    return hashlib.sha256(email_or_domain.strip().lower().encode()).hexdigest()


def read_optout(path):
    if not path or not path.exists():
        return set()
    return {x.strip() for x in path.read_text().splitlines() if x.strip() and not x.startswith("#")}


def is_opted_out(email, hashes):
    """True when the address, or its whole @domain, is on the opt-out list (a set of hashes)."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return False
    return optout_hash(email) in hashes or optout_hash("@" + email.split("@", 1)[1]) in hashes


def _host(url):
    h = (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def on_site(domain, websites):
    hosts = {_host(u) for u in (websites or "").split()} - {""}
    return any(domain == h or domain.endswith("." + h) or h.endswith("." + domain) for h in hosts)


def shippable(rows, websites, optout):
    """rows: dicts with crd and email. websites: crd -> space-separated URLs. Yields rows to ship, with domain_match."""
    firms_per_domain, firms_per_email = defaultdict(set), defaultdict(set)
    for r in rows:
        firms_per_domain[r["email"].split("@")[1]].add(r["crd"])
        firms_per_email[r["email"]].add(r["crd"])
    for r in rows:
        email = r["email"].lower()
        domain = email.split("@")[1]
        if domain in FREE_MAIL or domain in REGULATORS or GOV_RE.search(domain):
            continue
        if is_opted_out(email, optout):
            continue
        match = on_site(domain, websites.get(r["crd"]))
        if not match and (len(firms_per_domain[domain]) >= THIRD_PARTY_FIRMS or len(firms_per_email[r["email"]]) > 1):
            continue
        yield {**r, "domain_match": match}
