"""MCP server (stdio): `riagraph mcp`. Add to Claude Code with `claude mcp add riagraph -- riagraph mcp`.

build_server(hosted=Limits) is the variant `riagraph serve` puts on the web (riagraph/hosted.py): no tools that write
files or download, a cap on queries running at once, and a time limit on each."""

import threading
from typing import Any

from mcp.server.mcpserver import MCPServer

from riagraph import __version__, data, queries

INSTRUCTIONS = """RIAGraph: every SEC and state registered investment adviser (RIA), its reps, owners, custodians,
private funds, AUM history and organic growth, 13F holdings, 401(k) plans, Form D private placements, advisor
moves and teams that moved together. Built from public SEC/IAPD/DOL filings; the free release is monthly.

Start with search_firms / search_people to get CRD numbers, then firm_profile / person_profile.
recent_events lists advisor moves, new registrations, AUM changes; team_moves lists teams that moved together.
Prefer these tools: they answer in one call. For anything else, call describe_tables once,
then write DuckDB SQL with the sql tool. When a trend, ranking or comparison would read better as a picture,
or the user asks for a chart/graph, use the chart tool. For a list to
load into Clay, Apollo or a spreadsheet, use export_csv. For contact emails of chosen reps, use enrich. Every answer carries as_of (the data date): say it when you report."""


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
    srv = MCPServer("riagraph", instructions=instructions, version=__version__)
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

    @srv.tool()
    def data_status() -> dict[str, Any]:
        """Where the dataset is, its data date (as_of), and whether it is installed."""
        st = data.status()
        if hosted:
            st = {k: v for k, v in st.items() if k in ("installed", "as_of", "built", "tables", "size_mb",
                                                       "freshness")}
        return st

    if not hosted:
        @srv.tool()
        def update_data() -> dict[str, Any]:
            """Download the latest monthly release (about 900 MB compressed). Run when data_status shows it is missing or
            old."""
            db.reset()
            try:
                return {"updated": True, **data.update()}
            except Exception as e:  # noqa: BLE001
                return {"error": f"download failed: {e}"}

    @srv.tool()
    def describe_tables(table: str | None = None) -> dict[str, Any]:
        """Every table (or just `table`) with row count, description and columns as "name type". Read once before
        writing SQL; not needed for questions the other tools answer."""
        return run(queries.describe_tables, table=table)

    @srv.tool()
    def sql(query: str, limit: int = 200) -> dict[str, Any]:
        """Run one read-only DuckDB SELECT over the tables from describe_tables. Returns up to `limit` rows (max
        2000); aggregate in SQL rather than pulling raw rows."""
        return run(queries.sql, query, limit)

    @srv.tool()
    def search_firms(name: str | None = None, state: str | None = None, city: str | None = None,
                     kind: str | None = None, min_aum_m: float | None = None, max_aum_m: float | None = None,
                     limit: int = 25) -> dict[str, Any]:
        """Find firms by name (partial), state (2 letters), city, kind (sec|state|era) and AUM range in $ millions.
        Largest first."""
        return run(queries.search_firms, name=name, state=state, city=city, kind=kind, min_aum_m=min_aum_m,
                   max_aum_m=max_aum_m, limit=limit)

    @srv.tool()
    def firm_profile(crd: str) -> dict[str, Any]:
        """Everything on one firm by CRD: owners and ownership changes, custodians, private funds, AUM nowcast and
        organic growth, 13F, 401(k) plans, brochure fields, headcount, teams joined/lost, recent events."""
        return run(queries.firm_profile, crd)

    @srv.tool()
    def search_people(name: str | None = None, firm_crd: str | None = None, state: str | None = None,
                      limit: int = 25) -> dict[str, Any]:
        """Find registered reps by name (partial), current firm CRD, or current branch state."""
        return run(queries.search_people, name=name, firm_crd=firm_crd, state=state, limit=limit)

    @srv.tool()
    def person_profile(crd: str) -> dict[str, Any]:
        """One rep by CRD: job history, role and ownership at their firm, teams they moved with, private placements
        they were paid to sell, events."""
        return run(queries.person_profile, crd)

    @srv.tool()
    def recent_events(since: str | None = None, types: list[str] | None = None, state: str | None = None,
                      firm_crd: str | None = None, limit: int = 100) -> dict[str, Any]:
        """Advisor moves, joins, departures, new registrations, withdrawals, AUM changes and more since a date
        (YYYY-MM-DD; default 30 days before the data date). Filter by event types, state, or a firm CRD."""
        return run(queries.recent_events, since=since, types=types, state=state, firm_crd=firm_crd, limit=limit)

    @srv.tool()
    def team_moves(state: str | None = None, min_aum_m: float | None = None, since: str | None = None,
                   firm_crd: str | None = None, direction: str = "joined", limit: int = 50) -> dict[str, Any]:
        """Teams of 2+ advisors who moved firms together, newest first, with the receiving firm's AUM ($M), where
        the team came from, size, dates and member names. state = receiving firm's main office state (losing firm's
        with direction='left'). firm_crd + direction (joined|left|any) for one firm. since: YYYY-MM-DD, default one
        year before the data date. Answers recruiting questions in one call; no SQL needed."""
        return run(queries.team_moves, state=state, min_aum_m=min_aum_m, since=since, firm_crd=firm_crd,
                   direction=direction, limit=limit)

    @srv.tool()
    def chart(query: str, kind: str | None = None, x: str | None = None, y: str | None = None,
              series: str | None = None, title: str | None = None) -> dict[str, Any]:
        """Chart a read-only DuckDB SELECT. Opens an interactive chart in the user's browser and returns text_chart.

        Put text_chart in your reply inside a ``` code block (it is the chart, drawn in Unicode blocks), then
        give the HTML path. Columns: x = labels or years/dates (default first column), y = the number (default
        first numeric column), optional series = a column that splits lines/bars by color.
        kind: line or area (over years/dates), hbar (ranked names, the usual pick), bar, scatter (two numbers).
        Default: line for years/dates, hbar for names. Order and LIMIT the rows in SQL (top 15-30 reads best).
        """
        from riagraph import charts
        return run(charts.make_chart, query, kind=kind, x=x, y=y, series=series, title=title, save=not hosted)

    @srv.tool()
    def enrich(crds: list[str] | None = None, sql: str | None = None, provider: str | None = None,
               recheck: bool = False, format: str = "plain", all_rows: bool = False) -> dict[str, Any]:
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
        @srv.tool(name="export_csv")
        def export_csv_link(query: str, name: str | None = None) -> dict[str, Any]:
            """Save the rows of a read-only DuckDB SELECT as a CSV for Clay, Apollo, Sheets or Excel, and get a
            download link (up to 50,000 rows; the link works for 24 hours, no login). `name` becomes the file name.
            Give the user the url as a clickable link. Use it when the user wants a list, export, spreadsheet or file
            rather than an answer in the chat."""
            return run(hosted_export, query, name=name)

    if hosted:
        srv.db = db
        return srv

    @srv.tool()
    def export_csv(query: str, name: str | None = None) -> dict[str, Any]:
        """Save every row of a read-only DuckDB SELECT as a CSV file on the user's machine, for Clay, Apollo, Sheets
        or Excel. No row cap. `name` becomes part of the file name. Returns path, rows and columns: give the user the
        path. Use it when the user wants a list, export, spreadsheet or file rather than an answer in the chat."""
        return run(queries.export_csv, query, name=name)

    return srv


def main():
    build_server().run()
