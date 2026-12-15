import json
import re

import pytest

from riagraph import charts, data


def test_fmt_num():
    assert charts.fmt_num(0) == "0"
    assert charts.fmt_num(12) == "12"
    assert charts.fmt_num(12.345) == "12.3"
    assert charts.fmt_num(1234) == "1.2k"
    assert charts.fmt_num(-2_500_000) == "-2.5M"
    assert charts.fmt_num(3_100_000_000) == "3.1B"
    assert charts.fmt_num(0.0412) == "0.041"


def test_infer_x_type():
    assert charts.infer_x_type([{"d": "2025-01-31"}, {"d": "2025-02-28"}], "d") == "temporal"
    assert charts.infer_x_type([{"year": 2014}, {"year": 2015}], "year") == "year"
    assert charts.infer_x_type([{"n": 1.5}, {"n": 900}], "n") == "quantitative"
    assert charts.infer_x_type([{"s": "CO"}, {"s": None}], "s") == "nominal"


def test_pick_kind():
    assert charts.pick_kind("year") == "line"
    assert charts.pick_kind("temporal") == "line"
    assert charts.pick_kind("nominal") == "hbar"
    assert charts.pick_kind("quantitative") == "scatter"


def test_text_bar_chart_scales_and_labels():
    rows = [{"state": "CA", "firms": 100}, {"state": "TX", "firms": 50}, {"state": "CO", "firms": 0}]
    out = charts.text_chart(rows, "state", "firms", "hbar", width=20)
    lines = out.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("CA") and lines[0].endswith("100")
    assert lines[0].count("█") == 20
    assert lines[1].count("█") == 10
    assert "█" not in lines[2] and lines[2].endswith("0")
    # labels padded to the same width so bars line up
    assert lines[0].index("█") == lines[1].index("█")


def test_text_chart_partial_blocks_and_negatives():
    rows = [{"k": "a", "v": 10}, {"k": "b", "v": 1.5}, {"k": "c", "v": -5}]
    out = charts.text_chart(rows, "k", "v", "hbar", width=8)
    a, b, c = out.splitlines()
    assert a.count("█") == 8
    assert b.count("█") == 1 and any(ch in b for ch in "▏▎▍▌▋▊▉")  # 1.2 cells: one full + a fraction
    assert "▓" in c and c.endswith("-5")  # negatives drawn in a different shade, sign kept


def test_text_chart_skips_nulls_truncates_labels_and_caps_rows():
    rows = [{"k": "x" * 60, "v": 1}, {"k": "nil", "v": None}] + [{"k": f"r{i}", "v": i} for i in range(50)]
    out = charts.text_chart(rows, "k", "v", "hbar", width=10, max_rows=5)
    lines = out.splitlines()
    assert all(len(line) < 80 for line in lines)
    assert "…" in lines[0]
    assert "nil" not in out
    assert lines[-1] == "… 46 more rows, 1 empty skipped (see the browser chart)"


def test_text_line_chart_keeps_x_order_and_adds_sparkline():
    rows = [{"year": 2014 + i, "aum": v} for i, v in enumerate([1, 4, 2, 8])]
    out = charts.text_chart(rows, "year", "aum", "line", width=8)
    lines = out.splitlines()
    assert lines[0].startswith("trend ") and lines[0].endswith("2014 → 2017")
    assert [line[:4] for line in lines[1:]] == ["2014", "2015", "2016", "2017"]


def test_text_scatter_grid():
    rows = [{"x": i, "y": i * i} for i in range(10)]
    out = charts.text_chart(rows, "x", "y", "scatter", width=20, height=6)
    grid = [line for line in out.splitlines() if line.startswith("│")]
    assert len(grid) == 6
    assert "•" in grid[0] and "•" in grid[-1]  # top row holds the max, bottom row the min
    assert "x: 0 → 9" in out and "y: 0 → 81" in out


def test_text_chart_with_series_prefixes_labels():
    rows = [{"y": 2024, "s": "a", "v": 1}, {"y": 2024, "s": "b", "v": 2}]
    out = charts.text_chart(rows, "y", "v", "line", series="s", width=4)
    assert "2024 · a" in out and "2024 · b" in out
    rows = [{"y": 2020 + i // 2, "s": "ab"[i % 2], "v": i} for i in range(6)]
    trends = [line for line in charts.text_chart(rows, "y", "v", "line", series="s").splitlines()
              if line.startswith("trend")]
    assert len(trends) == 2 and trends[0].startswith("trend a ") and trends[1].endswith("2020 → 2022")


def test_html_chart_is_self_contained_and_escaped():
    rows = [{"name": "</script><b>x", "aum": 5}]
    page = charts.html_chart(rows, "name", "aum", "hbar", title="Top <firms>", as_of="2026-12-11")
    assert page.startswith("<!DOCTYPE html>")
    assert "</script><b>" not in page.split("<script", 2)[-1].split("</script>")[0]  # no breakout from the data
    assert "Top &lt;firms&gt;" in page
    assert "data as of 2026-12-11" in page
    spec = json.loads(re.search(r"const spec = (.*?);\n", page, re.S).group(1).replace("<\\/", "</"))
    assert spec["mark"]["type"] == "bar"
    assert spec["encoding"]["y"]["field"] == "name"  # hbar: names down the side
    assert spec["encoding"]["x"]["field"] == "aum"
    assert spec["data"]["values"] == rows


def test_html_chart_line_with_series_and_years():
    rows = [{"year": 2020, "s": "a", "v": 1}]
    page = charts.html_chart(rows, "year", "v", "line", series="s", as_of="x")
    spec = json.loads(re.search(r"const spec = (.*?);\n", page, re.S).group(1))
    assert spec["mark"]["type"] == "line"
    assert spec["encoding"]["x"]["type"] == "ordinal"
    assert spec["encoding"]["color"]["field"] == "s"


@pytest.fixture
def con(built_db):
    c = data.connect(built_db)
    yield c
    c.close()


def test_make_chart_writes_file_and_returns_text(con, tmp_path, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path))
    opened = []
    monkeypatch.setattr(charts.webbrowser, "open", lambda url: opened.append(url))
    r = charts.make_chart(con, "select name, aum_m from firms order by aum_m desc", title="AUM by firm")
    assert r["as_of"] == "2026-01-15"
    assert r["kind"] == "hbar" and r["x"] == "name" and r["y"] == "aum_m"
    assert "ACME WEALTH" in r["text_chart"]
    assert r["path"].startswith(str(tmp_path / "charts")) and r["path"].endswith("-aum-by-firm.html")
    assert opened == [f"file://{r['path']}"]
    assert "ACME WEALTH" in open(r["path"]).read()


def test_make_chart_no_open_and_errors(con, tmp_path, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_HOME", str(tmp_path))
    monkeypatch.setenv("RIAGRAPH_NO_OPEN", "1")
    monkeypatch.setattr(charts.webbrowser, "open", lambda url: pytest.fail("should not open"))
    r = charts.make_chart(con, "select state, count(*) n from firms group by 1")
    assert r["y"] == "n" and "path" in r
    assert "error" in charts.make_chart(con, "select name from firms")  # needs two columns
    assert "error" in charts.make_chart(con, "select name, state from firms")  # y must be numeric
    assert "error" in charts.make_chart(con, "select name, aum_m from firms", y="nope")
    assert "error" in charts.make_chart(con, "select nope from nowhere")
    assert "error" in charts.make_chart(con, "select name, aum_m from firms", kind="pie")


def test_text_chart_names_empty_labels():
    out = charts.text_chart([{"s": None, "v": 2}, {"s": " ", "v": 1}], "s", "v", "hbar", width=4)
    assert out.splitlines()[0].startswith("(none)") and out.splitlines()[1].startswith("(blank)")


def test_html_chart_names_empty_labels_and_keeps_years_flat():
    spec = json.loads(re.search(r"const spec = (.*?);\n", charts.html_chart(
        [{"s": None, "v": 1}], "s", "v", "hbar"), re.S).group(1))
    assert spec["data"]["values"][0]["s"] == "(none)"
    spec = json.loads(re.search(r"const spec = (.*?);\n", charts.html_chart(
        [{"year": 2020, "v": 1}], "year", "v", "line"), re.S).group(1))
    assert spec["encoding"]["x"]["axis"]["labelAngle"] == 0


def test_axis_format():
    assert charts._axis_format([{"v": 2_500_000}], "v") == "~s"
    assert charts._axis_format([{"v": 0.05}, {"v": -0.6}], "organic_pct_median") == ".1~%"
    assert charts._axis_format([{"v": 0.05}], "beta") == ",~g"
    assert charts._axis_format([{"v": 450}], "firms") == ",~g"


def test_html_chart_pins_scripts_with_integrity():
    page = charts.html_chart([{"a": "x", "b": 1}], "a", "b", "hbar", as_of="x")
    tags = re.findall(r"<script src=[^>]*>", page)
    assert len(tags) == 3
    for t in tags:
        assert re.search(r'src="https://cdn\.jsdelivr\.net/npm/vega(-lite|-embed)?@\d+\.\d+\.\d+/build/[\w.-]+\.min\.js"', t)
        assert re.search(r'integrity="sha384-[A-Za-z0-9+/=]{64}"', t) and 'crossorigin="anonymous"' in t
