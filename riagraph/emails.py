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
FREE_MAIL |= {
    "embarqmail.com", "mindspring.com", "prodigy.net", "peoplepc.com", "netscape.net", "aim.com", "inbox.com",
    "yandex.com", "qq.com", "163.com", "naver.com", "spectrum.net", "suddenlink.net", "mediacombb.net",
    "tds.net", "wowway.com", "rcn.com", "hughes.net", "cableone.net", "knology.net", "ptd.net", "frontiernet.net",
    "tx.rr.com", "austin.rr.com", "cfl.rr.com", "tampabay.rr.com", "earthlink.com", "usa.net", "email.com",
    "pm.me", "tutanota.com", "duck.com",
    # US ISPs (legacy and regional)
    "ameritech.net", "snet.net", "fuse.net", "swbell.net", "zoominternet.net", "optimum.net", "pacbell.net",
    "gate.net", "flash.net", "mchsi.com", "wavecable.com", "bresnan.net", "centurytel.net", "netcom.com",
    "adelphia.net", "insightbb.com", "alltel.net", "grandecom.net", "consolidated.net", "myfairpoint.net",
    "gci.net", "hawaiiantel.net", "metrocast.net", "epix.net", "atlanticbb.net", "excite.com", "lycos.com",
    "usa.com", "cs.com", "compuserve.com", "wmconnect.com", "netzero.com", "sprynet.com", "netscape.com",
    "nyc.rr.com", "worldnet.att.net", "bellatlantic.net", "pobox.com", "mail.ru", "yahoo.com.mx", "aol.co.uk",
    "earthlink.net", "ix.netcom.com", "cogeco.ca", "shaw.ca", "rogers.com", "sympatico.ca", "videotron.ca",
    "telus.net", "btinternet.com", "sky.com", "myyahoo.com",
    # misspelled webmail seen in Florida producer filings
    "gmaill.com", "ggmail.com", "yahooo.com", "gmailc.om", "hotmaill.com",
}
# webmail brands seen under many country domains (yahoo.co.uk, hotmail.es, live.ca ...)
FREE_MAIL_BRANDS = {"gmail", "googlemail", "yahoo", "ymail", "hotmail", "outlook", "live", "msn", "aol", "icloud",
                    "protonmail", "gmx", "wanadoo", "libero", "rediffmail"}
# brands no business hosts mail under: any suffix counts, which also catches typos (gmail.con, yahoo.com.com)
STRONG_BRANDS = {"gmail", "googlemail", "yahoo", "ymail", "hotmail", "aol", "icloud", "protonmail", "rediffmail"}
_CC_SUFFIX = re.compile(r"^(com|net|org|co|com?\.[a-z]{2}|[a-z]{2})$")


def is_free_mail(domain):
    """True for personal webmail and ISP addresses: listed domains, their subdomains (cfl.rr.com), and the big
    webmail brands under any country domain (yahoo.co.uk, hotmail.es), and gmail/yahoo/... under any suffix."""
    d = (domain or "").strip().lower().rstrip(".")
    if not d:
        return False
    parts = d.split(".")
    if any(".".join(parts[i:]) in FREE_MAIL for i in range(len(parts) - 1)):
        return True
    if parts[0] in STRONG_BRANDS and len(parts) >= 2:
        return True
    return parts[0] in FREE_MAIL_BRANDS and len(parts) >= 2 and bool(_CC_SUFFIX.match(".".join(parts[1:])))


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
        if is_free_mail(domain) or domain in REGULATORS or GOV_RE.search(domain):
            continue
        if is_opted_out(email, optout):
            continue
        match = on_site(domain, websites.get(r["crd"]))
        if not match and (len(firms_per_domain[domain]) >= THIRD_PARTY_FIRMS or len(firms_per_email[r["email"]]) > 1):
            continue
        yield {**r, "domain_match": match}


def contact_email(email):
    """A regulator-published contact email as it may ship: lowercased work address, or None (free-mail, government,
    regulator or malformed)."""
    e = (email or "").strip().lower()
    if not re.match(r"^[^@\s]+@[a-z0-9.-]+\.[a-z]{2,}$", e):
        return None
    d = e.split("@", 1)[1]
    if is_free_mail(d) or d in REGULATORS or GOV_RE.search(d):
        return None
    return e
