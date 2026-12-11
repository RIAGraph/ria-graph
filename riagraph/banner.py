"""The blocky gradient wordmark shown by a bare `riagraph` (never in `riagraph mcp`: stdout is the protocol there)."""

import os
import sys

HEIGHT = 7
_G = {
    "R": ["#####.", "##..##", "##..##", "#####.", "##.##.", "##..##", "##..##"],
    "I": ["######", "..##..", "..##..", "..##..", "..##..", "..##..", "######"],
    "A": [".####.", "##..##", "##..##", "######", "##..##", "##..##", "##..##"],
    "G": [".#####", "##....", "##....", "##.###", "##..##", "##..##", ".#####"],
    "P": ["#####.", "##..##", "##..##", "#####.", "##....", "##....", "##...."],
    "H": ["##..##", "##..##", "##..##", "######", "##..##", "##..##", "##..##"],
}
GLYPHS = {k: [row.replace(".", " ") for row in v] for k, v in _G.items()}

TOP, BOTTOM, SHADOW = (214, 238, 176), (70, 122, 48), (34, 52, 30)
GREEN, DIM, BOLD, RESET = (156, 204, 101), "\x1b[2m", "\x1b[1m", "\x1b[0m"


def color_mode(tty=None, env=None):
    env = os.environ if env is None else env
    tty = sys.stdout.isatty() if tty is None else tty
    if not tty or "NO_COLOR" in env:
        return None
    return "truecolor" if env.get("COLORTERM", "").lower() in ("truecolor", "24bit") else "256"


def _mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def _code(rgb, mode, ground=38):
    if mode == "truecolor":
        return f"\x1b[{ground};2;{rgb[0]};{rgb[1]};{rgb[2]}m"
    r, g, b = (round(c / 255 * 5) for c in rgb)
    return f"\x1b[{ground};5;{16 + 36 * r + 6 * g + b}m"


def _pixels(text, shadow):
    cols = sum(len(GLYPHS[ch][0]) + 1 for ch in text) + 1
    grid = [[None] * cols for _ in range(HEIGHT + 1)]
    layers = ([(1, SHADOW)] if shadow else []) + [(0, None)]
    for off, fixed in layers:
        c0 = 0
        for ch in text:
            g = GLYPHS[ch]
            for r, row in enumerate(g):
                for c, px in enumerate(row):
                    if px == "#":
                        grid[r + off][c0 + c + off] = fixed or _mix(TOP, BOTTOM, r / (HEIGHT - 1))
            c0 += len(g[0]) + 1
    return grid


def render(text="RIAGRAPH", color=None, indent="  "):
    """Two pixel rows per line with half blocks; color=None/'256'/'truecolor'."""
    grid = _pixels(text, shadow=color is not None)
    lines = []
    for i in range(0, len(grid), 2):
        top, bot = grid[i], grid[i + 1] if i + 1 < len(grid) else [None] * len(grid[i])
        cells = []
        for t, b in zip(top, bot):
            ch = "█" if t and b else "▀" if t else "▄" if b else " "
            if color is None:
                cells.append(ch)
            elif ch == " ":
                cells.append(f"{RESET} ")
            elif t and b:
                cells.append(f"{RESET}{_code(t, color)}{_code(b, color, 48)}▀")
            else:
                cells.append(f"{RESET}{_code(t or b, color)}{ch}")
        line = indent + "".join(cells)
        lines.append(line + RESET if color else line.rstrip())
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


EXAMPLES = [
    ('riagraph query "select state, count(*) n from firms group by 1 order by 2 desc"', "ask with SQL"),
    ("riagraph chart \"select year, end_aum_b from aum_industry where size_band='all' order by 1\"",
     "chart it (terminal + browser)"),
    ("claude mcp add riagraph -- riagraph mcp", "let Claude Code use it"),
    ("riagraph --help", "every command"),
]


def screen(status, color=None):
    def paint(s, rgb=None, style=""):
        return f"{style}{_code(rgb, color) if rgb else ''}{s}{RESET}" if color else s

    out = ["", render("RIAGRAPH", color), "",
           paint("  open data on every RIA, its advisors and owners · public SEC, IAPD and DOL filings", style=DIM)]
    if status.get("installed"):
        out.append("  " + paint("●", GREEN) + f" data as of {status.get('as_of')} · {status.get('tables')} tables")
    else:
        out.append("  " + paint("○", (224, 175, 104)) + " no data yet: run " + paint("riagraph data update", GREEN))
    out.append("")
    for cmd, what in EXAMPLES:
        out.append("  " + paint(what, style=DIM))
        out.append("    " + paint(cmd, GREEN))
    out.append("")
    return "\n".join(out)
