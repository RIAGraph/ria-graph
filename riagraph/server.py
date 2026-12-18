"""MCP server (stdio): `riagraph mcp`. Add to Claude Code with `claude mcp add riagraph -- riagraph mcp`.

build_server(hosted=Limits) is the variant `riagraph serve` puts on the web (riagraph/hosted.py): no tools that write
files or download, a cap on queries running at once, and a time limit on each."""

import threading
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.types import Icon, ToolAnnotations
from pydantic import Field

from riagraph import __version__, data, queries

# What the release holds, one line per dataset, with the tables behind it (tests check every shipped table is here).
CATALOG = [
    ("Firms: every SEC, state and exempt reporting adviser (44k): name, kind, AUM, staff, office, website.",
     ["firms"]),
    ("Reps (445k): job history, exams, CFP/ChFC/CFA designations, disclosures (customer complaint, "
     "regulatory, criminal...), outside business activities.",
     ["people", "employment", "rep_designations", "rep_disclosures", "rep_outside_business"]),
    ("Firm regulatory history: Form ADV Item 11 disclosure flags (criminal, regulatory, civil) with DRP counts, and "
     "SEC enforcement actions since 2015 (litigation releases, administrative proceedings) matched to firms and reps.",
     ["firm_disclosures", "sec_actions", "sec_action_matches"]),
    ("Advisor moves, new registrations, departures and AUM changes by day; teams that moved together.",
     ["events", "teams", "team_members"]),
    ("Estimated advisor teams inside broker-dealers, wirehouses and large RIAs (an estimate from job history: "
     "same branch, moved together, family names).",
     ["branch_teams", "branch_team_members"]),
    ("Form ADV: owners and ownership changes, roles, custodians, private funds, wrap programs, offices, "
     "successions, and firm tags from Items 5-7 (services, client types, fees, hybrid/broker-dealer, insurance, "
     "pension consulting, private funds).",
     ["adv_owners", "adv_owner_changes", "adv_roles", "adv_custodians", "adv_private_funds", "adv_wrap_programs",
      "adv_offices", "adv_successions", "adv_items"]),
    ("AUM history, clients and accounts by year, organic growth (market taken out), today's AUM nowcast, "
     "per-advisor ratios, industry benchmarks.",
     ["aum_reports", "aum_growth", "aum_nowcast", "aum_ratios", "aum_industry"]),
    ("ADV Part 2A brochures: custodians, tech stack, fee types, minimums by year and switches; investment themes "
     "(direct indexing, private credit, crypto, ESG, estate/tax planning, niches...) with the sentence behind each; "
     "emails firms published there.",
     ["brochure_firm_year", "brochure_switches", "brochure_themes", "brochure_themes_year", "brochure_emails"]),
    ("Form CRS (client relationship summary) per retail-facing SEC adviser: services, account minimum, fee types, "
     "conflicts (proprietary products, revenue sharing, third-party payments, principal trading), its legal or "
     "disciplinary history yes/no answer, link to the PDF.",
     ["form_crs"]),
    ("13F: value, position count and asset mix per RIA per quarter; each position in the latest quarter with ticker "
     "and change since the previous quarter; ETF families.",
     ["f13_quarters", "f13_positions", "f13_families", "f13_filers"]),
    ("401(k) and other DOL Form 5500 plans: sponsors, assets, advisors and recordkeepers paid, plans won/lost, "
     "insurance brokers paid.",
     ["f5500_plans", "f5500_providers", "f5500_switches", "f5500_ria_plans", "f5500_ins_brokers"]),
    ("Form D private placements since 2008: offerings, money raised, the RIA running the fund, executives, "
     "the brokers and reps paid to sell them.",
     ["formd_offerings", "formd_offering_years", "formd_recipients", "formd_issuer_ria", "formd_people"]),
    ("Family offices seen in filings, and their people.", ["family_offices", "family_office_people"]),
    ("Bank trust departments: fiduciary assets per bank per quarter since 2001.",
     ["banks_trust", "bank_trust_quarters"]),
    ("Private foundations and endowments ($25M+): assets, grants, officers, the investment managers they pay "
     "(matched to RIAs), their Form D filings.",
     ["nonprofits", "nonprofit_officers", "nonprofit_contractors", "nonprofit_formd"]),
    ("Licensed insurance agents in Florida, Texas, Iowa and Nevada (agents from every state via non-resident "
     "licenses) and their carrier appointments (FL, TX).",
     ["producers", "producer_appointments", "producer_contacts"]),
    ("Broker-dealers (the SEC's active list) with CRD, dual-registered RIAs and RIA affiliates; LEI per RIA.",
     ["broker_dealers", "bd_affiliations", "firm_lei"]),
    ("RIA deals since 2011 (who bought whom): new control owners, parent sales, successions, tuck-ins.",
     ["deals"]),
]

INSTRUCTIONS = """RIAGraph: open data on US registered investment advisers (RIAs), their reps and the market around
them, built from public SEC, FINRA/IAPD, DOL, IRS, FFIEC and state insurance filings. The free release is monthly.

What data it has:
""" + "\n".join(f"- {line}" for line, _ in CATALOG) + """

When the user asks what data is available or what they can get, list the datasets above with an example
question for each; call describe_tables for every table, row count and column.

Start with search_firms / search_people to get CRD numbers, then firm_profile / person_profile.
recent_events lists advisor moves, new registrations, AUM changes; team_moves lists teams that moved together.
Prefer these tools: they answer in one call. For anything else, call describe_tables once,
then write DuckDB SQL with the sql tool. When a trend, ranking or comparison would read better as a picture,
or the user asks for a chart/graph, use the chart tool. For a list to
load into Clay, Apollo or a spreadsheet, use export_csv. For contact emails of chosen reps, use enrich.
Every answer carries as_of: the dataset date (when the data was last refreshed), not when a fact happened. Report
each fact with its own date: an AUM figure with the firm's last_filed (or aum_reports.as_of), an event with its date,
13F holdings with their period. recent_events gives each aum_change the date its Form ADV was filed (filed): an
annual amendment filed months ago is not news. Say as_of too."""


ICON = Icon(src="https://raw.githubusercontent.com/RIAGraph/ria-graph/main/docs/icon.png", mimeType="image/png",
            sizes=["512x512"])
_SELECT = "One read-only DuckDB SELECT over the tables from describe_tables."
_STATE = "Two-letter US state code (e.g. CO)"
_LIMIT = "Most rows to return (default {}, max {})."
_EVENT_TYPES = ("Event types to keep, e.g. ['advisor_move']: advisor_join, advisor_move, advisor_departure, "
                "new_registration, left_industry, withdrawal, aum_change, name_change, switch_to_sec, switch_to_state. "
                "Default: all.")


class _DB:
    """One shared read-only connection, opened lazily; downloads the dataset on first use if it isn't there."""

    def __init__(self, download=True):
        self.download = download  # False on the hosted server: never fetch from a request
        self.con = None
        self.opened = None
        self.lock = threading.Lock()

    def get(self):
        if self.download:
            data.auto_update()
        with self.lock:
            path = data.db_path()
            if self.con is not None and self._stat(path) != self.opened:
                self.con.close()  # a newer release was swapped in: reopen it
                self.con = None
            if self.con is None:
                if not path.exists():
                    if not self.download:
                        raise FileNotFoundError(f"no data at {path}")
                    data.update()
                self.con = data.connect()
                self.opened = self._stat(path)
            return self.con.cursor()

    @staticmethod
    def _stat(path):
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_ino, st.st_mtime_ns

    def reset(self):
        with self.lock:
            if self.con is not None:
                self.con.close()
            self.con = None


HOSTED_INSTRUCTIONS = INSTRUCTIONS.replace(
    "or the user asks for a chart/graph, use the chart tool. For a list to\nload into Clay, Apollo or a spreadsheet, "
    "use export_csv. For contact emails of chosen reps, use enrich.",
    "or the user asks for a chart/graph, use the chart tool (put its text_chart in a code block). For contact "
    "emails of chosen reps, use enrich (brochure emails only here; guesses and the user's own Hunter/Apollo key need "
    "a local install).")


def build_server(hosted=None):
    db = _DB(download=not hosted)
    instructions = INSTRUCTIONS
    if hosted:
        instructions = HOSTED_INSTRUCTIONS + ("\nFor a list to load into Clay, Apollo or a spreadsheet, use export_csv: "
                                              "it returns a download link to give the user." if hosted.export_dir else "")
    srv = MCPServer("riagraph", title="RIAGraph", instructions=instructions, version=__version__,
                    website_url="https://riagraph.com", icons=[ICON])
    slots = threading.BoundedSemaphore(hosted.max_inflight) if hosted else None
    # free-form SQL and charts may hold at most half the slots, so the fast purpose-built tools always have room
    sql_slots = threading.BoundedSemaphore(max(1, hosted.max_inflight // 2)) if hosted else None

    def hosted_export(cur, query, name=None):
        from datetime import datetime, timedelta, timezone

        from riagraph import exports
        if exports.sweep(hosted.export_dir, hosted.export_ttl) >= hosted.export_max_bytes:
            return {"error": "export storage is full right now; try again in an hour, or install RIAGraph locally "
                             "for unlimited exports"}
        path = exports.new_path(hosted.export_dir, name)
        out = queries.export_csv(cur, query, path=path, max_rows=hosted.export_max_rows)
        if "error" in out:
            return out
        expires = datetime.now(timezone.utc) + timedelta(seconds=hosted.export_ttl)
        res = {"url": f"{hosted.public_url.rstrip('/')}/exports/{path.name}", "rows": out["rows"],
               "truncated": out["truncated"], "columns": out["columns"], "as_of": out["as_of"],
               "expires": expires.isoformat(timespec="minutes")}
        if out["truncated"]:
            res["note"] = (f"only the first {hosted.export_max_rows:,} rows: narrow the query, or install RIAGraph "
                           "locally for no cap")
        return res

    def run(fn, *a, **kw) -> dict[str, Any]:
        if slots is None:
            try:
                return fn(db.get(), *a, **kw)
            except Exception as e:  # noqa: BLE001 - report to the agent instead of failing the call
                return {"error": f"{type(e).__name__}: {e}"}
        from riagraph import charts, enrich
        free_form = fn in (queries.sql, charts.make_chart, enrich.mcp_enrich, hosted_export)
        busy = {"error": "the server is busy; try again in a few seconds"}
        if free_form and not sql_slots.acquire(timeout=hosted.queue_wait):
            return busy
        if not slots.acquire(timeout=hosted.queue_wait):
            if free_form:
                sql_slots.release()
            return busy
        fired = threading.Event()
        try:
            cur = db.get()

            def stop():
                fired.set()
                cur.interrupt()
            timer = threading.Timer(hosted.query_timeout, stop)
            timer.start()
            try:
                out = fn(cur, *a, **kw)
            finally:
                timer.cancel()
        except Exception as e:  # noqa: BLE001
            out = {"error": f"{type(e).__name__}: {e}"}
        finally:
            slots.release()
            if free_form:
                sql_slots.release()
        if fired.is_set():
            return {"error": f"query stopped: over the {hosted.query_timeout:g} s time limit. Filter, aggregate or "
                             "LIMIT it, or use the purpose-built tools (search_firms, firm_profile, ...)."}
        return out

    def ann(title, read_only=True, open_world=False):
        return ToolAnnotations(title=title, read_only_hint=read_only, destructive_hint=False,
                               idempotent_hint=read_only, open_world_hint=open_world)

    @srv.tool(annotations=ann("Dataset status"))
    def data_status() -> dict[str, Any]:
        """Where the dataset is, its data date (as_of), and whether it is installed."""
        st = data.status()
        if hosted:
            st = {k: v for k, v in st.items() if k in ("installed", "as_of", "built", "tables", "size_mb",
                                                       "freshness")}
        return st

    if not hosted:
        @srv.tool(annotations=ann("Download the latest data", read_only=False, open_world=True))
        def update_data() -> dict[str, Any]:
            """Download the latest monthly release (about 900 MB compressed). Run when data_status shows it is missing or
            old."""
            db.reset()
            try:
                return {"updated": True, **data.update()}
            except Exception as e:  # noqa: BLE001
                return {"error": f"download failed: {e}"}

    @srv.tool(annotations=ann("Describe tables"))
    def describe_tables(table: Annotated[str | None, Field(
            description="One table name to describe, e.g. 'firms'. Leave empty to list every table.")] = None,
    ) -> dict[str, Any]:
        """Every table (or just `table`) with row count, description and columns as "name type". Read once before
        writing SQL, or when the user asks what data is available; not needed for questions the other tools
        answer."""
        return run(queries.describe_tables, table=table)

    @srv.tool(annotations=ann("Run read-only SQL"), description=(
        "Run one read-only DuckDB SELECT over the tables from describe_tables. Returns up to `limit` rows (max 2000); "
        "aggregate in SQL rather than pulling raw rows. " + queries.JOINS))
    def sql(query: Annotated[str, Field(description=_SELECT)],
            limit: Annotated[int, Field(description="Most rows to return (default 200, max 2000).")] = 200,
            ) -> dict[str, Any]:
        return run(queries.sql, query, limit)

    @srv.tool(annotations=ann("Search firms"))
    def search_firms(
            name: Annotated[str | None, Field(description="Part of the firm's name, any case, e.g. 'fisher'.")] = None,
            state: Annotated[str | None, Field(description=_STATE + " of the firm's main office.")] = None,
            city: Annotated[str | None, Field(description="City of the firm's main office, e.g. 'Denver'.")] = None,
            kind: Annotated[str | None, Field(description="Registration: sec, state, or era (exempt reporting "
                                                          "adviser).")] = None,
            min_aum_m: Annotated[float | None, Field(description="Smallest AUM in $ millions (1000 = $1B).")] = None,
            max_aum_m: Annotated[float | None, Field(description="Largest AUM in $ millions.")] = None,
            tag: Annotated[str | None, Field(description="A service, fee, client or business tag from the firm's "
                                                         "latest Form ADV (Items 5-7), e.g. 'financial planning', "
                                                         "'hybrid' (the firm is a broker-dealer, or its "
                                                         "advisors to individuals are also broker-dealer reps), 'affiliated broker-dealer', 'insurance', "
                                                         "'pension consulting', 'performance fee', "
                                                         "'private funds' (partial match); or a whole brochure theme "
                                                         "from the firm's own Part 2A text (returned as themes): "
                                                         "direct indexing, tax-loss harvesting, private credit, "
                                                         "private equity, real estate investments, alternatives, "
                                                         "crypto, esg, annuities, insurance planning, estate "
                                                         "planning, tax planning, tax preparation, 401(k) "
                                                         "consulting, options strategies, separately managed "
                                                         "accounts, model portfolios, physicians, athletes, "
                                                         "business owners.")] = None,
            limit: Annotated[int, Field(description=_LIMIT.format(25, 500))] = 25) -> dict[str, Any]:
        """Find firms by name (partial), state (2 letters), city, kind (sec|state|era), AUM range in $ millions,
        and Form ADV tag (services, fees, client types, hybrid/insurance/bank and other businesses) or brochure
        theme (investment themes and niches from the firm's Part 2A text). Largest first."""
        return run(queries.search_firms, name=name, state=state, city=city, kind=kind, min_aum_m=min_aum_m,
                   max_aum_m=max_aum_m, tag=tag, limit=limit)

    @srv.tool(annotations=ann("Firm profile"))
    def firm_profile(crd: Annotated[str, Field(description="The firm's CRD number, as text (from search_firms).")],
                     ) -> dict[str, Any]:
        """Everything on one firm by CRD: owners and ownership changes, custodians, private funds, AUM nowcast and
        organic growth, clients and accounts by year with year-over-year change, 13F by quarter, top 13F positions
        (ticker, value, change since last quarter) and counts of new/increased/decreased/closed positions, 401(k)
        plans, Form ADV services/fees/client types, brochure fields, brochure themes with the sentence behind each,
        headcount, teams joined/lost, likely teams inside the firm (an estimate), recent events, Form ADV Item 11
        disclosure flags and DRP counts, SEC enforcement releases that name the firm."""
        return run(queries.firm_profile, crd)

    @srv.tool(annotations=ann("Search advisors"))
    def search_people(
            name: Annotated[str | None, Field(description="Part of the rep's name, e.g. 'jane smith' or 'smith'.")]
            = None,
            firm_crd: Annotated[str | None, Field(description="CRD of the rep's current firm.")] = None,
            state: Annotated[str | None, Field(description=_STATE + " of the rep's current branch.")] = None,
            designation: Annotated[str | None, Field(description="A designation the rep lists on IAPD: CFP, ChFC, "
                                                                 "CFA, PFS or CIC (or part of its full name).")]
            = None,
            limit: Annotated[int, Field(description=_LIMIT.format(25, 500))] = 25) -> dict[str, Any]:
        """Find registered reps by name (partial), current firm CRD, current branch state, or designation (CFP...)."""
        return run(queries.search_people, name=name, firm_crd=firm_crd, state=state, designation=designation,
                   limit=limit)

    @srv.tool(annotations=ann("Advisor profile"))
    def person_profile(crd: Annotated[str, Field(description="The rep's individual CRD number, as text (from "
                                                             "search_people).")]) -> dict[str, Any]:
        """One rep by CRD: job history, designations, disclosure types (flags; details link), outside business, role
        and ownership at their firm, teams they moved with, their likely team now (an estimate), private placements
        they were paid to sell, events, SEC enforcement releases that give the rep's CRD."""
        return run(queries.person_profile, crd)

    @srv.tool(annotations=ann("Recent events"))
    def recent_events(
            since: Annotated[str | None, Field(description="Start date, YYYY-MM-DD. Default: 30 days before the data "
                                                           "date.")] = None,
            types: Annotated[list[str] | None, Field(description=_EVENT_TYPES)] = None,
            state: Annotated[str | None, Field(description=_STATE + " where the event happened.")] = None,
            firm_crd: Annotated[str | None, Field(description="Only events at this firm (CRD).")] = None,
            limit: Annotated[int, Field(description=_LIMIT.format(100, 1000))] = 100) -> dict[str, Any]:
        """Advisor moves, joins, departures, new registrations, withdrawals, AUM changes and more since a date
        (YYYY-MM-DD; default 30 days before the data date). Filter by event types, state, or a firm CRD."""
        return run(queries.recent_events, since=since, types=types, state=state, firm_crd=firm_crd, limit=limit)

    @srv.tool(annotations=ann("Team moves"))
    def team_moves(
            state: Annotated[str | None, Field(description=_STATE + " of the receiving firm's main office (the "
                                                                    "losing firm's with direction='left').")] = None,
            min_aum_m: Annotated[float | None, Field(description="Smallest receiving-firm AUM in $ millions "
                                                                 "(1000 = $1B).")] = None,
            since: Annotated[str | None, Field(description="Start date, YYYY-MM-DD. Default: one year before the "
                                                           "data date.")] = None,
            firm_crd: Annotated[str | None, Field(description="Only teams involving this firm (CRD); see "
                                                              "direction.")] = None,
            direction: Annotated[str, Field(description="With firm_crd or state: joined (teams that came in), left "
                                                        "(teams that went out) or any.")] = "joined",
            limit: Annotated[int, Field(description=_LIMIT.format(50, 500))] = 50) -> dict[str, Any]:
        """Teams of 2+ advisors who moved firms together, newest first, with the receiving firm's AUM ($M), where
        the team came from, size, dates and member names. state = receiving firm's main office state (losing firm's
        with direction='left'). firm_crd + direction (joined|left|any) for one firm. since: YYYY-MM-DD, default one
        year before the data date. Answers recruiting questions in one call; no SQL needed."""
        return run(queries.team_moves, state=state, min_aum_m=min_aum_m, since=since, firm_crd=firm_crd,
                   direction=direction, limit=limit)

    @srv.tool(annotations=ann("Chart", read_only=bool(hosted)))
    def chart(query: Annotated[str, Field(description=_SELECT + " x column first, then the number.")],
              kind: Annotated[str | None, Field(description="line, area, hbar, bar or scatter. Default: line for "
                                                            "years/dates, hbar for names.")] = None,
              x: Annotated[str | None, Field(description="Column for labels or dates. Default: the first "
                                                         "column.")] = None,
              y: Annotated[str | None, Field(description="Column with the number. Default: the first numeric "
                                                         "column.")] = None,
              series: Annotated[str | None, Field(description="Optional column that splits lines or bars by "
                                                              "color.")] = None,
              title: Annotated[str | None, Field(description="Optional chart title.")] = None) -> dict[str, Any]:
        """Chart a read-only DuckDB SELECT. Opens an interactive chart in the user's browser and returns text_chart.

        Put text_chart in your reply inside a ``` code block (it is the chart, drawn in Unicode blocks), then
        give the HTML path. Columns: x = labels or years/dates (default first column), y = the number (default
        first numeric column), optional series = a column that splits lines/bars by color.
        kind: line or area (over years/dates), hbar (ranked names, the usual pick), bar, scatter (two numbers).
        Default: line for years/dates, hbar for names. Order and LIMIT the rows in SQL (top 15-30 reads best).
        """
        from riagraph import charts
        return run(charts.make_chart, query, kind=kind, x=x, y=y, series=series, title=title, save=not hosted)

    @srv.tool(annotations=ann("Find advisor emails", read_only=bool(hosted), open_world=not hosted))
    def enrich(
            crds: Annotated[list[str] | None, Field(description="Rep CRD numbers to look up (use this or sql).")]
            = None,
            sql: Annotated[str | None, Field(description="Instead of crds: a read-only SELECT that returns a crd "
                                                         "column.")] = None,
            provider: Annotated[str | None, Field(description="hunter or apollo: look up the rest with the user's "
                                                              "own API key (local installs only).")] = None,
            recheck: Annotated[bool, Field(description="With provider: also verify guessed emails.")] = False,
            format: Annotated[str, Field(description="CSV layout: plain, clay, apollo or hunter.")] = "plain",
            all_rows: Annotated[bool, Field(description="For apollo/hunter files: include reps that already have "
                                                        "an email.")] = False) -> dict[str, Any]:
        """Contact emails for chosen reps: give rep CRDs, or a read-only SELECT returning a crd column.

        Each row says where its email came from (method): brochure = the rep's own address from their firm's SEC
        brochure; guessed = built from the firm's email format (local installs only, in guessed_email, never in
        email; tell the user it is unverified); none = not found, but first, last, firm and domain are there for
        Apollo, Hunter or Clay. provider = hunter|apollo looks up the rest with the user's own key from
        HUNTER_API_KEY / APOLLO_API_KEY (local only; recheck=True also checks guesses). format = plain|clay|apollo|
        hunter shapes the CSV for that tool's import; apollo/hunter files hold only reps still missing an email
        unless all_rows. Local: writes a CSV (give the user the path) and returns the first rows. Over ~100 reps
        with a provider, suggest the CLI: riagraph enrich."""
        from riagraph import enrich as en
        return run(en.mcp_enrich, crds=crds, sql=sql, provider=provider, recheck=recheck, fmt=format,
                   all_rows=all_rows, hosted=bool(hosted))

    if hosted and hosted.export_dir:
        @srv.tool(name="export_csv", annotations=ann("Export CSV (download link)", read_only=False))
        def export_csv_link(query: Annotated[str, Field(description=_SELECT)],
                            name: Annotated[str | None, Field(description="Optional file name, e.g. "
                                                                          "'co-ria-teams'.")] = None,
                            ) -> dict[str, Any]:
            """Save the rows of a read-only DuckDB SELECT as a CSV for Clay, Apollo, Sheets or Excel, and get a
            download link (up to 50,000 rows; the link works for 24 hours, no login). `name` becomes the file name.
            Give the user the url as a clickable link. Use it when the user wants a list, export, spreadsheet or file
            rather than an answer in the chat."""
            return run(hosted_export, query, name=name)

    if hosted:
        srv.db = db
        return srv

    @srv.tool(annotations=ann("Export CSV", read_only=False))
    def export_csv(query: Annotated[str, Field(description=_SELECT)],
                   name: Annotated[str | None, Field(description="Optional word for the file name, e.g. "
                                                                 "'co-ria-teams'.")] = None) -> dict[str, Any]:
        """Save every row of a read-only DuckDB SELECT as a CSV file on the user's machine, for Clay, Apollo, Sheets
        or Excel. No row cap. `name` becomes part of the file name. Returns path, rows and columns: give the user the
        path. Use it when the user wants a list, export, spreadsheet or file rather than an answer in the chat."""
        return run(queries.export_csv, query, name=name)

    return srv


def main():
    build_server().run()
