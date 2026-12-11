"""Teams that move together.

From the IAPD job history in the latest snapshot (data/iapd/<date>/reps.jsonl.gz, from `iapd.py snapshot`):
voluntary moves (firm-level mass transfers excluded) are grouped by route (from firm -> to firm), and moves on the
same route within WINDOW_DAYS of the previous one (and MAX_SPAN_DAYS of the first) form a cluster. A cluster is a team when it has 2..MAX_TEAM
members and either they sit in the same branch city at the new firm (current employers only) or the new firm had
SMALL_FIRM or fewer registered people when they joined (two strangers rarely land at the same small firm within a
month).

  build --out data/teams/<date>
Outputs: teams.csv (team_id, route, dates, size, city, repeat = earlier teams sharing 2+ members),
team_members.csv (team_id, crd, name, moved).
"""
import argparse
import collections
import csv
import gzip
import json
import sys
import zipfile
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import iapd as lm  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WINDOW_DAYS = 31
MAX_SPAN_DAYS = 120  # a chain longer than this is several departures, not one team
MAX_TEAM = 25
SMALL_FIRM = 50


def clusters(moves, window_days=WINDOW_DAYS):
    """Moves on the same route chained while each is within window_days of the previous; 2+ moves only."""
    by = collections.defaultdict(list)
    for m in moves:
        by[(m.src, m.dst)].append(m)
    out = []
    for ms in by.values():
        ms.sort(key=lambda m: m.when)
        cur = [ms[0]]
        for m in ms[1:]:
            if (m.when - cur[-1].when).days <= window_days and (m.when - cur[0].when).days <= MAX_SPAN_DAYS:
                cur.append(m)
            else:
                out.append(cur)
                cur = [m]
        out.append(cur)
    return [c for c in out if len({m.crd for m in c}) >= 2]


def is_team(cluster, branch, dst_size):
    """(city, state) of the shared branch, ("", "") for a small destination firm, None if not a team."""
    crds = {m.crd for m in cluster}
    if len(crds) > MAX_TEAM:
        return None
    dst = cluster[0].dst
    places = collections.Counter(branch.get(c, {}).get(dst) for c in crds)
    places.pop(None, None)
    if places:
        place, n = places.most_common(1)[0]
        if n >= 2 and place[0]:
            return place
    if dst_size <= SMALL_FIRM:
        return ("", "")
    return None


def repeats(teams):
    """{team_id: number of earlier teams sharing 2+ members}."""
    out = {}
    for i, t in enumerate(sorted(teams, key=lambda t: t["last"])):
        out[t["id"]] = 0
        for u in sorted(teams, key=lambda t: t["last"])[:i]:
            if len(t["members"] & u["members"]) >= 2:
                out[t["id"]] += 1
    return out


def org_names(feed_zip):
    names = {}
    with zipfile.ZipFile(feed_zip) as zf:
        for n in zf.namelist():
            for _, el in ET.iterparse(zf.open(n)):
                if el.tag in ("CrntEmp", "PrevRgstn") and el.get("orgPK"):
                    names.setdefault(el.get("orgPK"), (el.get("orgNm") or "").strip())
                elif el.tag == "Indvl":
                    el.clear()
    return names


def build(out, snap_dir=None):
    snap_dir = Path(snap_dir) if snap_dir else lm.latest_snapshot_dir()
    with gzip.open(snap_dir / "reps.jsonl.gz", "rt") as fh:
        reps = [r for line in fh if (r := lm.rep_from_json(json.loads(line)))]
    hist = lm.History(reps)
    print(f"{snap_dir.name}: {len(reps):,} reps, {len(hist.voluntary):,} voluntary moves", flush=True)
    branch = {r.crd: r.branch for r in reps}
    feed = sorted(ROOT.glob("data/raw/*/iapd_individuals__*.zip"))[-1]
    names = org_names(feed)
    people_path = ROOT / "data" / "events" / "snapshot" / "people.json.gz"
    people = json.load(gzip.open(people_path, "rt")) if people_path.exists() else {}
    teams, members = [], []
    for c in clusters(hist.voluntary):
        dst_size = hist.headcount(c[0].dst, lm.ym(c[0].when) - 1)
        place = is_team(c, branch, dst_size)
        if place is None:
            continue
        crds = sorted({m.crd for m in c}, key=int)
        tid = f"{c[0].src}-{c[0].dst}-{c[0].when.isoformat()}"
        teams.append({"id": tid, "members": set(crds), "last": max(m.when for m in c), "first": min(m.when for m in c),
                      "src": c[0].src, "dst": c[0].dst, "city": place[0], "state": place[1], "dst_size": dst_size})
        for m in sorted(c, key=lambda m: m.when):
            members.append({"team_id": tid, "crd": m.crd, "name": people.get(m.crd, {}).get("name", ""),
                            "moved": m.when.isoformat()})
    rep = repeats(teams)
    rows = [{"team_id": t["id"], "from_crd": t["src"], "from_name": names.get(t["src"], ""), "to_crd": t["dst"],
             "to_name": names.get(t["dst"], ""), "first_move": t["first"].isoformat(),
             "last_move": t["last"].isoformat(), "size": len(t["members"]), "city": t["city"], "state": t["state"],
             "to_firm_size": t["dst_size"], "repeat": rep[t["id"]]} for t in teams]
    rows.sort(key=lambda r: r["last_move"], reverse=True)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("teams.csv", rows), ("team_members.csv", members)):
        with open(out / name, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(data[0]))
            w.writeheader()
            w.writerows(data)
    by_year = collections.Counter(r["last_move"][:4] for r in rows)
    summary = {"built": date.today().isoformat(), "snapshot": snap_dir.name, "teams": len(rows),
               "members": len(members), "repeat_teams": sum(r["repeat"] > 0 for r in rows),
               "by_year": dict(sorted(by_year.items()))}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    b.add_argument("--snapshot", help="IAPD snapshot dir (default: newest)")
    a = ap.parse_args(argv)
    build(a.out, a.snapshot)


if __name__ == "__main__":
    main()
