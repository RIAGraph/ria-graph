"""MCP server (stdio): `riagraph mcp`. Add to Claude Code with `claude mcp add riagraph -- riagraph mcp`."""

import threading
from typing import Any

from mcp.server.mcpserver import MCPServer

from riagraph import data, queries

INSTRUCTIONS = """RIAGraph: every SEC and state registered investment adviser (RIA), its reps, owners, custodians,
private funds, AUM history and organic growth, 13F holdings, 401(k) plans, Form D private placements, advisor
moves and teams that moved together. Built from public SEC/IAPD/DOL filings; the free release is monthly.

Start with search_firms / search_people to get CRD numbers, then firm_profile / person_profile.
recent_events lists advisor moves, new registrations, AUM changes. For anything else, call describe_tables once,
then write DuckDB SQL with the sql tool. Every answer carries as_of (the data date): say it when you report."""


class _DB:
    """One shared read-only connection, opened lazily; downloads the dataset on first use if it isn't there."""

    def __init__(self):
        self.con = None
        self.lock = threading.Lock()

    def get(self):
        with self.lock:
            if self.con is None:
                if not data.db_path().exists():
                    data.update()
                self.con = data.connect()
            return self.con.cursor()

    def reset(self):
        with self.lock:
            if self.con is not None:
                self.con.close()
            self.con = None


def build_server():
    db = _DB()
    srv = MCPServer("riagraph", instructions=INSTRUCTIONS)

    def run(fn, *a, **kw) -> dict[str, Any]:
        try:
            return fn(db.get(), *a, **kw)
        except Exception as e:  # noqa: BLE001 - report to the agent instead of failing the call
            return {"error": f"{type(e).__name__}: {e}"}

    @srv.tool()
    def data_status() -> dict[str, Any]:
        """Where the dataset is, its data date (as_of), and whether it is installed."""
        return data.status()

    @srv.tool()
    def update_data() -> dict[str, Any]:
        """Download the latest monthly release (a few hundred MB). Run when data_status shows it is missing or old."""
        db.reset()
        try:
            return {"updated": True, **data.update()}
        except Exception as e:  # noqa: BLE001
            return {"error": f"download failed: {e}"}

    @srv.tool()
    def describe_tables() -> dict[str, Any]:
        """Every table with its row count, description and columns. Read once before writing SQL."""
        return run(queries.describe_tables)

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

    return srv


def main():
    build_server().run()
