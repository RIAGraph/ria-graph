import csv
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import deals as dl

O_FIELDS = ["crd", "year", "filed", "schedule", "name", "kind", "title", "entity", "acquired", "code", "control",
            "owner_crd"]


def o(crd, year, schedule, name, kind="DE", code="E", acquired="01/2010", owner_crd=""):
    return dict(zip(O_FIELDS, [crd, year, f"{year}-06-01" if year != "current" else "2026-12-10", schedule, name,
                               kind, "", "", acquired, code, "Y", owner_crd]))


OWNERS = [
    # 100: founders sell 75%+ to BIG AGG (also buys 101, 102) in 2023, backed by a PE fund on Schedule B
    o("100", "2022", "A", "SMITH, JOHN", kind="I", code="E"),
    o("100", "2023", "A", "SMITH, JOHN", kind="I", code="B"),
    o("100", "2023", "A", "BIG AGG, LLC", code="E", acquired="03/2023"),
    o("100", "2023", "B", "BIG AGG HOLDINGS LP", code="E"),
    o("100", "2023", "B", "ACME EQUITY FUND IV, L.P.", code="C"),
    o("101", "2020", "A", "JONES, AMY", kind="I"),
    o("101", "2021", "A", "BIG AGG LLC", acquired="05/2021"),
    o("102", "2023", "A", "LEE, BO", kind="I"),
    o("102", "current", "A", "BIG AGG, L.L.C.", acquired="02/2025", owner_crd="900"),
    # 103: founder moves his stake into his own holding company (reorganization)
    o("103", "2022", "A", "GARCIA, ANA", kind="I", code="E"),
    o("103", "2023", "A", "GARCIA FAMILY HOLDINGS LLC", code="E", acquired="01/2023"),
    # 104: name punctuation changes only: no deal
    o("104", "2022", "A", "OLD PARENT, INC."),
    o("104", "2023", "A", "OLD PARENT INC"),
    # 105: direct parent unchanged, its owner changes (parent sold): new_parent, small stake ignored
    o("105", "2022", "A", "PARENT CO LLC"),
    o("105", "2023", "A", "PARENT CO LLC"),
    o("105", "2023", "B", "NEW SPONSOR CAPITAL LP", code="D", acquired="06/2023"),
    o("105", "2023", "B", "TINY HOLDER LLC", code="A"),
    # 107: an owner listed for the first time with a stake dated long before: late disclosure, not a deal
    o("107", "2022", "A", "WU, AL", kind="I"),
    o("107", "2023", "A", "BIG AGG LLC", acquired="01/2008"),
    # 106: first year on file: never a deal
    o("106", "2023", "A", "SOMEONE LLC"),
]

NAMES = {"100": "SMITH WEALTH", "101": "JONES ADVISORS", "102": "LEE CAPITAL", "103": "GARCIA WEALTH PARTNERS",
         "104": "OLD CO", "105": "SUB ADVISORS", "106": "NEW RIA", "900": "BIG AGG LLC"}


def test_ownership_deals():
    out = dl.ownership_deals(OWNERS, NAMES)
    by = {(d["target_crd"], d["adv_year"]): d for d in out}
    assert set(by) == {("100", "2023"), ("101", "2021"), ("102", "current"), ("103", "2023"), ("105", "2023"),
                      ("107", "2023")}
    d = by[("100", "2023")]
    assert (d["kind"], d["date"], d["acquirer_name"], d["acquirer_crd"]) == ("new_control_owner", "2023-03",
                                                                             "BIG AGG, LLC", "900")
    assert by[("107", "2023")]["confidence"] == "low" and "dated before" in by[("107", "2023")]["evidence"]
    assert d["acquirer_deals"] == 4 and d["pe_backed"] == "true" and d["confidence"] == "high"
    assert "ACME EQUITY FUND IV, L.P." in d["evidence"] and "75%+" in d["evidence"]
    assert by[("102", "current")]["date"] == "2025-02" and by[("102", "current")]["year"] == "2025"
    assert by[("103", "2023")]["confidence"] == "low"  # holding company named like the firm
    n = by[("105", "2023")]
    assert (n["kind"], n["acquirer_name"], n["confidence"]) == ("new_parent", "NEW SPONSOR CAPITAL LP", "medium")
    assert "TINY" not in n["evidence"]


def test_succession_deals():
    rows = [{"crd": "200", "year": "2023", "filed": "2023-11-06", "acquired_firm": "THE YVARS GROUP, INC.",
             "acquired_crd": "201"},
            {"crd": "202", "year": "2023", "filed": "2023-01-01", "acquired_firm": "SELF", "acquired_crd": "202"}]
    out = dl.succession_deals(rows, {"200": "BUYER LLC"})
    assert out == [{"date": "2023-11-06", "year": "2023", "adv_year": "2023", "kind": "succession",
                    "target_crd": "201", "target_name": "THE YVARS GROUP, INC.", "acquirer_name": "BUYER LLC",
                    "acquirer_crd": "200", "acquirer_deals": 1, "pe_backed": "false", "confidence": "high",
                    "evidence": "Form ADV Section 4 (2023-11-06): BUYER LLC succeeded to the business of "
                                "THE YVARS GROUP, INC."}]


REPS = [
    # firm 300 closed in mid-2024; 3 of its last 4 reps joined 400 within weeks; 1 went to 500
    {"crd": "1", "spells": [["300", "2010-01-01", "2024-06-30"], ["400", "2024-07-01", None]]},
    {"crd": "2", "spells": [["300", "2015-01-01", "2024-06-28"], ["400", "2024-07-15", None]]},
    {"crd": "3", "spells": [["300", "2016-01-01", "2024-06-30"], ["400", "2024-06-20", None]]},  # registered early
    {"crd": "4", "spells": [["300", "2016-01-01", "2024-06-30"], ["500", "2024-07-01", None]]},
    # dual registered at both while the deal closed (second spell at 300 starts after the one at 400)
    {"crd": "10", "spells": [["300", "2010-01-01", "2024-01-01"], ["400", "2024-01-02", None],
                             ["300", "2024-02-01", "2024-06-30"]]},
    {"crd": "5", "spells": [["300", "2012-01-01", "2019-01-01"], ["500", "2019-01-02", None]]},  # left long before
    # firm 301 closed, its 2 reps went to different firms: no deal
    {"crd": "6", "spells": [["301", "2010-01-01", "2023-01-31"], ["400", "2023-02-01", None]]},
    {"crd": "7", "spells": [["301", "2010-01-01", "2023-01-31"], ["500", "2023-02-01", None]]},
    # firm 302 still registered: never absorbed
    {"crd": "8", "spells": [["302", "2010-01-01", "2023-01-31"], ["400", "2023-02-01", None]]},
    {"crd": "9", "spells": [["302", "2010-01-01", "2023-01-31"], ["400", "2023-02-01", None]]},
]


def test_absorbed_deals():
    out = dl.absorbed_deals(REPS, live={"302", "400", "500"}, names={"300": "TUCK IN LLC", "400": "BIG AGG LLC"})
    assert len(out) == 1
    d = out[0]
    assert (d["kind"], d["target_crd"], d["acquirer_crd"], d["acquirer_name"], d["date"]) == (
        "absorbed", "300", "400", "BIG AGG LLC", "2024-06-30")
    assert "4 of its last 5 advisors" in d["evidence"] and d["confidence"] == "medium"


def test_add_aum():
    deals = [{"target_crd": "100", "date": "2023-03"}, {"target_crd": "999", "date": "2023-03"}]
    aum = [{"crd": "100", "as_of": "2021-12", "aum_m": "80"}, {"crd": "100", "as_of": "2022-12", "aum_m": "100.5"},
           {"crd": "100", "as_of": "2023-12", "aum_m": "150"}]
    dl.add_aum(deals, aum)
    assert (deals[0]["target_aum_m"], deals[0]["aum_as_of"]) == (100.5, "2022-12")
    assert (deals[1]["target_aum_m"], deals[1]["aum_as_of"]) == ("", "")


def test_build(tmp_path):
    adv = tmp_path / "adv" / "2026-12-16"
    adv.mkdir(parents=True)
    with gzip.open(adv / "owners.csv.gz", "wt", newline="") as fh:
        w = csv.DictWriter(fh, O_FIELDS)
        w.writeheader()
        w.writerows(OWNERS)
    (adv / "successions.csv").write_text("crd,year,filed,acquired_firm,acquired_crd\n")
    reps = tmp_path / "reps.jsonl.gz"
    with gzip.open(reps, "wt") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in REPS)
    firms = tmp_path / "firms.json.gz"
    with gzip.open(firms, "wt") as fh:
        json.dump({k: {"name": v} for k, v in NAMES.items() if k != "300"} | {"302": {"name": "X"}}, fh)
    aum = tmp_path / "reports.csv.gz"
    with gzip.open(aum, "wt") as fh:
        fh.write("crd,name,state,as_of,filed,aum_m\n100,SMITH WEALTH,CO,2022-12,2023-01-01,100\n")
    out = dl.build(adv, reps, firms, aum, tmp_path / "deals", "2026-12-17")
    with open(out / "deals.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 7
    assert rows == sorted(rows, key=lambda r: (r["date"], r["target_crd"]), reverse=True)
    assert next(r for r in rows if r["target_crd"] == "100")["target_aum_m"] == "100.0"
