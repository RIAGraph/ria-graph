import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import iapd as lm
import teams as tm


def mv(crd, src, dst, d):
    return lm.Move(crd, src, dst, date.fromisoformat(d))


def test_cluster_same_route_within_window():
    moves = [mv("1", "A", "B", "2024-01-10"), mv("2", "A", "B", "2024-01-30"), mv("3", "A", "B", "2024-02-25"),
             mv("4", "A", "B", "2024-09-01"),  # too late: alone
             mv("5", "A", "C", "2024-01-10")]  # other destination
    cl = tm.clusters(moves, window_days=31)
    assert sorted(sorted(m.crd for m in c) for c in cl) == [["1", "2", "3"]]
    chain = [mv(str(i), "A", "B", f"2024-{1 + i:02d}-01") for i in range(8)]  # monthly for 8 months
    assert [len(c) for c in tm.clusters(chain)] == [4, 4]  # split once 120 days past the first (2024 is a leap year)


def test_team_filter_branch_or_small_destination():
    c = [mv("1", "A", "B", "2024-01-10"), mv("2", "A", "B", "2024-01-20")]
    branch = {"1": {"B": ("DENVER", "CO")}, "2": {"B": ("DENVER", "CO")}}
    assert tm.is_team(c, branch, dst_size=5000) == ("DENVER", "CO")
    branch2 = {"1": {"B": ("DENVER", "CO")}, "2": {"B": ("MIAMI", "FL")}}
    assert tm.is_team(c, branch2, dst_size=5000) is None  # big firm, different cities: coincidence
    assert tm.is_team(c, branch2, dst_size=20) == ("", "")  # small destination: a team
    big = [mv(str(i), "A", "B", "2024-01-10") for i in range(30)]
    assert tm.is_team(big, {}, dst_size=20) is None  # too big: a firm-level transfer


def test_repeat_moves_together():
    t1 = {"id": "t1", "members": {"1", "2", "3"}, "last": date(2019, 1, 1)}
    t2 = {"id": "t2", "members": {"1", "2", "9"}, "last": date(2024, 1, 1)}
    t3 = {"id": "t3", "members": {"3", "7"}, "last": date(2024, 6, 1)}
    r = tm.repeats([t1, t2, t3])
    assert r == {"t1": 0, "t2": 1, "t3": 0}
