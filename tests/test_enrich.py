import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import enrich as en

ADV = """
 Address of Website/Account on Publicly Available Social Media Platform:      HTTPS://WWW.LINKEDIN.COM/COMPANY/ACME
 Address of Website/Account on Publicly Available Social Media Platform:      HTTP://WWW.ACME-WEALTH.COM/
"""


def test_adv_website_skips_social():
    assert en.adv_website(ADV) == "http://www.acme-wealth.com/"
    assert en.adv_website("nothing here") is None


def test_enrich_found_pattern_and_none():
    reps = [{"crd": "1", "name": "JANE DOE"}, {"crd": "2", "name": "JOHN SMITH"}, {"crd": "3", "name": "AL"}]
    emails = ["jane.doe@acme-wealth.com", "info@acme-wealth.com", "bob.jones@acme-wealth.com"]
    out = {r["crd"]: r for r in en.enrich_firm("acme-wealth.com", reps, emails)}
    assert out["1"]["email"] == "jane.doe@acme-wealth.com" and out["1"]["method"] == "found"
    assert out["2"]["email"] == "john.smith@acme-wealth.com" and out["2"]["method"] == "pattern"
    assert out["2"]["pattern"] == "first.last" and out["2"]["evidence"] == 1
    assert out["3"]["email"] == "" and out["3"]["method"] == "none"


def test_enrich_ignores_off_domain_and_needs_majority():
    reps = [{"crd": "1", "name": "JANE DOE"}]
    emails = ["jane.doe@gmail.com", "x.y@acme.com"]
    assert en.enrich_firm("acme.com", reps, emails)[0]["method"] == "none"


def test_score_against_truth():
    res = [{"crd": "1", "email": "a@x.com", "method": "found"},
           {"crd": "2", "email": "b@x.com", "method": "pattern"},
           {"crd": "3", "email": "", "method": "none"},
           {"crd": "4", "email": "d@x.com", "method": "pattern"}]
    truth = {"1": {"a@x.com"}, "2": {"bb@x.com"}, "3": {"c@x.com"}}
    s = en.score(res, truth)
    assert s["reps"] == 4 and s["with_email"] == 3 and s["with_truth"] == 3
    assert s["compared"] == 2 and s["agree"] == 1
    assert s["by_method"]["pattern"] == {"n": 2, "compared": 1, "agree": 0}


def test_pick_verified():
    assert en.pick_verified({"jdoe@a.com": "ok", "jane@a.com": "invalid", "jane.doe@a.com": "invalid"}) == \
        ("jdoe@a.com", "ok")
    assert en.pick_verified({"jdoe@a.com": "catch_all", "jane@a.com": "catch_all"}) == ("", "catch_all")
    assert en.pick_verified({"jdoe@a.com": "ok", "jane@a.com": "ok"}) == ("", "ambiguous")
    assert en.pick_verified({"jdoe@a.com": "invalid"}) == ("", "invalid")


def test_candidates():
    assert en.candidates("JANE A DOE", "a.com") == ["jdoe@a.com", "jane@a.com", "jane.doe@a.com"]
    assert en.candidates("AL", "a.com") == []
