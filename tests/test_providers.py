"""Hunter/Apollo clients against canned HTTP: no network. The key must never surface anywhere."""
import io
import json
import logging
import urllib.error

import pytest

from riagraph import emails, providers

KEY = "sk_SECRET_test_key_12345"


class Fake:
    """Stands in for urllib.request.urlopen: returns/raises per call, records requests."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        status, body = self.replies.pop(0)
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "err", {}, io.BytesIO(json.dumps(body).encode()))
        return io.BytesIO(json.dumps(body).encode())


def hunter_found(email="john.roe@acme.com", score=91, status="valid"):
    return 200, {"data": {"email": email, "score": score, "verification": {"status": status}}}


def test_hunter_found_and_not_found():
    fake = Fake(hunter_found(), (200, {"data": {"email": None, "score": None}}))
    h = providers.Hunter(KEY, urlopen=fake)
    assert h.find("John", "Roe", "acme.com") == {"email": "john.roe@acme.com", "score": 91, "status": "valid"}
    assert h.find("Amy", "Poe", "", company="Beta Advisors") is None
    first, second = fake.requests
    assert KEY not in first.full_url and first.get_header("X-api-key") == KEY
    assert "domain=acme.com" in first.full_url and "first_name=John" in first.full_url
    assert "company=Beta+Advisors" in second.full_url and "domain" not in second.full_url


@pytest.mark.parametrize("status,err", [(401, providers.BadKey), (429, providers.OutOfCredits),
                                        (403, providers.RateLimited), (402, providers.OutOfCredits)])
def test_hunter_errors(status, err):
    h = providers.Hunter(KEY, urlopen=Fake((status, {"errors": [{"details": "x " + KEY}]})))
    with pytest.raises(err) as e:
        h.find("John", "Roe", "acme.com")
    assert KEY not in str(e.value) and KEY not in repr(e.value) and e.value.__cause__ is None


def test_apollo_found_locked_and_errors():
    fake = Fake((200, {"person": {"email": "jroe@acme.com", "email_status": "verified"}}),
                (200, {"person": {"email": "email_not_unlocked@domain.com", "email_status": None}}),
                (200, {"person": None}),
                (403, {"error_details": {"code": "AUTH.AUTHORIZATION.API_ACCESS_NOT_ENABLED"}}))
    a = providers.Apollo(KEY, urlopen=fake)
    assert a.find("John", "Roe", "acme.com") == {"email": "jroe@acme.com", "score": "", "status": "verified"}
    assert a.find("John", "Roe", "acme.com") is None
    assert a.find("John", "Roe", "", company="Acme") is None
    with pytest.raises(providers.BadKey, match="API access"):
        a.find("John", "Roe", "acme.com")
    req = fake.requests[0]
    assert req.get_method() == "POST" and KEY not in req.full_url and req.get_header("X-api-key") == KEY
    assert "organization_name=Acme" in fake.requests[2].full_url


def test_key_from_env_only(monkeypatch):
    monkeypatch.delenv("HUNTER_API_KEY", raising=False)
    with pytest.raises(providers.MissingKey, match="HUNTER_API_KEY"):
        providers.get("hunter")
    monkeypatch.setenv("HUNTER_API_KEY", KEY)
    h = providers.get("hunter")
    assert KEY not in repr(h) and KEY not in str(h) and KEY not in str(vars(h).keys())
    with pytest.raises(ValueError):
        providers.get("clearbit")


def _rows():
    base = dict(first="John", last="Roe", domain="acme.com", firm_name="ACME", email="", guessed_email="",
                pattern="", source_url="")
    return [dict(base, crd="1", method="brochure", email="jane@acme.com"),
            dict(base, crd="2", method="guessed", guessed_email="john.roe@acme.com"),
            dict(base, crd="3", method="none"),
            dict(base, crd="4", method="none", first="", last=""),
            dict(base, crd="5", method="none", domain="optout.com"),
            dict(base, crd="6", method="none")]


def test_run_provider_fills_only_none_rows_and_respects_optout(caplog):
    caplog.set_level(logging.DEBUG)
    fake = Fake(hunter_found("john.roe@acme.com"), hunter_found("x@optout.com"), (200, {"data": {"email": None}}))
    rows = _rows()
    stats = providers.run_provider(rows, providers.Hunter(KEY, urlopen=fake),
                                   optout={emails.optout_hash("@optout.com")}, sleep=lambda s: None)
    r = {x["crd"]: x for x in rows}
    assert len(fake.requests) == 3  # crd 3, 5, 6: never the brochure row, the guess or the nameless row
    assert (r["3"]["email"], r["3"]["method"], r["3"]["provider"], r["3"]["provider_score"]) == (
        "john.roe@acme.com", "hunter", "hunter", 91)
    assert r["1"]["method"] == "brochure" and r["2"]["method"] == "guessed" and r["2"]["email"] == ""
    assert (r["5"]["email"], r["5"]["provider_email"], r["5"]["method"]) == ("", "", "none")
    assert stats == {"provider": "hunter", "looked_up": 3, "found": 1, "credits_used": 2, "not_looked_up": 0,
                     "stopped": None}
    assert KEY not in caplog.text


def test_run_provider_recheck_and_stop_on_credits():
    fake = Fake(hunter_found("john.roe@acme.com"), (429, {}))
    rows = _rows()
    stats = providers.run_provider(rows, providers.Hunter(KEY, urlopen=fake), recheck=True, optout=set(),
                                   sleep=lambda s: None)
    r = {x["crd"]: x for x in rows}
    assert (r["2"]["email"], r["2"]["guessed_email"], r["2"]["method"]) == (
        "john.roe@acme.com", "john.roe@acme.com", "hunter")
    assert stats["stopped"].startswith("out of Hunter credits") and stats["not_looked_up"] == 3
    assert r["1"]["email"] == "jane@acme.com" and r["1"].get("provider", "") == ""


def test_run_provider_retries_rate_limit_then_stops():
    fake = Fake((403, {}), hunter_found(), (403, {}), (403, {}), (403, {}))
    rows = _rows()
    waits = []
    stats = providers.run_provider(rows, providers.Hunter(KEY, urlopen=fake), optout=set(), sleep=waits.append)
    assert stats["found"] == 1 and stats["stopped"].startswith("rate limited") and stats["not_looked_up"] == 2
    assert max(waits) >= 2
