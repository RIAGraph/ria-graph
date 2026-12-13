"""The user's own email finder (Hunter or Apollo), called from their own machine with a key from their environment.

Keys come only from HUNTER_API_KEY / APOLLO_API_KEY, go only in a request header straight to the provider, and never
appear in a URL, a log line, an exception or an output file. The hosted server never imports this module.

Hunter: GET https://api.hunter.io/v2/email-finder (X-API-KEY header; 401 bad key, 403 rate limit, 429 usage limit;
no credit is charged when nothing is found). Apollo: POST https://api.apollo.io/api/v1/people/match (x-api-key
header; 401 bad key, 403 no API access on the plan, 429 rate limit). Checked against their docs 2026-12-12.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from riagraph import emails

ENV = {"hunter": "HUNTER_API_KEY", "apollo": "APOLLO_API_KEY"}
PROVIDER_COLUMNS = ["provider", "provider_email", "provider_score", "provider_status"]
BACKOFF = (2, 5)  # seconds to wait before each retry after a rate limit
THROTTLE = 0.1  # between calls: Hunter allows 15 a second


class ProviderError(Exception):
    """Stops the run; what came back so far is kept. Messages never contain the key."""


class BadKey(ProviderError):
    pass


class OutOfCredits(ProviderError):
    pass


class RateLimited(ProviderError):
    pass


class MissingKey(ProviderError):
    pass


class _Client:
    name = ""

    def __init__(self, key, urlopen=urllib.request.urlopen, timeout=30):
        self.__key, self._urlopen, self._timeout = key, urlopen, timeout

    def __repr__(self):
        return f"<{type(self).__name__} key=***>"

    __str__ = __repr__

    def _call(self, method, url, params):
        req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", method=method,
                                     headers={"X-API-KEY": self.__key, "Accept": "application/json",
                                              "User-Agent": "riagraph"})
        try:
            with self._urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read() or b"{}")
            except ValueError:
                body = {}
            err = self._error(e.code, body)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            err = ProviderError(f"could not reach {self.name} ({type(e).__name__})")
        raise err from None

    def _error(self, status, body):
        return ProviderError(f"{self.name} answered HTTP {status}")


class Hunter(_Client):
    name = "hunter"
    URL = "https://api.hunter.io/v2/email-finder"

    def find(self, first, last, domain, company=""):
        params = {"first_name": first, "last_name": last, **({"domain": domain} if domain else {"company": company})}
        d = (self._call("GET", self.URL, params).get("data") or {})
        if not d.get("email"):
            return None
        return {"email": d["email"].lower(), "score": d.get("score", ""),
                "status": (d.get("verification") or {}).get("status") or ""}

    def _error(self, status, body):
        if status == 401:
            return BadKey("Hunter says the API key is not valid (check HUNTER_API_KEY)")
        if status in (402, 429):
            return OutOfCredits("out of Hunter credits for this month")
        if status == 403:
            return RateLimited("rate limited by Hunter")
        return super()._error(status, body)


class Apollo(_Client):
    name = "apollo"
    URL = "https://api.apollo.io/api/v1/people/match"

    def find(self, first, last, domain, company=""):
        params = {"first_name": first, "last_name": last,
                  **({"domain": domain} if domain else {"organization_name": company})}
        p = self._call("POST", self.URL, params).get("person") or {}
        email = (p.get("email") or "").lower()
        if not email or "not_unlocked" in email:
            return None
        return {"email": email, "score": "", "status": p.get("email_status") or ""}

    def _error(self, status, body):
        code = str((body.get("error_details") or {}).get("code") or "")
        if status == 401:
            return BadKey("Apollo says the API key is not valid (check APOLLO_API_KEY)")
        if status == 403 and "API_ACCESS_NOT_ENABLED" in code:
            return BadKey("this Apollo plan has no API access (free plans need an account on a work email)")
        if status == 403:
            return BadKey("this Apollo key may not call people/match")
        if status == 429:
            return RateLimited("rate limited by Apollo")
        if status == 402 or "CREDIT" in code:
            return OutOfCredits("out of Apollo credits")
        return super()._error(status, body)


def get(name):
    """A client for 'hunter' or 'apollo', keyed from the environment only."""
    if name not in ENV:
        raise ValueError(f"unknown provider {name!r}: use hunter or apollo")
    key = os.environ.get(ENV[name], "").strip()
    if not key:
        raise MissingKey(f"set {ENV[name]} in your environment to use your own {name.title()} key")
    return {"hunter": Hunter, "apollo": Apollo}[name](key)


def run_provider(rows, client, recheck=False, optout=None, sleep=time.sleep):
    """Look up reps with method none (and guessed, with recheck), never brochure rows. Fills provider columns in
    place; a kept address goes in `email` and sets method to the provider. Stops cleanly on any provider error."""
    optout = emails.read_optout(emails.OPTOUT) if optout is None else optout
    todo = [r for r in rows if (r["method"] == "none" or (recheck and r["method"] == "guessed"))
            and r.get("first") and r.get("last") and (r.get("domain") or r.get("firm_name"))]
    stats = {"provider": client.name, "looked_up": 0, "found": 0, "credits_used": 0, "not_looked_up": 0,
             "stopped": None}
    for i, r in enumerate(todo):
        for wait in (*BACKOFF, None):
            try:
                hit = client.find(r["first"], r["last"], r.get("domain") or "", company=r.get("firm_name") or "")
                break
            except RateLimited as e:
                if wait is None:
                    stats["stopped"] = str(e)
                sleep(wait or 0)
            except ProviderError as e:
                stats["stopped"] = str(e)
                break
        if stats["stopped"]:
            stats["not_looked_up"] = len(todo) - i
            break
        stats["looked_up"] += 1
        r.update(dict.fromkeys(PROVIDER_COLUMNS, ""), provider=client.name)
        if hit:
            stats["credits_used"] += 1
            if not emails.is_opted_out(hit["email"], optout):
                stats["found"] += 1
                r.update(provider_email=hit["email"], provider_score=hit["score"], provider_status=hit["status"],
                         email=hit["email"], method=client.name)
        sleep(THROTTLE)
    if stats["stopped"]:
        stats["stopped"] += f"; {stats['not_looked_up']} reps not looked up"
    return stats
