"""Charts from a read-only SQL result: a text chart for the terminal/chat and an HTML (Vega-Lite) chart for the browser.

RIAGRAPH_NO_OPEN=1   write the HTML file but don't open a browser
"""

import datetime as dt
import html
import json
import math
import os
import re
import webbrowser

from riagraph import data, queries

KINDS = ("bar", "hbar", "line", "area", "scatter")
EIGHTHS = " ▏▎▍▌▋▊▉"
SPARK = "▁▂▃▄▅▆▇█"
LABEL_MAX = 24
FOOTER = "Source: RIAGraph · public SEC, IAPD and DOL filings"


def fmt_num(v):
    a = abs(v)
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if a >= size:
            return f"{v / size:.1f}".rstrip("0").rstrip(".") + unit
    if float(v).is_integer():
        return str(int(v))
    if a >= 1:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.2g}"


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and not (isinstance(v, float) and math.isnan(v))


def infer_x_type(rows, x):
    vals = [r[x] for r in rows if r.get(x) is not None]
    if vals and all(isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?([T ].*)?", v) for v in vals):
        return "temporal"
    if vals and "year" in x.lower() and all(
            (isinstance(v, int) and not isinstance(v, bool) and 1900 <= v <= 2100)
            or (isinstance(v, str) and re.fullmatch(r"(19|20)\d\d", v)) for v in vals):
        return "year"
    if vals and all(_is_num(v) for v in vals):
        return "quantitative"
    return "nominal"


def pick_kind(x_type):
    return {"year": "line", "temporal": "line", "quantitative": "scatter"}.get(x_type, "hbar")


def _label(v, width=LABEL_MAX):
    s = "(none)" if v is None else str(v).strip() or "(blank)"
    return s if len(s) <= width else s[: width - 1] + "…"


def _bar(v, top, width):
    cells = abs(v) / top * width if top else 0
    if v < 0:
        return "▓" * round(cells)
    full, frac = int(cells), round((cells - int(cells)) * 8)
    if frac == 8:
        full, frac = full + 1, 0
    return "█" * full + (EIGHTHS[frac] if frac else "")


def _spark(vals, n=60):
    if len(vals) > n:
        vals = [vals[round(i * (len(vals) - 1) / (n - 1))] for i in range(n)]
    lo, hi = min(vals), max(vals)
    return "".join(SPARK[round((v - lo) / (hi - lo) * 7)] if hi > lo else SPARK[3] for v in vals)


def _scatter(pts, x, y, width, height):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    grid = [[" "] * width for _ in range(height)]
    for px, py in pts:
        c = round((px - x0) / (x1 - x0) * (width - 1)) if x1 > x0 else width // 2
        r = round((y1 - py) / (y1 - y0) * (height - 1)) if y1 > y0 else height // 2
        grid[r][c] = "•"
    lines = ["│" + "".join(row).rstrip() for row in grid]
    lines.append("└" + "─" * width)
    lines.append(f"{x}: {fmt_num(x0)} → {fmt_num(x1)}   {y}: {fmt_num(y0)} → {fmt_num(y1)}   ({len(pts)} points)")
    return "\n".join(lines)


def text_chart(rows, x, y, kind="hbar", series=None, width=40, max_rows=30, height=12):
    """Unicode chart that reads in a monospace block: bars for names and time, a dot grid for scatter."""
    good = [r for r in rows if _is_num(r.get(y))]
    skipped = len(rows) - len(good)
    if not good:
        return "(no numeric values to chart)"
    if kind == "scatter" and all(_is_num(r.get(x)) for r in good):
        return _scatter([(r[x], r[y]) for r in good], x, y, width, height)
    out = []
    if kind in ("line", "area") and len(good) > 1:
        groups = {}
        for r in good:
            groups.setdefault(r.get(series) if series else None, []).append(r)
        gw = max(len(_label(g)) for g in groups) if series else 0
        for g, rs in groups.items():
            name = f"{_label(g):<{gw}} " if series else ""
            out.append(f"trend {name}{_spark([r[y] for r in rs])}  {rs[0][x]} → {rs[-1][x]}")
    shown = good[:max_rows]
    labels = [_label(f"{r[x]} · {r.get(series)}" if series else r[x]) for r in shown]
    lw = max(len(s) for s in labels)
    top = max(abs(r[y]) for r in good)
    for lab, r in zip(labels, shown):
        bar = _bar(r[y], top, width)
        out.append(f"{lab:<{lw}} {bar:<{width}} {fmt_num(r[y])}")
    notes = []
    if len(good) > max_rows:
        notes.append(f"{len(good) - max_rows} more rows")
    if skipped:
        notes.append(f"{skipped} empty skipped")
    if notes:
        out.append("… " + ", ".join(notes) + " (see the browser chart)")
    return "\n".join(out)


_THEME = {
    "background": "#1a1b26",
    "font": "ui-sans-serif, -apple-system, 'Segoe UI', sans-serif",
    "view": {"stroke": None},
    "axis": {"labelColor": "#c0caf5", "titleColor": "#a9b1d6", "gridColor": "#2a2e42", "domainColor": "#414868",
             "tickColor": "#414868", "labelFontSize": 12, "titleFontSize": 12, "labelLimit": 220},
    "legend": {"labelColor": "#c0caf5", "titleColor": "#a9b1d6", "orient": "bottom"},
    "range": {"category": ["#a78bfa", "#7aa2f7", "#9ccc65", "#e0af68", "#f7768e", "#bb9af7", "#73daca", "#ff9e64",
                           "#c0caf5", "#41a6b5"]},
    "bar": {"color": "#a78bfa"}, "line": {"color": "#a78bfa", "strokeWidth": 2.5},
    "point": {"color": "#a78bfa", "filled": True}, "area": {"color": "#a78bfa", "opacity": 0.35},
}


def _axis_format(rows, y):
    """'~s' turns 0.05 into '50m', so only use SI suffixes for big numbers; shares and pct columns as percents."""
    top = max((abs(r[y]) for r in rows if _is_num(r.get(y))), default=0)
    if top >= 1000:
        return "~s"
    if top <= 1.5 and re.search(r"pct|share|rate|ratio", y.lower()):
        return ".1~%"
    return ",~g"


def _spec(rows, x, y, kind, series):
    xt = infer_x_type(rows, x)
    if xt == "nominal":  # name empty labels instead of letting Vega print "null"
        rows = [{**r, x: _label(r.get(x), 10_000)} for r in rows]
    vl_x = {"temporal": "temporal", "year": "ordinal", "quantitative": "quantitative"}.get(xt, "nominal")
    num = {"field": y, "type": "quantitative", "axis": {"format": _axis_format(rows, y)}}
    if kind == "hbar":
        enc = {"y": {"field": x, "type": "nominal", "sort": "-x", "title": None}, "x": num}
    elif kind == "bar":
        enc = {"x": {"field": x, "type": vl_x, "sort": None if vl_x == "nominal" else "ascending",
                     "axis": {"labelAngle": -40} if vl_x == "nominal" else {}}, "y": num}
    elif kind == "scatter":
        enc = {"x": {"field": x, "type": vl_x, "scale": {"zero": False}}, "y": {**num, "scale": {"zero": False}}}
    else:  # line / area
        enc = {"x": {"field": x, "type": "ordinal" if vl_x == "nominal" else vl_x, "sort": None,
                     "axis": {"labelAngle": 0, "labelOverlap": True} if xt == "year" else {}}, "y": num}
    if series:
        enc["color"] = {"field": series, "type": "nominal"}
    enc["tooltip"] = [{"field": k, "type": "quantitative" if _is_num(rows[0].get(k)) else "nominal"}
                      for k in rows[0]] if rows else []
    mark = {"hbar": "bar", "scatter": "point"}.get(kind, kind)
    n_cats = len({r.get(x) for r in rows})
    return {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "width": "container", "height": max(280, 22 * n_cats) if kind == "hbar" else 420,
        "autosize": {"type": "fit-x", "contains": "padding"},
        "data": {"values": rows},
        "mark": {"type": mark, "tooltip": True, **({"point": True} if kind == "line" else {}),
                 **({"cornerRadiusEnd": 2} if mark == "bar" else {})},
        "encoding": enc,
        "config": _THEME,
    }


def _table(rows, cap=500):
    if not rows:
        return ""
    cols = list(rows[0])
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    body = "".join("<tr>" + "".join(f"<td>{html.escape('' if r.get(c) is None else str(r.get(c)))}</td>" for c in cols)
                   + "</tr>" for r in rows[:cap])
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  body {{ margin: 0; background: #1a1b26; color: #c0caf5; font: 15px/1.5 ui-sans-serif, -apple-system, sans-serif; }}
  main {{ max-width: 1100px; margin: 0 auto; padding: 28px 20px 40px; }}
  .brand {{ font: 700 12px ui-monospace, Menlo, monospace; letter-spacing: .2em; color: #a78bfa; }}
  h1 {{ font-size: 22px; margin: 6px 0 18px; color: #e6edf3; font-weight: 600; }}
  #chart {{ width: 100%; }}
  footer {{ margin-top: 18px; font-size: 13px; color: #7f87a8; }}
  details {{ margin-top: 22px; }} summary {{ cursor: pointer; color: #a78bfa; }}
  .tbl {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; font-size: 13px; margin-top: 10px; }}
  th, td {{ text-align: left; padding: 4px 10px; border-bottom: 1px solid #2a2e42; white-space: nowrap; }}
  th {{ color: #a9b1d6; }}
  .vega-embed summary {{ opacity: .6; }}
  @media (max-width: 600px) {{ main {{ padding: 18px 12px; }} h1 {{ font-size: 18px; }}
    .vega-embed.has-actions {{ padding-right: 0; }} .vega-embed details {{ display: none; }} }}
</style></head>
<body><main>
<div class="brand">RIAGRAPH</div>
<h1>{title}</h1>
<div id="chart"></div>
<footer>{footer} · data as of {as_of}</footer>
<details><summary>Data ({n} rows)</summary><div class="tbl">{table}</div></details>
</main>
<script src="https://cdn.jsdelivr.net/npm/vega@5.33.1/build/vega.min.js" integrity="sha384-NMXhl2TbCXxcN7o4ROC56Funm78m4AylL8gMg/7Kn4YU+wrm23K9l7cY8lDRXQ9d" crossorigin="anonymous"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-lite@5.23.0/build/vega-lite.min.js" integrity="sha384-D9LYH0esGjcxQJsBuxOuXtCDJGXRWW1+KhluzWPqi0rLJmiR/ygPChefaD+rFFDQ" crossorigin="anonymous"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-embed@6.29.0/build/vega-embed.min.js" integrity="sha384-M+Ax7e/WFJpxSOF09HzI+Sj4wg9ottVd/uxmV2ItGGh02fLH28t2FAOJx3TJBap5" crossorigin="anonymous"></script>
<script>
const spec = {spec};
vegaEmbed("#chart", spec, {{actions: {{export: true, source: false, compiled: false, editor: false}}}})
  .catch(e => {{ document.getElementById("chart").textContent = "Chart needs internet to load (" + e + "). The data is below."; }});
</script>
</body></html>
"""


def html_chart(rows, x, y, kind, title=None, series=None, as_of=None):
    title = title or f"{y} by {x}"
    spec = json.dumps(_spec(rows, x, y, kind, series), default=str).replace("</", "<\\/")
    return _PAGE.format(title=html.escape(title), footer=html.escape(FOOTER), as_of=html.escape(str(as_of)),
                        n=len(rows), table=_table(rows), spec=spec)


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "chart"


def make_chart(con, query, kind=None, x=None, y=None, series=None, title=None, open_browser=True, limit=500,
               save=True):
    """save=False (the hosted server): no HTML file, just the text chart."""
    r = queries.sql(con, query, limit)
    if "error" in r:
        return r
    cols, rows = r["columns"], r["rows"]
    if len(cols) < 2:
        return {"error": "a chart needs two columns: a label or x value, then a number (y)"}
    for name in (x, y, series):
        if name is not None and name not in cols:
            return {"error": f"no column {name!r}; the query returned {cols}"}
    x = x or cols[0]
    if y is None:
        y = next((c for c in cols if c not in (x, series) and any(_is_num(row[c]) for row in rows)), None)
        if y is None:
            return {"error": f"no numeric column to plot; the query returned {cols}"}
    if not any(_is_num(row[y]) for row in rows):
        return {"error": f"column {y!r} has no numbers to plot"}
    kind = kind or pick_kind(infer_x_type(rows, x))
    if kind not in KINDS:
        return {"error": f"kind must be one of {list(KINDS)}"}
    as_of = queries.as_of(con)
    title = title or f"{y} by {x}"
    path = None
    if save:
        out_dir = data.home() / "charts"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{dt.datetime.now():%Y-%m-%d-%H%M%S}-{_slug(title)}.html"
        path.write_text(html_chart(rows, x, y, kind, title, series, as_of))
    opened = bool(save and open_browser and not os.environ.get("RIAGRAPH_NO_OPEN"))
    if opened:
        webbrowser.open(path.as_uri())
    return {"as_of": as_of, "title": title, "kind": kind, "x": x, "y": y, "series": series,
            "row_count": len(rows), "truncated": r["truncated"], "path": str(path) if path else None, "opened_in_browser": opened,
            "text_chart": text_chart(rows, x, y, kind, series)}
