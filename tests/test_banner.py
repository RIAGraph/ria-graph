import re

from riagraph import banner, cli

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def test_glyphs_are_rectangular():
    for ch, g in banner.GLYPHS.items():
        assert len(g) == banner.HEIGHT, ch
        assert len({len(row) for row in g}) == 1, ch


def test_plain_render_is_one_scanline_per_pixel_row():
    lines = banner.render("RIAGRAPH", color=None).splitlines()
    assert len(lines) == banner.HEIGHT  # one terminal line per pixel row
    assert all(set(line) <= {" ", banner.PIXEL} for line in lines)
    assert max(len(line) for line in lines) <= 70  # fits an 80-column terminal


def test_gradient_is_purple():
    top, bottom = banner.TOP, banner.BOTTOM
    for r, g, b in (top, bottom):
        assert b > g and r > g  # purple: red and blue over green
    assert sum(top) > sum(bottom)  # light at the top, deep at the bottom


def test_truecolor_and_256_render_same_shape():
    tc = banner.render("RIAGRAPH", color="truecolor")
    c256 = banner.render("RIAGRAPH", color="256")
    plain = banner.render("RIAGRAPH", color=None)
    assert "\x1b[38;2;" in tc and "\x1b[38;5;" in c256
    assert "\x1b[38;2;" not in c256
    # strip colors: same glyph shape (shadow cells may render as blocks in color)
    assert len(ANSI.sub("", tc).splitlines()) == len(plain.splitlines()) + 1  # + the drop-shadow row
    assert all(line.endswith("\x1b[0m") for line in tc.splitlines())


def test_color_mode_detection():
    assert banner.color_mode(tty=False, env={}) is None
    assert banner.color_mode(tty=True, env={"NO_COLOR": "1"}) is None
    assert banner.color_mode(tty=True, env={"COLORTERM": "truecolor"}) == "truecolor"
    assert banner.color_mode(tty=True, env={"TERM": "xterm-256color"}) == "256"


def test_screen_fits_80_columns():
    s = banner.screen({"installed": True, "as_of": "2026-12-11", "tables": 34}, color=None)
    assert max(len(line) for line in s.splitlines()) <= 80


def test_screen_shows_status_and_examples():
    s = banner.screen({"installed": True, "as_of": "2026-12-11", "tables": 34}, color=None)
    assert "data as of 2026-12-11" in s and "34 tables" in s
    assert "riagraph chart" in s and "claude mcp add riagraph" in s
    s = banner.screen({"installed": False}, color=None)
    assert "riagraph data update" in s


def test_bare_riagraph_prints_banner(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_status", lambda: {"installed": True, "as_of": "2026-12-11", "tables": 34})
    cli.main([])
    out = capsys.readouterr().out
    assert banner.PIXEL in out and "data as of 2026-12-11" in out


def test_help_prints_banner_then_usage(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_status", lambda: {"installed": False})
    try:
        cli.main(["--help"])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert banner.PIXEL in out and "usage: riagraph" in out and "chart" in out


def test_shadow_stays_out_of_letter_holes():
    grid = banner._pixels("R", shadow=True)
    assert grid[1][2] is None and grid[1][3] is None  # inside the R's bowl
    assert grid[banner.HEIGHT][1] == banner.SHADOW  # below the left stem


def test_svg_wordmark_matches_terminal_banner():
    from pathlib import Path
    svg = banner.svg()
    assert svg.startswith("<svg") and 'viewBox="' in svg and "<title>RIAGraph</title>" in svg
    grid = banner._pixels("RIAGRAPH", shadow=True)
    import re
    widths = [int(w) for w in re.findall(r'class="px" x="\d+" y="\d+" width="(\d+)"', svg)]
    assert sum(widths) == 12 * sum(1 for row in grid for px in row if px)  # every pixel drawn once
    assert "rgb(240,222,255)" in svg and "rgb(124,58,237)" in svg  # same purple gradient as the terminal
    committed = Path(__file__).resolve().parents[1] / "docs" / "banner.svg"
    assert committed.read_text() == svg, "regenerate: python -m riagraph.banner --svg > docs/banner.svg"
