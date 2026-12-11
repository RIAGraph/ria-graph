import re

from riagraph import banner, cli

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def test_glyphs_are_rectangular():
    for ch, g in banner.GLYPHS.items():
        assert len(g) == banner.HEIGHT, ch
        assert len({len(row) for row in g}) == 1, ch


def test_plain_render_is_four_lines_of_blocks():
    lines = banner.render("RIAGRAPH", color=None).splitlines()
    assert len(lines) == 4  # 7 pixel rows + 1 shadow row, two per line
    assert all(set(line) <= set(" ▀▄█") for line in lines)
    assert "█" in lines[0] or "▀" in lines[0]


def test_truecolor_and_256_render_same_shape():
    tc = banner.render("RIAGRAPH", color="truecolor")
    c256 = banner.render("RIAGRAPH", color="256")
    plain = banner.render("RIAGRAPH", color=None)
    assert "\x1b[38;2;" in tc and "\x1b[38;5;" in c256
    assert "\x1b[38;2;" not in c256
    # strip colors: same glyph shape (shadow cells may render as blocks in color)
    assert len(ANSI.sub("", tc).splitlines()) == len(plain.splitlines())
    assert all(line.endswith("\x1b[0m") for line in tc.splitlines())


def test_color_mode_detection():
    assert banner.color_mode(tty=False, env={}) is None
    assert banner.color_mode(tty=True, env={"NO_COLOR": "1"}) is None
    assert banner.color_mode(tty=True, env={"COLORTERM": "truecolor"}) == "truecolor"
    assert banner.color_mode(tty=True, env={"TERM": "xterm-256color"}) == "256"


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
    assert "▀" in out and "data as of 2026-12-11" in out


def test_help_prints_banner_then_usage(capsys, monkeypatch):
    monkeypatch.setattr(cli, "_status", lambda: {"installed": False})
    try:
        cli.main(["--help"])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert "▀" in out and "usage: riagraph" in out and "chart" in out
