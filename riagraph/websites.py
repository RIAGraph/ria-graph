"""A firm's website from its Form ADV text.

Item 1.I lists every site and social account the firm (and often its affiliates) uses, in no particular order, so
the first URL is often an affiliate's. Prefer the one whose domain carries the firm's name or initials.
"""

import re
from urllib.parse import urlsplit

WEB_RE = re.compile(r"Publicly Available Social Media Platform:\s+(\S+)")
SOCIAL = ("linkedin.", "facebook.", "twitter.", "x.com", "instagram.", "youtube.", "tiktok.", "vimeo.", "bsky.app",
          "threads.", "reddit.", "pinterest.", "spotify.", "podcasts.apple", "linktr.ee", "yelp.", "medium.com")
GENERIC = {"the", "and", "inc", "llc", "ltd", "lp", "llp", "corp", "corporation", "company", "co", "group", "advisors",
           "advisers", "advisory", "investment", "investments", "investors", "management", "capital", "wealth",
           "financial", "partners", "asset", "assets", "fund", "funds", "services", "planning", "securities", "trust",
           "global", "private", "associates", "consulting", "holdings", "strategies", "solutions", "family", "office"}


def adv_websites(text):
    out = []
    for m in WEB_RE.finditer(text):
        url = m.group(1).lower()  # ADV text is often all caps
        if not any(s in url for s in SOCIAL) and url not in out:
            out.append(url)
    return out


def _host(url):
    u = url if "://" in url else "https://" + url
    h = (urlsplit(u).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def pick_website(text, firm_name=None):
    urls = adv_websites(text)
    if not urls:
        return None
    words = [w for w in re.split(r"[^a-z0-9]+", (firm_name or "").lower()) if w]
    tokens = [w for w in words if len(w) >= 3 and w not in GENERIC]
    initials = "".join(w[0] for w in words if w not in {"inc", "llc", "ltd", "lp", "llp", "corp", "the", "and"})
    best, best_key = urls[0], None
    for i, url in enumerate(urls):
        host = _host(url)
        flat = re.sub(r"[^a-z0-9]", "", host.rsplit(".", 1)[0])
        matched = [t for t in tokens if t in flat]
        if len(initials) >= 3 and flat.startswith(initials):
            matched.append(initials)
        if not matched:
            continue
        # most name hits, then the bare domain (fewest labels), then the least text beyond the name, then listing order
        key = (-len(matched), host.count("."), len(flat) - sum(map(len, matched)), i)
        if best_key is None or key < best_key:
            best, best_key = url, key
    return best
