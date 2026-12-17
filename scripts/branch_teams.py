"""Estimated advisor teams inside broker-dealers, wirehouses and large RIAs (an ESTIMATE, not a filed fact).

No public filing names wealth-management teams. This script infers likely teams from the IAPD job history in the
latest snapshot (data/iapd/<date>/reps.jsonl.gz, from `iapd.py snapshot`) and rep names
(data/events/snapshot/people.json.gz). Reps are candidates for the same team when they sit at the same current firm
and branch (city + state), and a pair is linked by:
  moved_together   they moved between the same two firms within WINDOW_DAYS of each other (voluntary moves only,
                   firm-level mass transfers excluded), counted once per route; weight 2 per route, up to 2 routes
  surname          same last name (family teams), only when chance would explain it rarely: (reps with that surname)
                   x (reps in the branch) / (all reps) < SURNAME_CHANCE, so two Torreses in a 2,000-rep Manhattan
                   office don't count but two Phelans in a 37-rep office do; weight 2
  joined_together  started at the current firm within WINDOW_DAYS of each other, not in a mass-transfer month and
                   not already moved_together into it (hire classes do this too, so alone it never links); weight 1
A pair with score >= 2 is linked; a team is a connected group of linked reps in one branch. Groups over MAX_TEAM are
re-split keeping only pairs with score >= 3, and dropped if still too big (a 40-person block is a branch, not a team).
Only firms with MIN_FIRM or more current reps are scanned: at a smaller firm the firm itself is the team.

confidence: high = some pair has score >= 4 (moved together twice, or family that also moved together);
medium = a pair moved together once, or family that joined together; low = surname only.

  build --out data/branch_teams/<date> [--snapshot data/iapd/<date>] [--data data]
  validate --out data/branch_teams/<date> [--data data]   (recovery of known lift-outs, see validate())
Outputs: branch_teams.csv (team_id, firm_crd, firm_name, branch_city, branch_state, size, branch_reps, score,
confidence, signals, together_since), branch_team_members.csv (team_id, crd, name, start, links), summary.json.
"""
import argparse
import collections
import csv
import gzip
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import iapd as lm  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WINDOW_DAYS = 31
MIN_TEAM, MAX_TEAM = 2, 15
MIN_FIRM = 50
SURNAME_CHANCE = 0.05  # expected same-surname colleagues by chance above this: the shared name says nothing
WEIGHTS = {"moved_together": 2, "surname": 2, "joined_together": 1}
LINK, TIGHT, HIGH = 2, 3, 4
SUFFIX = {"JR", "SR", "II", "III", "IV", "V", "CFP", "CPA", "MBA", "ESQ", "PHD", "CFA", "CHFC", "CLU", "MD"}


def surname(name):
    toks = [t for t in re.split(r"[\s,.]+", (name or "").upper()) if t]
    while toks and toks[-1] in SUFFIX:
        toks.pop()
    return toks[-1] if len(toks) >= 2 else ""


def branch_groups(reps, min_firm=MIN_FIRM):
    """{(firm, city, state): {crd: start at firm}} for current jobs at firms with min_firm+ current reps."""
    size = collections.Counter(f for r in reps for f, _, e in r.spells if e is None)
    out = collections.defaultdict(dict)
    for r in reps:
        for f, b, e in r.spells:
            if e is None and size[f] >= min_firm and r.branch.get(f) and r.branch[f][0]:
                city, st = r.branch[f]
                key = (f, city.strip().upper(), (st or "").strip().upper())
                out[key][r.crd] = min(b, out[key].get(r.crd, b))
    return out


def _close_pairs(items, window):
    """Pairs (a, b) from [(crd, date)] whose dates are within window days."""
    items = sorted(items, key=lambda x: x[1])
    for i, (a, da) in enumerate(items):
        for b, db in items[i + 1:]:
            if (db - da).days > window:
                break
            if a != b:
                yield (a, b) if a < b else (b, a)


def pair_signals(groups, moves, names, mass_by_firm=None, window=WINDOW_DAYS, chance=SURNAME_CHANCE, sur_n=None):
    """{(key, a, b): {signal: n}} for pairs of reps sharing a branch key."""
    mass_by_firm = mass_by_firm or {}
    where = collections.defaultdict(set)  # crd -> branch keys
    for key, members in groups.items():
        for c in members:
            where[c].add(key)
    sig = collections.defaultdict(collections.Counter)
    routes = collections.defaultdict(list)
    for m in moves:
        if m.crd in where:
            routes[(m.src, m.dst)].append((m.crd, m.when))
    moved_into = set()
    for (src, dst), items in routes.items():
        for a, b in _close_pairs(items, window):
            for key in where[a] & where[b]:
                sig[(key, a, b)]["moved_together"] += 1
                if key[0] == dst:
                    moved_into.add((key, a, b))
    sur_n = sur_n or collections.Counter(surname(n) for n in names.values())
    total = max(len(names), 1)
    for key, members in groups.items():
        fam = collections.defaultdict(list)
        for c in members:
            s = surname(names.get(c, ""))
            if s and (sur_n[s] - 1) * len(members) / total < chance:
                fam[s].append(c)
        for cs in fam.values():
            cs.sort()
            for i, a in enumerate(cs):
                for b in cs[i + 1:]:
                    sig[(key, a, b)]["surname"] += 1
        mass = {d for d in mass_by_firm.get(key[0], [])}
        starts = [(c, d) for c, d in members.items() if lm.ym(d) not in mass]
        for a, b in _close_pairs(starts, window):
            if (key, a, b) not in moved_into:
                sig[(key, a, b)]["joined_together"] += 1
    return sig


CAPS = {"moved_together": 2, "surname": 1, "joined_together": 1}


def score(s, kinds=CAPS):
    return sum(WEIGHTS[k] * min(s.get(k, 0), CAPS[k]) for k in kinds)


def components(edges):
    """Connected components of an undirected edge list, as sorted lists."""
    adj = collections.defaultdict(set)
    for a, b in edges:
        adj[a].add(b)
        adj[b].add(a)
    seen, out = set(), []
    for n in sorted(adj):
        if n in seen:
            continue
        stack, comp = [n], []
        seen.add(n)
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in adj[x] - seen:
                seen.add(y)
                stack.append(y)
        out.append(sorted(comp, key=lambda c: (len(c), c)))
    return out


def teams_in_branch(pairs, max_team=MAX_TEAM):
    """pairs: {(a, b): signal Counter} within one branch -> (list of member lists, oversize groups dropped)."""
    linked = [(a, b) for (a, b), s in pairs.items() if score(s) >= LINK]
    out, dropped = [], 0
    for comp in components(linked):
        if len(comp) <= max_team:
            out.append(comp)
            continue
        cs = set(comp)
        tight = [(a, b) for (a, b), s in pairs.items() if score(s) >= TIGHT and a in cs and b in cs]
        for sub in components(tight):
            if len(sub) <= max_team:
                out.append(sub)
            else:
                dropped += 1
    return [c for c in out if len(c) >= MIN_TEAM], dropped


def describe(members, pairs):
    """(score, confidence, signals text, links per member) for one team."""
    ms = set(members)
    inside = {k: s for k, s in pairs.items() if k[0] in ms and k[1] in ms and score(s) >= LINK}
    best = max((score(s) for s in inside.values()), default=0)
    kinds = collections.Counter()
    links = collections.Counter()
    for (a, b), s in inside.items():
        links[a] += 1
        links[b] += 1
        for k in s:
            kinds[k] += 1
    if best >= HIGH:
        conf = "high"
    elif best >= TIGHT or kinds["moved_together"]:
        conf = "medium"
    else:
        conf = "low"
    text = "; ".join(f"{k} {kinds[k]}" for k in ("moved_together", "surname", "joined_together") if kinds[k])
    return sum(score(s) for s in inside.values()), conf, text, links


CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def estimate(groups, moves, names, mass_by_firm=None, firm_names=None, max_team=MAX_TEAM, min_confidence="low"):
    """(team rows, member rows, oversize groups dropped). Reps missing from `names` (in the IAPD snapshot but not in
    the current people roster) are left out; teams below min_confidence are dropped."""
    firm_names = firm_names or {}
    groups = {k: {c: t for c, t in v.items() if names.get(c)} for k, v in groups.items()}
    by_key = collections.defaultdict(dict)
    for (key, a, b), s in pair_signals(groups, moves, names, mass_by_firm).items():
        by_key[key][(a, b)] = s
    teams, members, dropped = [], [], 0
    seen = set()  # the same people at a BD and its RIA twin: keep one team
    for key in sorted(by_key):
        found, d = teams_in_branch(by_key[key], max_team)
        dropped += d
        for comp in found:
            sig = frozenset(comp)
            if sig in seen:
                continue
            seen.add(sig)
            firm, city, st = key
            total, conf, text, links = describe(comp, by_key[key])
            if CONFIDENCE_RANK[conf] < CONFIDENCE_RANK[min_confidence]:
                continue
            starts = groups[key]
            tid = f"{firm}-{min(comp, key=int)}"
            teams.append({"team_id": tid, "firm_crd": firm, "firm_name": firm_names.get(firm, ""),
                          "branch_city": city, "branch_state": st, "size": len(comp), "branch_reps": len(starts),
                          "score": total, "confidence": conf, "signals": text,
                          "together_since": max(starts[c] for c in comp).isoformat()})
            for c in sorted(comp, key=lambda c: (starts[c], int(c))):
                members.append({"team_id": tid, "crd": c, "name": names.get(c, ""), "start": starts[c].isoformat(),
                                "links": links[c]})
    return teams, members, dropped


def _load(snap_dir, data=None):
    data = Path(data) if data else ROOT / "data"
    snap_dir = Path(snap_dir) if snap_dir else sorted(p for p in (data / "iapd").glob("20*")
                                                     if (p / "reps.jsonl.gz").exists())[-1]
    with gzip.open(snap_dir / "reps.jsonl.gz", "rt") as fh:
        reps = [r for line in fh if (r := lm.rep_from_json(json.loads(line)))]
    people_path = data / "events" / "snapshot" / "people.json.gz"
    people = json.load(gzip.open(people_path, "rt")) if people_path.exists() else {}
    firms_path = data / "events" / "snapshot" / "firms.json.gz"
    firms = json.load(gzip.open(firms_path, "rt")) if firms_path.exists() else {}
    names = {c: p.get("name", "") for c, p in people.items()}
    firm_names = {c: f.get("name", "") for c, f in firms.items()}
    for p in people.values():
        for fc, (_, fname) in p.get("cur", {}).items():
            firm_names.setdefault(fc, fname)
    return snap_dir, reps, names, firm_names


def _write(path, rows, cols):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


TEAM_COLS = ["team_id", "firm_crd", "firm_name", "branch_city", "branch_state", "size", "branch_reps", "score",
             "confidence", "signals", "together_since"]
MEMBER_COLS = ["team_id", "crd", "name", "start", "links"]


def build(out, snap_dir=None, data=None, min_confidence="medium"):
    snap_dir, reps, names, firm_names = _load(snap_dir, data)
    hist = lm.History(reps)
    groups = branch_groups(reps)
    teams, members, dropped = estimate(groups, hist.voluntary, names, hist.mass_by_firm, firm_names,
                                      min_confidence=min_confidence)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    teams.sort(key=lambda t: (t["firm_crd"], t["branch_state"], t["branch_city"], t["team_id"]))
    _write(out / "branch_teams.csv", teams, TEAM_COLS)
    _write(out / "branch_team_members.csv", members, MEMBER_COLS)
    summary = {"built": date.today().isoformat(), "snapshot": snap_dir.name, "teams": len(teams),
               "members": len(members), "oversize_dropped": dropped, "min_confidence": min_confidence,
               "by_size": dict(sorted(collections.Counter(t["size"] for t in teams).items())),
               "by_confidence": dict(collections.Counter(t["confidence"] for t in teams)),
               "top_firms": collections.Counter(t["firm_name"] or t["firm_crd"] for t in teams).most_common(15)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return summary


def as_of(reps, when):
    """The job history as it stood on `when`: spells started after it removed, later ends reopened. No branches
    (IAPD gives a branch only for current jobs), so callers group by firm."""
    out = []
    for r in reps:
        sp = [(f, b, None if e is None or e > when else e) for f, b, e in r.spells if b <= when]
        if sp:
            out.append(lm.Rep(r.crd, sp, r.first, r.exams, {}))
    return out


def recovered(team_members, src, when, reps_by_crd, moves_by_crd, names, sur_n=None, window=WINDOW_DAYS):
    """Would the pre-move history (as of the day before `when`) link 2+ of these members at firm `src`?
    Branches are unknown in the past, so all of src is one group and joined_together is left out (at a
    10,000-rep firm a shared start date says nothing). Returns the number of members linked."""
    day = when - timedelta(days=1)
    pre = as_of([reps_by_crd[c] for c in team_members if c in reps_by_crd], day)
    key = (src, "", "")
    group = {r.crd: min(b for f, b, e in r.spells if f == src and e is None)
             for r in pre if any(f == src and e is None for f, _, e in r.spells)}
    if len(group) < 2:
        return 0
    early = [m for c in group for m in moves_by_crd.get(c, []) if m.when <= day]
    sig = pair_signals({key: group}, early, names, window=window, sur_n=sur_n)
    linked = [(a, b) for (_, a, b), s in sig.items() if score(s, ("moved_together", "surname")) >= LINK]
    return max((len(c) for c in components(linked)), default=0)


def validate(out, snap_dir=None, data=None):
    """Known lift-outs (data/teams/<newest>/): share recovered at their old firm before they moved, plus how many
    still-together lift-outs show up at their new firm. Writes validation.json next to the build."""
    snap_dir, reps, names, _ = _load(snap_dir, data)
    hist = lm.History(reps)
    by_crd = {r.crd: r for r in reps}
    moves_by_crd = collections.defaultdict(list)
    for m in hist.voluntary:
        moves_by_crd[m.crd].append(m)
    sur_n = collections.Counter(surname(n) for n in names.values())
    tdir = sorted((Path(data) if data else ROOT / "data").joinpath("teams").glob("20*"))[-1]
    mem = collections.defaultdict(list)
    with open(tdir / "team_members.csv") as fh:
        for r in csv.DictReader(fh):
            mem[r["team_id"]].append(r["crd"])
    with open(tdir / "teams.csv") as fh:
        known = list(csv.DictReader(fh))
    n = hit = 0
    for t in known:
        n += 1
        if recovered(mem[t["team_id"]], t["from_crd"], date.fromisoformat(t["first_move"]), by_crd,
                     moves_by_crd, names, sur_n) >= 2:
            hit += 1
    est = Path(out)
    bt_members = collections.defaultdict(set)
    firm_of = {}
    with open(est / "branch_team_members.csv") as fh:
        for r in csv.DictReader(fh):
            bt_members[r["crd"]].add(r["team_id"])
    with open(est / "branch_teams.csv") as fh:
        for r in csv.DictReader(fh):
            firm_of[r["team_id"]] = r["firm_crd"]
    intact = found = 0
    for t in known:
        still = [c for c in mem[t["team_id"]] if c in by_crd and
                 any(f == t["to_crd"] and e is None for f, _, e in by_crd[c].spells)]
        if len(still) < 2 or int(t.get("to_firm_size") or 0) < MIN_FIRM:  # small firms aren't scanned
            continue
        intact += 1
        tids = collections.Counter(tid for c in still for tid in bt_members[c] if firm_of.get(tid) == t["to_crd"])
        if tids and tids.most_common(1)[0][1] >= 2:
            found += 1
    res = {"known_teams": n, "recovered_at_old_firm": hit, "recovered_share": round(hit / n, 3) if n else None,
           "still_together_at_scanned_new_firm": intact, "found_at_new_firm": found,
           "found_share": round(found / intact, 3) if intact else None, "teams_source": tdir.name}
    (est / "validation.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "validate"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.add_argument("--snapshot", help="IAPD snapshot dir (default: newest <data>/iapd/20*)")
        p.add_argument("--data", help="data root holding iapd/, events/snapshot/, teams/ (default: ./data)")
        if name == "build":
            p.add_argument("--min-confidence", choices=["low", "medium", "high"], default="medium",
                           help="drop teams below this (default medium: surname-only teams stay out)")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        build(a.out, a.snapshot, a.data, a.min_confidence)
    else:
        validate(a.out, a.snapshot, a.data)


if __name__ == "__main__":
    main()
