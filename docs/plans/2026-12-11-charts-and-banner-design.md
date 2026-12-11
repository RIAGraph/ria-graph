# Charts + terminal banner — short design (2026-12-11)

## Why
The maintainer uses RIAGraph through Claude Code and wants to *see* answers (trends, rankings), not only read JSON, and wants the CLI to open with a big blocky gradient wordmark like Omarchy's or opencode's.

## Goals
- An agent (or the CLI) turns any read-only SQL result into a chart, shown two ways:
  1. a **text chart** in the tool result, drawn with Unicode block characters, so it shows right in the chat;
  2. a **browser chart**: one self-contained HTML file with hover values that's good enough to screenshot.
- Running `riagraph` with no arguments in a terminal shows the banner, data status and example commands.

## Non-goals / anti-goals
- No new Python dependencies. The MCP install stays light (duckdb + mcp only).
- Nothing may write to stdout in `riagraph mcp` mode, because stdout carries the MCP protocol there. The banner must never print in that mode.
- Charting must not get around the read-only SQL guard. It runs through the existing `queries.sql`.

## Approaches (picked: 3)
1. Browser only. Good-looking, but you have to leave the chat to see anything.
2. Terminal text only. Instant, but rough, and nothing to share.
3. **Both (picked):** a text chart in the result, plus an HTML file opened in the browser.

## Design
- **`riagraph/charts.py`** (pure functions, unit-tested):
  - `text_chart(rows, x, y, kind)`
    - `bar`: horizontal bars, `█` with eighth-block ends.
    - `line`: sparkline/column chart.
    - Each label shows its value. Capped at about 30 rows and 60 columns wide.
  - `html_chart(rows, x, y, kind, title, series=None, as_of)`: a Vega-Lite spec embedded in HTML. vega-embed loads from the jsDelivr CDN.
    - Kinds: bar, hbar, line, area, scatter.
    - Footer: "Source: RIAGraph, public SEC/IAPD/DOL filings, data as of …".
    - Dark theme that matches the banner greens.
  - `make_chart(con, query, kind, x, y, series, title, open_browser)`:
    - Runs the query through `queries.sql`.
    - x/y default to the first and second columns.
    - Writes `~/.riagraph/charts/<date>-<slug>.html`.
    - Opens it with `webbrowser.open`, unless `RIAGRAPH_NO_OPEN=1` or `open_browser=False`.
    - Returns `{as_of, path, text_chart, rows}`.
- **MCP tool `chart`** in `server.py`.
  - Docstring tells the agent to paste `text_chart` into its reply inside a code block and give the file path.
  - It's added to the server instructions.
- **CLI:** `riagraph chart "SELECT …" [--kind bar] [--x col] [--y col] [--series col] [--title …] [--no-open]` prints the text chart and the path.
- **`riagraph/banner.py`:**
  - Hand-drawn pixel glyphs for R, I, A, G, P and H. Each glyph is 7 rows tall.
  - Drawn with half-block characters (`▀▄█`), so it's 4 terminal lines tall, plus a dark drop shadow.
  - 24-bit color gradient from pale green (top) to deep green (bottom), like the Omarchy reference.
  - Under it, dimmed: "open data on every RIA · data as of 2026-12-11 · 34 tables", then 3 example commands.
  - Plain text if stdout isn't a TTY or `NO_COLOR` is set.
  - Shown on a bare `riagraph` and on `riagraph --help`.

## Left to the builder
Exact glyph pixels, gradient stops and the text-chart edge cases (negative values, nulls, long labels).

## Verify
- `pytest` + `ruff` green.
- Run `riagraph` and take a screenshot of the banner.
- Run `riagraph chart` on real data (AUM by year, top states).
- Open the HTML in a browser at desktop and mobile widths and take screenshots.
- Ask Claude Code for a chart over MCP, end to end.
