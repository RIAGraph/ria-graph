# Plan: charts + terminal banner (2026-12-11)

Design: `2026-12-11-charts-and-banner-design.md` (approved 2026-12-11).

1. Tests first: `tests/test_charts.py` and `tests/test_banner.py` (red).
2. `riagraph/charts.py`:
   - `fmt_num`: compact numbers (1.2k, 3.4M).
   - `infer_x_type`: works out the x type (date, year, number or text).
   - `pick_kind`: line for time, hbar for names.
   - `text_chart`: bar rows, or a dot grid for scatter. Handles nulls, negatives and long labels.
   - `html_chart`: Vega-Lite via CDN. Data JSON is escaped against `</script>`.
   - `make_chart`: reads through `queries.sql` and writes to `~/.riagraph/charts/`. Opens the browser unless `RIAGRAPH_NO_OPEN` is set.
3. `riagraph/banner.py`: pixel glyphs → half-block lines, plus a shadow. Colors:
   - 24-bit when `COLORTERM` says truecolor;
   - 256-color otherwise;
   - plain text when not a TTY or when `NO_COLOR` is set.
4. Wire it in:
   - MCP `chart` tool, and a line in INSTRUCTIONS.
   - CLI `chart` subcommand.
   - The banner shows on a bare `riagraph` and on `-h`/`--help`.
5. README "Charts" section, and update AGENTS.md.
6. Verify:
   - pytest + ruff.
   - Screenshot of the real banner.
   - Real charts in the browser at 1440 and 390 widths.
   - A headless Claude chart question over MCP.
