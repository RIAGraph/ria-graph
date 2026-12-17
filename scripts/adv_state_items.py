"""Form ADV Items 5-7 (services, client types, fees, other businesses, affiliations, wrap, SMA mix) for firms the SEC's
structured files skip, mainly state-registered advisers.

The SEC monthly adviser file only lists SEC-registered firms, and `pdftotext` drops the checkboxes of the IAPD Form ADV
PDF. The PDF draws each checkbox and radio button as a small image (12x12 box, 17x21 radio), so this script reads the
PDF with pdfium, classifies each image as checked or not from its pixels, and writes the page text with the marks
inline: `[x]`/`[ ]` for boxes, `(o)`/`( )` for radios (in a Yes/No row the first radio is Yes).

  fetch [--date D] [--workers 5] [--limit N] [--kinds state]
      reports.adviserinfo.sec.gov/reports/ADV/<crd>/PDF/<crd>.pdf for each firm in data/events/snapshot/firms.json.gz
      -> data/raw/adv_marked/<date>/<crd>.txt.gz (marked text; the PDF is not kept). Resumable; capped at RATE
      requests/second overall. Needs SEC_UA (declared User-Agent).
  items --marked data/raw/adv_marked/<date> --out items_state.csv.gz
      parse a folder of marked text into adv_items rows (year='current', filed = the filing's date).

adv_schedules.py build merges these rows into items.csv.gz (newest folder under data/raw/adv_marked, or --marked);
for a firm in both sources the newer filing wins. Needs the pipeline extra (pypdfium2, pillow) for `fetch`.
"""
import argparse
import csv
import gzip
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import adv_schedules as ad  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "raw" / "adv_marked"
SNAP = ROOT / "data" / "events" / "snapshot" / "firms.json.gz"
URL = "https://reports.adviserinfo.sec.gov/reports/ADV/{0}/PDF/{0}.pdf"
RATE = 4.0

# --- PDF -> marked text -------------------------------------------------------------------------------------------


def _dark(img, box):
    px = img.crop(box).tobytes()
    return sum(b < 100 for b in px) / len(px)


def classify(img):
    """Grayscale PIL image of a form control -> '[x]', '[ ]', '(o)', '( )', or None if it isn't one."""
    w, h = img.size
    if (w, h) == (12, 12):  # checkbox: a tick fills the inside
        return "[x]" if _dark(img, (3, 3, 10, 10)) > 0.1 else "[ ]"
    if (w, h) == (17, 21):  # radio on a dark background: a selected one has a dark dot in the ring
        return "(o)" if _dark(img, (7, 12, 11, 16)) > 0.5 else "( )"
    return None


def lines(items, tol=4):
    """(y middle, x, text) pieces -> text lines, pieces within tol points of height joined left to right."""
    out = []
    for mid, x, s in sorted(items):
        if out and abs(out[-1][0] - mid) < tol:
            out[-1][1].append((x, s))
        else:
            out.append([mid, [(x, s)]])
    return [" ".join(s for _, s in sorted(ws)) for _, ws in out]


def _page_items(page, raw):
    """Words and form-control marks on one page as (y middle, x, text), page coordinates, top down."""
    H = page.get_height()
    items, forms = [], {}
    for o in page.get_objects(max_depth=8):  # the page is one big form XObject: compose matrices down the tree
        m = o.get_matrix()
        if o.level > 0:
            m = m.multiply(forms[o.level - 1])
        if o.type == raw.FPDF_PAGEOBJ_FORM:
            forms[o.level] = m
        elif o.type == raw.FPDF_PAGEOBJ_IMAGE and 5 < m.a < 20 and 5 < m.d < 20:
            mid = H - (m.f + m.d / 2)
            if 0 <= mid <= H and (mk := classify(o.get_bitmap(render=False).to_pil().convert("L"))):
                items.append((mid, m.e, mk))
    tp = page.get_textpage()
    cur = None
    for i in range(tp.count_chars()):
        u = raw.FPDFText_GetUnicode(tp, i)
        if u == 0 or chr(u).isspace():
            cur = None
            continue
        left, bottom, right, top = tp.get_charbox(i, loose=True)
        mid = H - (bottom + top) / 2
        if not 0 <= mid <= H:  # text clipped off this page
            cur = None
            continue
        if cur and abs(cur[0] - mid) < 3 and left - cur[3] < 2.5:
            cur[2].append(chr(u))
            cur[3] = right
        else:
            cur = [mid, left, [chr(u)], right]
            items.append(cur)
    return [(it[0], it[1], it[2] if isinstance(it[2], str) else "".join(it[2])) for it in items]


def marked_text(data):
    """IAPD Form ADV PDF bytes -> text with checkbox/radio marks inline (pages separated by form feeds)."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    pdf = pdfium.PdfDocument(data)
    try:
        return "\n\f\n".join("\n".join(lines(_page_items(page, raw))) for page in pdf)
    finally:
        pdf.close()


# --- marked text -> Item 5-7 answers ------------------------------------------------------------------------------

BOX = re.compile(r"^\[(?P<on>[x ])\] \((?P<n>\d+)\)(?P<rest>.*)$")
ROMANS = "i|ii|iii|iv|v|vi|vii|viii|ix|x|xi|xii"
CLIENT_ROW = re.compile(r"^\((?P<l>[a-n])\) (?P<label>.*?)(?: (?P<n>\d[\d,]*))?(?: \[(?P<few>[x ])\])? \$(?: (?P<aum>[\d,.]+))?$")
OLD_CLIENT_ROW = re.compile(r"^\((?P<l>[a-m])\) .*?(?P<marks>(?: \([o ]\)){5,7})$")
OLD_LETTERS = dict(zip("abcdefghijklm", "abcdefghmijkn"))  # old 5D letter -> current letter
SMA_ROW = re.compile(rf"^\((?P<r>{ROMANS})\) .*?(?: (?P<pct>\d+(?:\.\d+)?) ?%)?(?: ?%)?$")
# (item key, first line of the item's region, line that ends it)
REGIONS = [("5E", r"^E\. You are compensated", r"^Item \d"),
           ("5G", r"^G\. What type\(s\) of advisory services", r"^H\. "),
           ("6A", r"^Item 6 Other Business Activities", r"^(B\. |If you engage in other business|SECTION 6)"),
           ("7A", r"^Item 7 Financial Industry Affiliations", r"^(Note that Item 7\.A\.|SECTION 7|Item 7 Private)")]


def _region(ls, start, stop):
    for i, s in enumerate(ls):
        if re.match(start, s):
            out = []
            for s2 in ls[i + 1:]:
                if re.match(stop, s2):
                    break
                out.append(s2)
            return out
    return []


def _yes(on):
    return "Y" if on == "x" else "N"


def parse_items(text):
    """Marked Form ADV text -> {key: value} with the keys adv_schedules' getters use ('5G1', '5G12-Other', '5D.a.1',
    'SMA.vi', '5I1', '5B2'...). Boxes are 'Y'/'N'; keys of items not found are absent."""
    ls = [s.strip() for s in text.splitlines()]
    v = {}
    for item, start, stop in REGIONS:
        n = 0
        for s in _region(ls, start, stop):
            if m := BOX.match(s):
                if int(m["n"]) <= n:  # numbering restarted: a different list
                    break
                n = int(m["n"])
                v[f"{item}{n}"] = _yes(m["on"])
                if item == "5G" and n == 12:
                    v["5G12-Other"] = re.sub(r"^\s*Other\s*\(specify\):\s*", "", m["rest"]).strip()
    for i, s in enumerate(ls):
        if s.startswith("(2) Approximately how many of the employees reported in 5.A. are registered representatives"):
            nxt = next((x for x in ls[i + 1:i + 4] if x), "")
            if re.fullmatch(r"\d[\d,]*", nxt):
                v["5B2"] = nxt.replace(",", "")
        elif s.startswith("I. (1) Do you participate in a wrap fee program?"):
            marks = re.findall(r"\((o| )\)", s[len("I. (1) Do you participate in a wrap fee program?"):])
            if len(marks) == 2 and marks.count("o") == 1:
                v["5I1"] = "Y" if marks[0] == "o" else "N"
        elif s.startswith("I. If you participate in a wrap fee program, do you (check all that apply):"):  # pre-2017
            boxes = [BOX.match(x) for x in ls[i + 1:i + 3]]
            if all(boxes):
                v["5I1"] = "Y" if any(b["on"] == "x" for b in boxes) else "N"
    for s in _region(ls, r"^Type of Client Client\(s\)", r"^(Compensation Arrangements|E\. )"):
        if m := CLIENT_ROW.match(s):
            v[f"5D.{m['l']}.1"] = m["n"] or ""
            if m["few"] is not None:
                v[f"5D.{m['l']}.2"] = _yes(m["few"])
            v[f"5D.{m['l']}.3"] = m["aum"] or ""
    # Filings before the 2017 form (Rev. 10/2012) give 5D as % ranges (radios; the first is "None") with other letters.
    for s in _region(ls, r"^\(1\) What types of clients do you have\?", r"^(Compensation Arrangements|E\. )"):
        if (m := OLD_CLIENT_ROW.match(s)) and m["l"] in OLD_LETTERS:
            marks = re.findall(r"\((o| )\)", m["marks"])
            if "o" in marks[1:]:
                v[f"5D.{OLD_LETTERS[m['l']]}.2"] = "Y"  # has clients of this type (count not given)
    sma = _region(ls, r"^SECTION 5\.K\.\(1\)", r"^(SECTION 5\.K\.\(2\)|SECTION [6-9]|Item \d)")
    for part, start in (("a", r"^\(a\) Asset Type Mid-year End of year"), ("b", r"^\(b\) Asset Type End of year")):
        for s in _region(sma, start, r"^(Generally describe|\([ab]\) Asset Type)"):
            if (m := SMA_ROW.match(s)) and m["pct"] is not None and not v.get(f"SMA.{m['r']}"):
                v[f"SMA.{m['r']}"] = m["pct"]
    return v


def getter(values):
    """parse_items output -> the key lookup adv_schedules.items_row takes."""
    return lambda key: values.get(key, "")


def filed_date(text):
    """The filing's date and time printed under the IAPD PDF's title -> 'YYYY-MM-DD'."""
    for s in text.splitlines()[:12]:
        if m := re.match(r"^\s*(\d{1,2})/(\d{1,2})/(\d{4}) \d{1,2}:\d{2}:\d{2} [AP]M\s*$", s):
            return f"{m[3]}-{int(m[1]):02d}-{int(m[2]):02d}"
    return ""


def state_items(marked_dir):
    """adv_items rows (year='current') for every <crd>.txt.gz in a folder of marked text that has Item 5."""
    out = []
    for p in sorted(Path(marked_dir).glob("*.txt.gz"), key=lambda p: p.name):
        try:
            with gzip.open(p, "rt", errors="replace") as fh:
                text = fh.read()
        except (OSError, EOFError):
            continue
        v = parse_items(text)
        if "5G1" not in v and "5E1" not in v:  # Item 5 missing from the PDF: no row, so older rows still count
            continue
        out.append({"crd": p.name.split(".")[0], "year": "current", "filed": filed_date(text),
                    **ad.items_row(getter(v))})
    return out


def latest_marked(folder=OUT):
    dirs = sorted(p for p in Path(folder).glob("20*") if p.is_dir())
    return dirs[-1] if dirs else None


# --- fetch --------------------------------------------------------------------------------------------------------

def firms(kinds, snap=SNAP):
    with gzip.open(snap, "rt") as fh:
        f = json.load(fh)
    return sorted((c for c, v in f.items() if v["kind"] in kinds), key=int)


_ua = _gap = None
_next = 0.0


def _init(ua, gap):
    global _ua, _gap
    _ua, _gap = ua, gap


def _wait():
    """Per-process pacing: each of N workers waits N/RATE seconds between its requests (RATE overall)."""
    global _next
    now = time.monotonic()
    if _next > now:
        time.sleep(_next - now)
    _next = max(now, _next) + _gap


def fetch_one(args, tries=4):
    crd, out_dir = args
    dest = Path(out_dir) / f"{crd}.txt.gz"
    if dest.exists():
        return "skip"
    for i in range(tries):
        _wait()
        try:
            req = urllib.request.Request(URL.format(crd), headers={"User-Agent": _ua})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return "404"
            time.sleep(5 * (i + 1))
            continue
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
            time.sleep(5 * (i + 1))
            continue
        try:
            text = marked_text(data)
        except Exception:  # noqa: BLE001 - pdfium raises its own error types on a broken PDF
            return "badpdf"
        if not text.strip():
            return "badpdf"
        tmp = dest.with_suffix(".part")
        with gzip.open(tmp, "wt") as fh:
            fh.write(text)
        tmp.rename(dest)
        return "ok"
    return "error"


def fetch(run_date=None, workers=5, limit=None, kinds=("state",)):
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    out_dir = OUT / (run_date or date.today().isoformat())
    out_dir.mkdir(parents=True, exist_ok=True)
    todo = firms(kinds)
    todo = todo[:limit] if limit else todo
    counts, t0 = {}, time.time()
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(ua, workers / RATE)) as ex:
        for i, s in enumerate(ex.map(fetch_one, [(c, str(out_dir)) for c in todo], chunksize=4), 1):
            counts[s] = counts.get(s, 0) + 1
            if i % 250 == 0:
                print(f"{i:,}/{len(todo):,} {counts} {time.time() - t0:.0f}s", flush=True)
    (out_dir / "status.json").write_text(json.dumps({"firms": len(todo), "kinds": list(kinds), "counts": counts},
                                                    indent=2))
    print(f"done {len(todo):,} {counts}")
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--date")
    f.add_argument("--workers", type=int, default=5)
    f.add_argument("--limit", type=int)
    f.add_argument("--kinds", default="state")
    i = sub.add_parser("items")
    i.add_argument("--marked", required=True)
    i.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        fetch(a.date, a.workers, a.limit, tuple(a.kinds.split(",")))
    else:
        rows = state_items(a.marked)
        with gzip.open(a.out, "wt", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=ad.ITEM_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print(f"{len(rows):,} rows -> {a.out}")


if __name__ == "__main__":
    main()
