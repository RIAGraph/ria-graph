"""The questions agents ask, as plain functions over a read-only DuckDB connection. The MCP server wraps these."""

import csv
import datetime as dt
import decimal
import json
import re
from pathlib import Path

NOTES = ("crd = CRD number (text) of a firm or a rep; firm_crd/from_crd/to_crd are firms, subject_crd is the rep "
         "(or firm) an event is about. Columns ending _m are $ millions, _b $ billions, _k $ thousands; other money "
         "columns are dollars. In adv_* tables year='current' is the live Form ADV filing. Dates are ISO "
         "(YYYY-MM-DD). as_of is the dataset date (when the data was refreshed), not when a fact happened: report "
         "each fact with its own date (firms.last_filed, aum_reports.as_of/filed, events.date = the day a change "
         "showed up in the feed, f13 period, adv_* filed).")

# The join paths an agent would otherwise find by trial queries. Every table.column here is checked against the
# release in tests/test_joins_and_dates.py.
JOINS = (
    "Joins (all ids are text): reps: people.crd = employment.crd, employment.firm_crd = firms.crd "
    '(employment."end" is null = current job). Most firm tables (adv_*, aum_*, f13_quarters, f13_positions, form_crs, '
    "brochure_*, firm_disclosures, f5500_ria_plans) join on crd = firms.crd; rep tables (rep_*) on crd = people.crd. "
    "Moves: team_members.team_id = teams.team_id, team_members.crd = people.crd, teams.from_crd/to_crd = firms.crd; "
    "events.subject_crd is the rep (or the firm, for firm events), events.firm_crd and events.from_crd are firms. "
    "13F: f13_filers.cik = the SEC filer, f13_filers.crd = firms.crd. Form D: formd_offerings.cik = "
    "formd_issuer_ria.cik, formd_issuer_ria.ria_crd = firms.crd, formd_people.cik = formd_offerings.cik, "
    "formd_recipients.offering_id = formd_offerings.offering_id, formd_recipients.rep_crd = people.crd. 401(k): "
    "f5500_providers.ack_id = f5500_plans.ack_id, f5500_providers.crd = firms.crd. Deals: deals.target_crd / "
    "deals.acquirer_crd = firms.crd. Other: bank_trust_quarters.rssd = banks_trust.rssd; nonprofit_officers.ein and "
    "nonprofit_contractors.ein = nonprofits.ein, nonprofit_contractors.crd = firms.crd; "
    "producer_appointments.npn = producers.npn, producers.crd = people.crd.")


def _clean(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    return v


def _rows(con, sql, params=()):
    cur = con.execute(sql, list(params))
    names = [d[0] for d in cur.description]
    return [{n: _clean(v) for n, v in zip(names, r)} for r in cur.fetchall()]


def _one(con, sql, params=()):
    r = _rows(con, sql, params)
    return r[0] if r else None


def _has(con, table):
    return con.execute("select count(*) from information_schema.tables where table_name = ?", [table]).fetchone()[0]


def _has_cols(con, table, cols):
    have = {r[0] for r in con.execute("select column_name from information_schema.columns where table_name = ?",
                                      [table]).fetchall()}
    return set(cols) <= have


def as_of(con):
    r = con.execute("select value from _meta where key = 'as_of'").fetchone()
    return r[0] if r else None


_TYPES = {"VARCHAR": "text", "DATE": "date", "BOOLEAN": "bool", "TIMESTAMP": "date"}


def _short_type(t):
    return _TYPES.get(t, "num" if t.split("(")[0] in {"DOUBLE", "BIGINT", "INTEGER", "DECIMAL", "FLOAT", "HUGEINT",
                                                       "SMALLINT", "TINYINT", "UBIGINT", "UINTEGER"} else t.lower())


def describe_tables(con, table=None):
    """Compact on purpose: agents read this before writing SQL, so every character costs response time."""
    where, p = ("where name = ?", [table]) if table else ("", [])
    tables = []
    for t in _rows(con, f"select name, rows, description from _tables {where} order by name", p):
        cols = con.execute("select column_name, data_type from information_schema.columns where table_name = ? "
                           "order by ordinal_position", [t["name"]]).fetchall()
        t["columns"] = ", ".join(f"{c} {_short_type(ty)}" for c, ty in cols)
        tables.append(t)
    return {"as_of": as_of(con), "notes": NOTES + " " + JOINS, "tables": tables}


def sql(con, query, limit=200):
    """Run one read-only SELECT. Returns at most `limit` rows (max 2000)."""
    limit = max(1, min(int(limit), 2000))
    try:
        cur = con.execute(query)
        if cur.description is None:
            return {"error": "statement returned no rows; only SELECT queries are useful here"}
        names = [d[0] for d in cur.description]
        got = cur.fetchmany(limit + 1)
    except Exception as e:  # noqa: BLE001 - every DuckDB error goes back to the agent as text
        return {"error": f"{type(e).__name__}: {e}"}
    rows = [{n: _clean(v) for n, v in zip(names, r)} for r in got[:limit]]
    return {"columns": names, "rows": rows, "truncated": len(got) > limit}



_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_cell(v):
    """A CSV cell. Text that a spreadsheet would read as a formula (filer-supplied names, URLs, notes) gets a leading
    apostrophe, so opening the export in Excel or Sheets can't run it (OWASP CSV injection). Numbers stay numbers."""
    if v is None:
        return ""
    v = _clean(v)
    return "'" + v if isinstance(v, str) and v.startswith(_FORMULA_START) else v


def _write_csv(fh, names, cur, max_rows=None):
    """Write the rows; with max_rows, stop there. Returns (rows written, whether rows were left out)."""
    w = csv.writer(fh)
    w.writerow(names)
    n = 0
    while batch := cur.fetchmany(10_000 if max_rows is None else max(1, min(10_000, max_rows + 1 - n))):
        if max_rows is not None and n + len(batch) > max_rows:
            w.writerows([csv_cell(v) for v in r] for r in batch[: max_rows - n])
            return max_rows, True
        w.writerows([csv_cell(v) for v in r] for r in batch)
        n += len(batch)
    return n, False


def export_csv(con, query, path=None, name=None, stream=None, max_rows=None):
    """Write every row of a read-only SELECT to a CSV (for Clay, Apollo, Sheets, Excel). No row cap: the result goes
    to a file, not the chat. Default path: ~/.riagraph/exports/<time>-<name>.csv; `stream` (e.g. stdout) instead."""
    from riagraph import data
    try:
        cur = con.execute(query)
        if cur.description is None:
            return {"error": "statement returned no rows; only SELECT queries can be exported"}
        names = [d[0] for d in cur.description]
        if stream is not None:
            n, cut = _write_csv(stream, names, cur, max_rows)
            return {"as_of": as_of(con), "path": None, "rows": n, "truncated": cut, "columns": names}
        if path is None:
            slug = re.sub(r"[^a-z0-9]+", "-", (name or "export").lower()).strip("-")[:60] or "export"
            path = data.home() / "exports" / f"{dt.datetime.now():%Y-%m-%d-%H%M%S}-{slug}.csv"
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            n, cut = _write_csv(fh, names, cur, max_rows)
    except Exception as e:  # noqa: BLE001
        if path is not None:
            Path(path).unlink(missing_ok=True)
        return {"error": f"{type(e).__name__}: {e}"}
    return {"as_of": as_of(con), "path": str(path), "rows": n, "truncated": cut, "columns": names}

# each firm's newest adv_items row ('current' sorts after any year)
LATEST_TAGS = ("select crd, tags from adv_items qualify row_number() over (partition by crd order by "
               "(year = 'current') desc, year desc) = 1")


def search_firms(con, name=None, state=None, city=None, kind=None, min_aum_m=None, max_aum_m=None, tag=None,
                 limit=25):
    where, p = [], []
    if name:
        where.append("name ilike ?")
        p.append(f"%{name}%")
    if state:
        where.append("upper(state) = ?")
        p.append(state.upper())
    if city:
        where.append("upper(city) = ?")
        p.append(city.upper())
    if kind:
        where.append("kind = ?")
        p.append(kind.lower())
    if min_aum_m is not None:
        where.append("aum_m >= ?")
        p.append(min_aum_m)
    if max_aum_m is not None:
        where.append("aum_m <= ?")
        p.append(max_aum_m)
    tags, themes = _has(con, "adv_items"), _has(con, "brochure_themes")
    if tag:
        if not (tags or themes):
            return {"error": "firm tags (adv_items) are not in this release"}
        # Form ADV tags match by substring; brochure themes only by whole theme name ('insurance' must not pull in
        # every firm whose brochure mentions insurance planning)
        conds = []
        if tags:
            conds.append("t.tags ilike ?")
            p.append(f"%{tag.strip()}%")
        if themes:
            conds.append("list_contains(string_split(lower(coalesce(b.themes, '')), ';'), ?)")
            p.append(tag.strip().lower())
        where.append(f"({' or '.join(conds)})")
    limit = max(1, min(int(limit), 500))
    w = f"where {' and '.join(where)}" if where else ""
    src = "firms"
    cols = "crd, name, kind, aum_m, advisors, staff, city, state, website, last_filed"
    if tags:
        src += f" left join ({LATEST_TAGS}) t using (crd)"
        cols += ", t.tags"
    if themes:
        src += " left join (select crd, themes from brochure_themes) b using (crd)"
        cols += ", b.themes"
    firms = _rows(con, f"select {cols} from {src} {w} order by aum_m desc nulls last, name limit {limit}", p)
    total = con.execute(f"select count(*) from {src} {w}", p).fetchone()[0]
    return {"as_of": as_of(con), "total": total, "firms": firms}


def _sec_actions(con, col, crd):
    """SEC enforcement releases matched to a firm (col='firm_crd') or rep (col='crd'), newest first."""
    role = "and m.role = 'respondent'" if _has_cols(con, "sec_action_matches", ["role"]) else ""
    return _rows(con, f"""select a.date, a.kind, a.release_no, a.title, a.url, m.method from sec_action_matches m
        join sec_actions a using (release_no) where m.{col} = ? {role} order by a.date desc limit 25""", [crd])


def _sec_mentions(con, col, crd):
    if not _has_cols(con, "sec_action_matches", ["role"]):
        return 0
    return con.execute(f"select count(*) from sec_action_matches where {col} = ? and role = 'mentioned'",
                       [crd]).fetchone()[0]


def firm_profile(con, crd):
    crd = str(crd)
    firm = _one(con, "select * from firms where crd = ?", [crd])
    if not firm:
        return {"error": f"no firm with CRD {crd}"}
    out = {"as_of": as_of(con), "firm": firm}

    def latest_year(table, extra=""):
        # the live filing ('current') wins; otherwise the newest year on file
        return (f"select * exclude (crd) from {table} where crd = ? and year = (select coalesce(max(case when "
                f"year = 'current' then 'current' end), max(year)) from {table} where crd = ?) {extra}")

    if _has(con, "adv_owners"):
        out["owners"] = _rows(con, latest_year("adv_owners", "order by schedule, name"), [crd, crd])
    if _has(con, "adv_owner_changes"):
        out["owner_changes"] = _rows(con, "select year, change, name, code from adv_owner_changes where crd = ? "
                                          "order by year desc limit 20", [crd])
    if _has(con, "adv_custodians"):
        out["custodians"] = _rows(con, latest_year("adv_custodians", "order by amount desc nulls last"), [crd, crd])
    if _has(con, "adv_private_funds"):
        out["private_funds"] = _rows(con, latest_year("adv_private_funds", "order by gav desc nulls last limit 25"),
                                     [crd, crd])
    if _has(con, "adv_items"):
        out["services"] = _one(con, latest_year("adv_items"), [crd, crd])
    if _has(con, "adv_wrap_programs"):
        out["wrap_programs"] = _rows(con, latest_year("adv_wrap_programs"), [crd, crd])
    if _has(con, "adv_successions"):
        out["acquisitions"] = _rows(con, "select year, acquired_firm, acquired_crd from adv_successions where crd = ? "
                                         "order by year desc", [crd])
    if _has(con, "firm_lei"):
        lei = _one(con, "select lei, method, gleif_status from firm_lei where crd = ?", [crd])
        if lei:
            out["lei"] = lei
    if _has(con, "broker_dealers"):
        bd = _one(con, "select sec_number, cik, name, crd_match from broker_dealers where crd = ?", [crd])
        if bd:
            out["broker_dealer"] = bd
    if _has(con, "bd_affiliations"):
        out["affiliated_broker_dealers"] = _rows(con, "select bd_sec_number, bd_crd, bd_name, bd_active from "
                                                      "bd_affiliations where ria_crd = ? order by bd_name", [crd])
    if _has(con, "deals"):
        out["deals"] = _rows(con, """
            select case when target_crd = ? then 'target' else 'acquirer' end as role, date, kind, target_crd,
                   target_name, target_aum_m, acquirer_name, acquirer_crd, confidence, evidence
            from deals where (target_crd = ? or acquirer_crd = ?) and confidence <> 'low'
            order by date desc limit 25""", [crd, crd, crd])
    if _has(con, "aum_nowcast"):
        out["aum_nowcast"] = _one(con, "select * exclude (crd, name, state) from aum_nowcast where crd = ?", [crd])
    if _has(con, "aum_ratios"):
        out["ratios"] = _one(con, "select * exclude (crd, name, state) from aum_ratios where crd = ?", [crd])
    if _has(con, "aum_growth"):
        out["organic_growth"] = _rows(con, 'select "from", "to", start_aum_m, end_aum_m, organic_pct, organic_m, '
                                           'organic_pctile from aum_growth where crd = ? order by "to" desc limit 8',
                                      [crd])
    if _has(con, "f13_quarters"):
        out["holdings_13f"] = _rows(con, "select period, value_m, positions, etf_share, top_families, top_holdings "
                                         "from f13_quarters where crd = ? order by period desc limit 4", [crd])
    if _has_cols(con, "f13_positions", ["ticker", "prev_value", "prev_shares", "status", "prev_period"]):
        out["top_positions_13f"] = _rows(con, """
            select coalesce(nullif(ticker, ''), trim(issuer || ' ' || coalesce(class, ''))) as name, ticker, issuer,
                   class, kind, round(value / 1e6, 2) as value_m, round(prev_value / 1e6, 2) as prev_value_m,
                   case when prev_shares > 0 then round(shares / prev_shares - 1, 4) end as shares_change_pct, status
            from f13_positions where crd = ? and status <> 'closed' order by value desc limit 10""", [crd])
        ch = _one(con, """select max(period) as period, max(prev_period) as prev_period,
                count(*) filter (status = 'new') as new, count(*) filter (status = 'increased') as increased,
                count(*) filter (status = 'decreased') as decreased,
                count(*) filter (status = 'unchanged') as unchanged, count(*) filter (status = 'closed') as closed
            from f13_positions where crd = ?""", [crd])
        if ch and ch["period"]:
            out["position_changes_13f"] = ch
    if _has(con, "aum_reports"):
        hist = _rows(con, """
            with r as (select as_of, aum_m, clients, accounts from aum_reports where crd = ?
                       qualify row_number() over (partition by as_of order by filed desc nulls last) = 1)
            select as_of, aum_m, clients, accounts,
                   case when accounts > 0 then round(aum_m * 1000 / accounts, 1) end as avg_account_k,
                   round(clients / nullif(lag(clients) over w, 0) - 1, 4) as clients_change_pct,
                   round(aum_m / nullif(lag(aum_m) over w, 0) - 1, 4) as aum_change_pct
            from r window w as (order by as_of) order by as_of desc limit 6""", [crd])
        if hist:
            out["client_history"] = hist
    if _has(con, "f5500_ria_plans"):
        out["retirement_plans"] = _rows(con, "select * exclude (crd) from f5500_ria_plans where crd = ? "
                                             "order by year desc limit 5", [crd])
    if _has(con, "brochure_firm_year"):
        out["brochure"] = _one(con, "select * exclude (crd, firm_name) from brochure_firm_year where crd = ? "
                                    "order by year desc limit 1", [crd])
    if _has(con, "brochure_themes"):
        bt = _one(con, "select year, date, themes, evidence from brochure_themes where crd = ?", [crd])
        if bt:
            try:
                ev = json.loads(bt["evidence"] or "{}")
            except ValueError:
                ev = {}
            bt["themes"] = [t for t in (bt["themes"] or "").split(";") if t]
            bt["evidence"] = {k: v if len(v) <= 300 else v[:297] + "..." for k, v in ev.items()}
            out["brochure_themes"] = bt
    if _has(con, "form_crs"):
        crs = _one(con, "select * exclude (crd) from form_crs where crd = ?", [crd])
        if crs:
            fees = [k[4:].replace("_", "-") for k in list(crs) if k.startswith("fee_") and crs.pop(k)]
            conflicts = [k[9:].replace("_", " ").replace("third party", "third-party") for k in list(crs) if k.startswith("conflict_") and crs.pop(k)]
            for k in [k for k in crs if k.startswith(("fee_", "conflict_"))]:
                crs.pop(k)
            out["form_crs"] = {**crs, "fee_types": fees, "conflicts": conflicts}
    if _has(con, "employment"):
        out["current_people"] = con.execute('select count(distinct crd) from employment where firm_crd = ? and '
                                            '"end" is null', [crd]).fetchone()[0]
    if _has(con, "teams"):
        out["teams_joined"] = _rows(con, "select * from teams where to_crd = ? order by last_move desc limit 10", [crd])
        out["teams_lost"] = _rows(con, "select * from teams where from_crd = ? order by last_move desc limit 10",
                                  [crd])
    if _has(con, "firm_disclosures"):
        d = _one(con, "select * exclude (crd, types, items) , types, items from firm_disclosures where crd = ?", [crd])
        if d:
            d["types"] = d["types"].split("; ") if d["types"] else []
            d["items"] = d["items"].split("; ") if d["items"] else []
            d["details"] = f"https://adviserinfo.sec.gov/firm/summary/{crd}"
        out["disclosures"] = d or {}
    if _has(con, "sec_action_matches") and _has(con, "sec_actions"):
        out["sec_actions"] = _sec_actions(con, "firm_crd", crd)
        out["sec_actions_mentioned"] = _sec_mentions(con, "firm_crd", crd)
    if _has(con, "branch_teams"):
        total = con.execute("select count(*) from branch_teams where firm_crd = ?", [crd]).fetchone()[0]
        if total:
            out["likely_teams"] = {
                "estimate": True, "total": total,
                "note": "Estimated from IAPD job history (same branch, moved together, family names), not filed data.",
                "teams": _rows(con, """select t.team_id, t.branch_city, t.branch_state, t.size, t.confidence, t.signals,
                                      t.together_since, (select string_agg(m.name, '; ' order by m.start, m.name)
                                      from branch_team_members m where m.team_id = t.team_id) as members
                                  from branch_teams t where firm_crd = ?
                                  order by t.score desc, t.size desc, t.team_id limit 10""", [crd])}
    if _has(con, "events"):
        out["recent_events"] = _rows(con, "select * from events where firm_crd = ? or from_crd = ? or subject_crd = ? "
                                          "order by date desc limit 25", [crd, crd, crd])
        _add_aum_filed(con, out["recent_events"])
    return out


DESIGNATIONS = {"cfp": "Certified Financial Planner", "chfc": "Chartered Financial Consultant",
                "cfa": "Chartered Financial Analyst", "pfs": "Personal Financial Specialist",
                "cic": "Chartered Investment Counselor"}


def search_people(con, name=None, firm_crd=None, state=None, designation=None, limit=25):
    where, p = [], []
    if designation:
        if not _has(con, "rep_designations"):
            return {"as_of": as_of(con), "total": 0, "people": [], "note": "rep_designations is not in this data"}
        d = designation.strip()
        where.append("p.crd in (select crd from rep_designations where designation ilike ?)")
        p.append(DESIGNATIONS.get(d.lower().replace(".", ""), f"%{d}%"))
    if name:
        where.append("p.name ilike ?")
        p.append(f"%{name}%")
    if firm_crd:
        where.append('p.crd in (select crd from employment where firm_crd = ? and "end" is null)')
        p.append(str(firm_crd))
    if state:
        where.append('p.crd in (select crd from employment where upper(branch_state) = ? and "end" is null)')
        p.append(state.upper())
    limit = max(1, min(int(limit), 500))
    w = f"where {' and '.join(where)}" if where else ""
    people = _rows(con, f"select p.crd, p.name, p.current_firm_crds, p.current_firms, p.exams, p.first_registered "
                        f"from people p {w} order by p.name limit {limit}", p)
    total = con.execute(f"select count(*) from people p {w}", p).fetchone()[0]
    return {"as_of": as_of(con), "total": total, "people": people}


def person_profile(con, crd):
    crd = str(crd)
    person = _one(con, "select * from people where crd = ?", [crd])
    if not person:
        return {"error": f"no person with CRD {crd}"}
    out = {"as_of": as_of(con), "person": person,
           "employment": _rows(con, 'select firm_crd, firm_name, start, "end", branch_city, branch_state from '
                                    'employment where crd = ? order by start desc', [crd])}
    if _has(con, "rep_designations"):
        out["designations"] = [r["designation"] for r in _rows(
            con, "select designation from rep_designations where crd = ? order by designation", [crd])]
    if _has(con, "rep_disclosures"):
        d = _one(con, "select types from rep_disclosures where crd = ?", [crd])
        out["disclosures"] = d["types"].split("; ") if d and d["types"] else []
        out["disclosure_details"] = f"https://adviserinfo.sec.gov/individual/summary/{crd}"
    if _has(con, "sec_action_matches") and _has(con, "sec_actions"):
        out["sec_actions"] = _sec_actions(con, "crd", crd)
        out["sec_actions_mentioned"] = _sec_mentions(con, "crd", crd)
    if _has(con, "rep_outside_business"):
        out["outside_business"] = [r["description"] for r in _rows(
            con, "select description from rep_outside_business where crd = ?", [crd])]
    if _has(con, "adv_roles"):
        out["roles"] = _rows(con, "select firm_crd, firm_name, role, title, ownership, yrs_at_firm, book_owner from "
                                  "adv_roles where crd = ?", [crd])
    if _has(con, "team_members"):
        out["teams"] = _rows(con, "select t.* from teams t join team_members m using (team_id) where m.crd = ? "
                                  "order by t.last_move desc", [crd])
    if _has(con, "branch_team_members"):
        t = _one(con, "select t.* from branch_teams t join branch_team_members m using (team_id) where m.crd = ? "
                      "order by t.score desc limit 1", [crd])
        if t:
            t["estimate"] = True
            t["note"] = "Estimated from IAPD job history (same branch, moved together, family names), not filed data."
            t["members"] = _rows(con, "select crd, name, start from branch_team_members where team_id = ? and crd <> ? "
                                      "order by start, name", [t["team_id"], crd])
            out["likely_team"] = t
    if _has(con, "formd_recipients"):
        out["private_placements_sold"] = _rows(con, "select filed, issuer, fund_type, bd_name, states from "
                                                    "formd_recipients where rep_crd = ? order by filed desc limit 25",
                                               [crd])
    if _has(con, "events"):
        out["events"] = _rows(con, "select * from events where subject_crd = ? order by date desc limit 25", [crd])
    return out


def recent_events(con, since=None, types=None, state=None, firm_crd=None, limit=100):
    """Events on or after `since` (default: 30 days before the data date)."""
    if not since:
        since = (dt.date.fromisoformat(as_of(con)) - dt.timedelta(days=30)).isoformat()
    where, p = ["cast(date as varchar) >= ?"], [since]
    if types:
        where.append(f"type in ({', '.join('?' * len(types))})")
        p += list(types)
    if state:
        where.append("upper(state) = ?")
        p.append(state.upper())
    if firm_crd:
        where.append("(firm_crd = ? or from_crd = ?)")
        p += [str(firm_crd)] * 2
    limit = max(1, min(int(limit), 1000))
    w = " and ".join(where)
    events = _rows(con, f"select * from events where {w} order by date desc, type limit {limit}", p)
    _add_aum_filed(con, events)
    total = con.execute(f"select count(*) from events where {w}", p).fetchone()[0]
    return {"as_of": as_of(con), "since": since, "total": total, "events": events}


def _aum_filed(event_date, last_filed):
    """The ADV filing behind an aum_change event: the firm's latest filing, unless it came after the event (then a
    later filing replaced it and the one behind the change is unknown)."""
    if not last_filed or str(last_filed) > str(event_date):
        return None
    return str(last_filed)


def _add_aum_filed(con, events):
    """An aum_change is dated the day it showed up in the feed; give it the date its ADV was filed too, so an
    annual amendment's AUM is not reported as news."""
    crds = sorted({e["firm_crd"] for e in events if e.get("type") == "aum_change"})
    if not crds or not _has(con, "firms"):
        return
    filed = dict(con.execute(f"select crd, cast(last_filed as varchar) from firms where crd in "
                             f"({', '.join('?' * len(crds))})", crds).fetchall())
    for e in events:
        if e.get("type") == "aum_change":
            e["filed"] = _aum_filed(e["date"], filed.get(e["firm_crd"]))


def team_moves(con, state=None, min_aum_m=None, since=None, firm_crd=None, direction="joined", limit=50):
    """Teams of advisors who moved together, with the receiving firm's AUM and the members' names.
    state = the receiving firm's main office state (or, with direction='left', the losing firm's)."""
    if not since:
        since = (dt.date.fromisoformat(as_of(con)) - dt.timedelta(days=365)).isoformat()
    side = "from_crd" if direction == "left" else "to_crd"
    where, p = ["cast(t.last_move as varchar) >= ?"], [since]
    if state:
        where.append("upper(f.state) = ?")
        p.append(state.upper())
    if min_aum_m is not None:
        where.append("f.aum_m >= ?")
        p.append(min_aum_m)
    if firm_crd:
        if direction == "any":
            where.append("(t.to_crd = ? or t.from_crd = ?)")
            p += [str(firm_crd)] * 2
        else:
            where.append(f"t.{side} = ?")
            p.append(str(firm_crd))
    limit = max(1, min(int(limit), 500))
    w = " and ".join(where)
    base = f"from teams t left join firms f on f.crd = t.{side} where {w}"
    teams = _rows(con, f"""select t.team_id, t.to_crd, t.to_name, (select aum_m from firms where crd = t.to_crd) to_aum_m,
                                  t.from_crd, t.from_name, t.size, t.first_move, t.last_move, t.city landed_city,
                                  t.state landed_state,
                                  (select string_agg(m.name, '; ' order by m.moved, m.name) from team_members m
                                   where m.team_id = t.team_id) members
                           {base} order by t.last_move desc, t.size desc limit {limit}""", p)
    total = con.execute(f"select count(*) {base}", p).fetchone()[0]
    return {"as_of": as_of(con), "since": since, "total": total, "teams": teams}
