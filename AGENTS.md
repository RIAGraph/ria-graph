# AGENTS.md

## Answering questions with RIAGraph data
- Connect the MCP server (`riagraph mcp`; see README "Use it from an agent"), or use `riagraph query "<sql>"`.
- Workflow: `search_firms` / `search_people` gives you CRD numbers → `firm_profile` / `person_profile`.
  For anything else, call `describe_tables` once, then `sql` (DuckDB dialect, read-only).
- Units: `_m` = $ millions, `_b` = $ billions, `_k` = $ thousands, other money columns are dollars. CRDs are text.
  In `adv_*` tables, `year='current'` is the live Form ADV filing.
- For trends, rankings or comparisons, or whenever the user asks for a chart or graph, use `chart`. It takes SQL with
  x first and the number second; order and LIMIT the rows (15–30 read best). Put its `text_chart` in your reply in a
  code block, and give the HTML `path`.
- Every answer includes `as_of` (the data date). Report it. The free release is monthly.
- `aum_m` in `firms` is the last filed figure. `aum_nowcast.nowcast_m` is today's estimate.
- In `teams` and `events`, `city` and `state` are where the advisor landed, not the firm's headquarters.

## Working on this repo
- Layout:
  - `riagraph/` is the installable package: MCP server, CLI, release builder. Core deps are only duckdb + mcp.
  - `scripts/` is the data pipeline (the `[pipeline]` extra). Each script's docstring lists its inputs and outputs.
- Gates: `.venv/bin/python -m pytest -q` and `ruff check .` (ruff 0.15).
- Tests come first. Tests for the release and the MCP tools build a tiny fixture tree (`tests/conftest.py`).
  Never point tests at real data.
- New tables or columns in the release go in `TABLES` in `riagraph/release.py`. That list is the privacy boundary:
  never add crawl output, enrichment output, or anything that isn't public filing data. The one email table,
  `brochure_emails` (addresses firms print in their own SEC brochures), is gated (`--ship-emails`) and filtered by
  `riagraph/emails.py` (free-mail, regulators, third parties, opt-outs in `riagraph/data/email_optout.txt`).
- The SEC needs a declared User-Agent: read `SEC_UA` from the environment. Never hardcode contact details.
