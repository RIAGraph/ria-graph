import collections
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import branch_teams as bt
import iapd as lm


def d(s):
    return date.fromisoformat(s)


def rep(crd, spells, branch=None):
    return lm.Rep(crd, [(f, d(b), d(e) if e else None) for f, b, e in spells], d(spells[0][1]), set(), branch or {})


def mv(crd, src, dst, when):
    return lm.Move(crd, src, dst, d(when))


def test_surname_drops_suffixes_and_single_names():
    assert bt.surname("John A. Smith Jr.") == "SMITH"
    assert bt.surname("MARY JONES, CFP") == "JONES"
    assert bt.surname("Cher") == ""
    assert bt.surname("") == ""


def test_branch_groups_only_big_firms_and_current_jobs():
    reps = [rep(str(i), [("BIG", "2020-01-01", None)], {"BIG": ("Denver ", "co")}) for i in range(3)]
    reps.append(rep("9", [("BIG", "2010-01-01", "2015-01-01"), ("SMALL", "2015-01-01", None)],
                    {"SMALL": ("DENVER", "CO")}))
    g = bt.branch_groups(reps, min_firm=3)
    assert list(g) == [("BIG", "DENVER", "CO")]
    assert sorted(g[("BIG", "DENVER", "CO")]) == ["0", "1", "2"]


def test_pair_signals():
    key = ("F", "DENVER", "CO")
    groups = {key: {"1": d("2020-02-01"), "2": d("2020-02-10"), "3": d("2015-01-01"), "4": d("2020-02-20"),
                    "5": d("2018-01-01")}}
    moves = [mv("1", "A", "F", "2020-01-31"), mv("2", "A", "F", "2020-02-09"),  # arrived together
             mv("1", "X", "A", "2012-05-01"), mv("2", "X", "A", "2012-05-20"),  # and once before
             mv("3", "Y", "Z", "2001-01-01"), mv("5", "Y", "Z", "2009-01-01")]  # same route, years apart
    names = {"1": "AL ONE", "2": "BO TWO", "3": "CY ZYXWV", "4": "DI QQQ", "5": "ED ZYXWV"}
    names.update({str(i): f"P{i} COMMON" for i in range(100, 200)})
    sig = bt.pair_signals(groups, moves, names)
    assert sig[(key, "1", "2")] == {"moved_together": 2}  # joined_together not double-counted for the move in
    assert sig[(key, "3", "5")] == {"surname": 1}
    assert sig[(key, "1", "4")] == {"joined_together": 1}
    assert sig[(key, "2", "4")] == {"joined_together": 1}
    assert (key, "3", "4") not in sig


def test_surname_ignored_when_chance_explains_it():
    key = ("F", "NYC", "NY")
    groups = {key: {str(i): date(2000 + i, 1, 1) for i in range(40)}}
    names = {str(i): f"X{i} UNIQ{i}" for i in range(40)}
    names["0"], names["1"] = "ANA TORRES", "EVA TORRES"
    names.update({str(i): "Z TORRES" for i in range(1000, 1100)})  # 102 Torreses among 140 reps
    sig = bt.pair_signals(groups, [], names)
    assert (key, "0", "1") not in sig


def test_mass_transfer_month_does_not_count_as_joined_together():
    key = ("F", "DENVER", "CO")
    groups = {key: {"1": d("2020-02-01"), "2": d("2020-02-03")}}
    sig = bt.pair_signals(groups, [], {}, mass_by_firm={"F": [lm.ym(d("2020-02-01"))]})
    assert sig == {}


def test_teams_in_branch_links_cap_and_split():
    C = collections.Counter
    pairs = {("1", "2"): C(moved_together=1), ("2", "3"): C(surname=1), ("4", "5"): C(joined_together=1)}
    teams, dropped = bt.teams_in_branch(pairs)
    assert teams == [["1", "2", "3"]] and dropped == 0  # joined_together alone never links
    chain = {(str(i), str(i + 1)): C(moved_together=1) for i in range(20)}  # one 21-person lift-out
    chain[("0", "1")] = C(moved_together=2)  # inside it, a pair that moved together twice
    teams, dropped = bt.teams_in_branch(chain, max_team=15)
    assert teams == [["0", "1"]] and dropped == 0
    big = {(str(i), str(i + 1)): C(moved_together=2) for i in range(20)}
    assert bt.teams_in_branch(big, max_team=15) == ([], 1)


def test_estimate_rows_confidence_and_dedup():
    groups = {("F", "DENVER", "CO"): {"1": d("2020-02-01"), "2": d("2020-02-10"), "3": d("2019-01-01"),
                                      "4": d("2010-01-01")},
              ("G", "DENVER", "CO"): {"1": d("2020-02-01"), "2": d("2020-02-10")},  # RIA twin of F: same pair
              ("F", "MIAMI", "FL"): {"7": d("2001-01-01"), "8": d("2005-01-01")}}
    moves = [mv("1", "A", "F", "2020-01-31"), mv("2", "A", "F", "2020-02-09")]
    names = {"1": "AL ONE", "2": "BO TWO", "3": "CY RARE", "4": "DI RARE", "7": "EL FAM", "8": "FO FAM"}
    names.update({f"x{i}": f"X{i} OTHER{i}" for i in range(1000)})  # the rest of the industry
    teams, members, dropped = bt.estimate(groups, moves, names, firm_names={"F": "FIRM F"})
    by = {t["team_id"]: t for t in teams}
    assert set(by) == {"F-1", "F-3", "F-7"}
    t = by["F-1"]
    assert (t["firm_name"], t["size"], t["branch_reps"], t["confidence"], t["signals"], t["together_since"]) == \
        ("FIRM F", 2, 4, "medium", "moved_together 1", "2020-02-10")
    assert by["F-3"]["confidence"] == "low" and by["F-3"]["signals"] == "surname 1"
    assert [m["crd"] for m in members if m["team_id"] == "F-3"] == ["4", "3"]  # by start at the firm
    assert all(m["links"] == 1 for m in members)


def test_high_confidence_needs_two_signals():
    C = collections.Counter
    _, conf, text, _ = bt.describe(["1", "2"], {("1", "2"): C(moved_together=1, surname=1)})
    assert conf == "high" and text == "moved_together 1; surname 1"
    _, conf, _, _ = bt.describe(["1", "2"], {("1", "2"): C(surname=1, joined_together=1)})
    assert conf == "medium"


def test_as_of_rolls_history_back():
    r = rep("1", [("A", "2010-01-01", "2020-01-01"), ("B", "2020-01-01", None)], {"B": ("X", "Y")})
    (past,) = bt.as_of([r], d("2019-06-01"))
    assert past.spells == [("A", d("2010-01-01"), None)] and past.branch == {}


def test_recovered_at_old_firm_before_the_move():
    reps = {c: rep(c, [("P", "2005-01-01", "2012-01-01"), ("A", "2012-01-15", "2020-01-01"),
                       ("B", "2020-01-05", None)]) for c in ("1", "2")}
    reps["3"] = rep("3", [("A", "2016-01-01", "2020-01-01"), ("B", "2020-01-05", None)])
    moves = {c: [mv(c, "P", "A", "2012-01-01"), mv(c, "A", "B", "2020-01-01")] for c in ("1", "2")}
    names = {"1": "A ONE", "2": "B TWO", "3": "C THREE"}
    assert bt.recovered(["1", "2", "3"], "A", d("2020-01-01"), reps, moves, names) == 2
    assert bt.recovered(["1", "3"], "A", d("2020-01-01"), reps, moves, names) == 0


def test_estimate_skips_reps_missing_from_people_roster():
    # a rep in the IAPD snapshot but no longer in the current people roster has no name: leave them out
    groups = {("F", "DENVER", "CO"): {"1": d("2020-02-01"), "2": d("2020-02-10"), "9": d("2020-02-05")}}
    moves = [mv("1", "A", "F", "2020-01-31"), mv("2", "A", "F", "2020-02-09"), mv("9", "A", "F", "2020-02-04")]
    names = {"1": "AL ONE", "2": "BO TWO"}
    teams, members, _ = bt.estimate(groups, moves, names)
    assert [m["crd"] for m in members] == ["1", "2"] and teams[0]["size"] == 2
    assert all(m["name"] for m in members)


def test_estimate_min_confidence_drops_surname_only_teams():
    groups = {("F", "DENVER", "CO"): {"1": d("2020-02-01"), "2": d("2020-02-10"), "3": d("2019-01-01"),
                                      "4": d("2010-01-01")}}
    moves = [mv("1", "A", "F", "2020-01-31"), mv("2", "A", "F", "2020-02-09")]
    names = {"1": "AL ONE", "2": "BO TWO", "3": "CY RARE", "4": "DI RARE"}
    names.update({f"x{i}": f"X{i} OTHER{i}" for i in range(1000)})
    teams, members, _ = bt.estimate(groups, moves, names, min_confidence="medium")
    assert [t["confidence"] for t in teams] == ["medium"]
    assert {m["crd"] for m in members} == {"1", "2"}
