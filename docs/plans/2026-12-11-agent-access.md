# Agent access: monthly data release + MCP server

## Why
The scripts are useless to most people until an agent can ask "who moved this week" or "who owns this firm"
without rebuilding hours of SEC data first. Decision (2026-12-11): **free monthly snapshot** of the full dataset;
**daily freshness and contact enrichment are the paid hosted tier** (later, not in this plan).

## What gets built
1. `riagraph/release.py` — builds one DuckDB file from the pipeline outputs:
   `riagraph release build --data data --out data/release/<date>` -> `riagraph.duckdb` + `manifest.json`.
   - Every table and column is on an explicit allowlist (`TABLES`), which doubles as the schema docs agents read.
     Anything not listed never ships (no emails, no crawl output, no columns from private lists).
   - Form D people: no street/zip (they're often home addresses).
2. `riagraph/data.py` — where the data lives (`RIAGRAPH_HOME`, default `~/.riagraph`), download of the latest
   release asset (`https://github.com/RIAGraph/ria-graph/releases/latest/download/riagraph.duckdb.gz`),
   read-only connection.
3. `riagraph/server.py` — MCP server (stdio), tools:
   `data_status`, `update_data`, `describe_tables`, `sql` (read-only, row-capped), `search_firms`, `firm_profile`,
   `search_people`, `person_profile`, `recent_events`.
   First call with no data downloads it automatically.
4. `riagraph` command (console script): `mcp`, `data status|update`, `release build`, `query "<sql>"`.
5. Packaging: core deps = `duckdb`, `mcp`; the pipeline's heavy deps move to the `[pipeline]` extra, so
   `uvx --from git+https://github.com/RIAGraph/ria-graph riagraph mcp` stays light.
6. `AGENTS.md` + README "Use it from an agent" section (Claude Code, Claude Desktop, Cursor one-liners).

## Release cadence
Monthly, built on the maintainer's Mac (the full pipeline needs Chrome for current brochures and ~10 GB of raw
files, too much for a GitHub runner), then `riagraph release publish` -> `gh release create data-YYYY-MM`.
A GitHub Action for the monthly build is a later step.

## Not in this plan
Hosted daily tier, auth/billing, enrichment tool over MCP (BYOK), Hugging Face mirror.

## Done when
- Tests: allowlist build on fixture CSVs, read-only `sql` guard, each MCP tool on a fixture DB.
- Real run: build from real outputs, open with the MCP server over stdio, call every tool, check answers against
  the source CSVs. `claude mcp add` against the local checkout works end to end.
