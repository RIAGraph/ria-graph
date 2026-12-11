"""The blocky gradient wordmark shown by a bare `riagraph` (never in `riagraph mcp`: stdout is the protocol there)."""

import os
import re
import sys

HEIGHT = 5
_G = {
    "R": ["######.", "##...##", "######.", "##..##.", "##...##"],
    "I": ["#######", "..###..", "..###..", "..###..", "#######"],
    "A": [".#####.", "##...##", "#######", "##...##", "##...##"],
    "G": [".######", "##.....", "##..###", "##...##", ".#####."],
    "P": ["######.", "##...##", "######.", "##.....", "##....."],
    "H": ["##...##", "##...##", "#######", "##...##", "##...##"],
}
PIXEL = "▇"  # 7/8 block: the thin gap above each row reads as a scanline
GLYPHS = {k: [row.replace(".", " ") for row in v] for k, v in _G.items()}

TOP, BOTTOM, SHADOW = (240, 222, 255), (124, 58, 237), (52, 30, 84)
ACCENT, WARN, DIM, BOLD, RESET = (192, 160, 255), (224, 175, 104), "\x1b[2m", "\x1b[1m", "\x1b[0m"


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


def _exterior(grid):
    """Empty cells reachable from the edge; the holes inside R, A, P stay out so the shadow doesn't fill them."""
    h, w = len(grid), len(grid[0])
    seen, stack = set(), [(r, c) for r in range(h) for c in (0, w - 1)] + [(r, c) for c in range(w) for r in (0, h - 1)]
    while stack:
        r, c = stack.pop()
        if (r, c) in seen or not (0 <= r < h and 0 <= c < w) or grid[r][c]:
            continue
        seen.add((r, c))
        stack += [(r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)]
    return seen


def _pixels(text, shadow):
    cols = sum(len(GLYPHS[ch][0]) + 1 for ch in text) + 1
    grid = [[None] * cols for _ in range(HEIGHT + 1)]
    c0 = 0
    for ch in text:
        g = GLYPHS[ch]
        for r, row in enumerate(g):
            for c, px in enumerate(row):
                if px == "#":
                    grid[r][c0 + c] = _mix(TOP, BOTTOM, r / (HEIGHT - 1))
        c0 += len(g[0]) + 1
    if shadow:
        outside = _exterior(grid)
        for r in range(HEIGHT):
            for c in range(cols - 1):
                if grid[r][c] and SHADOW != grid[r][c] and (r + 1, c + 1) in outside:
                    grid[r + 1][c + 1] = SHADOW
    return grid


def render(text="RIAGRAPH", color=None, indent="  "):
    """One terminal line per pixel row; each pixel is a 7/8 block, so a thin gap between rows reads as a scanline.
    color=None/'256'/'truecolor'; color adds the gradient and a drop shadow one pixel down and right."""
    grid = _pixels(text, shadow=color is not None)
    lines = []
    for row in grid:
        if color is None:
            line = indent + "".join(PIXEL if px else " " for px in row)
            lines.append(line.rstrip())
        else:
            lines.append(indent + "".join(f"{RESET}{_code(px, color)}{PIXEL}" if px else f"{RESET} " for px in row) + RESET)
    while lines and not ANSI_FREE(lines[-1]).strip():
        lines.pop()
    return "\n".join(lines)


def ANSI_FREE(s):  # noqa: N802 - tiny helper, reads like a constant filter
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


EXAMPLES = [
    ('riagraph query "select state, count(*) n from firms group by 1"', "ask with SQL"),
    ("riagraph chart \"select year, firms from aum_industry where size_band='all'\"",
     "chart it (terminal + browser)"),
    ("claude mcp add riagraph -- riagraph mcp", "let Claude Code use it"),
    ("riagraph --help", "every command"),
]


def screen(status, color=None):
    def paint(s, rgb=None, style=""):
        return f"{style}{_code(rgb, color) if rgb else ''}{s}{RESET}" if color else s

    out = ["", render("RIAGRAPH", color), "",
           paint("  open data on every RIA, its advisors and owners · SEC, IAPD, DOL filings", style=DIM)]
    if status.get("installed"):
        out.append("  " + paint("●", ACCENT) + f" data as of {status.get('as_of')} · {status.get('tables')} tables")
    else:
        out.append("  " + paint("○", WARN) + " no data yet: run " + paint("riagraph data update", ACCENT))
    out.append("")
    for cmd, what in EXAMPLES:
        out.append("  " + paint(f"# {what}", style=DIM))
        out.append("  " + paint(cmd, ACCENT))
    out.append("")
    return "\n".join(out)


def svg(text="RIAGRAPH", cell=(12, 24), pad=(36, 30)):
    """The same wordmark as an SVG for the README: one rect per terminal pixel, 7/8 tall for the scanline gap."""
    grid = _pixels(text, shadow=True)
    while not any(grid[-1]):
        grid.pop()
    cw, ch = cell
    w = max(c for row in grid for c, px in enumerate(row) if px) + 1
    width, height = w * cw + 2 * pad[0], len(grid) * ch + 2 * pad[1] + 34
    rects = []
    for r, row in enumerate(grid):  # one rect per same-colored run: no hairline seams between pixels
        c = 0
        while c < len(row):
            px, n = row[c], 1
            while c + n < len(row) and px and row[c + n] == px:
                n += 1
            if px:
                rects.append(f'<rect class="px" x="{pad[0] + c * cw}" y="{pad[1] + r * ch + ch // 8}" '
                             f'width="{n * cw}" height="{ch - ch // 8}" fill="rgb({px[0]},{px[1]},{px[2]})"/>')
            c += n
    rects = "".join(rects)
    tag = "open data on every RIA, its advisors and owners"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-label="RIAGraph" shape-rendering="crispEdges"><title>RIAGraph</title>'
            f'<rect width="{width}" height="{height}" rx="14" fill="#14111f"/>{rects}'
            f'<text x="{pad[0]}" y="{height - pad[1] + 4}" fill="#a78bfa" font-size="17" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,monospace">{tag}</text></svg>\n')


if __name__ == "__main__" and sys.argv[1:] == ["--svg"]:
    sys.stdout.write(svg())
