"""Fetch each registered firm's current Form ADV (Part 1 + schedules) from IAPD as text.

The SEC's bulk Form ADV data stops at 2024-12-31; IAPD serves the current filing per firm as a PDF at
reports.adviserinfo.sec.gov/reports/ADV/<crd>/PDF/<crd>.pdf. Each PDF goes through `pdftotext -layout` and only the
text is kept: data/raw/adv_current/<date>/<crd>.txt.gz. Resumable: firms already saved are skipped.
Firms: SEC and state registered (not ERAs) from the events snapshot (data/events/snapshot/firms.json.gz).

  run [--date D] [--workers 3] [--limit N] [--kinds sec,state]
Needs SEC_UA (declared User-Agent). Rate is capped at RATE requests/second overall.
"""
import argparse
import gzip
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "raw" / "adv_current"
SNAP = ROOT / "data" / "events" / "snapshot" / "firms.json.gz"
URL = "https://reports.adviserinfo.sec.gov/reports/ADV/{0}/PDF/{0}.pdf"
RATE = 4.0


class Throttle:
    def __init__(self, rate):
        self.gap, self.lock, self.next = 1.0 / rate, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.gap
        time.sleep(max(0.0, t - now))


def firms(kinds):
    with gzip.open(SNAP, "rt") as fh:
        f = json.load(fh)
    return sorted((c for c, v in f.items() if v["kind"] in kinds), key=int)


def fetch_one(crd, out_dir, ua, throttle, tries=4):
    dest = out_dir / f"{crd}.txt.gz"
    if dest.exists():
        return "skip"
    for i in range(tries):
        throttle.wait()
        try:
            req = urllib.request.Request(URL.format(crd), headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
            p = subprocess.run(["pdftotext", "-q", "-layout", "-", "-"], input=data, capture_output=True, timeout=180)
            if p.returncode != 0 or not p.stdout.strip():
                return "badpdf"
            tmp = dest.with_suffix(".part")
            with gzip.open(tmp, "wb") as fh:
                fh.write(p.stdout)
            tmp.rename(dest)
            return "ok"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return "404"
            time.sleep(5 * (i + 1))
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, subprocess.TimeoutExpired):
            time.sleep(5 * (i + 1))
    return "error"


def run(run_date=None, workers=3, limit=None, kinds=("sec", "state")):
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    out_dir = OUT / (run_date or date.today().isoformat())
    out_dir.mkdir(parents=True, exist_ok=True)
    todo = firms(kinds)[:limit] if limit else firms(kinds)
    throttle, counts, t0 = Throttle(RATE), {}, time.time()
    with ThreadPoolExecutor(workers) as ex:
        for i, st in enumerate(ex.map(lambda c: fetch_one(c, out_dir, ua, throttle), todo), 1):
            counts[st] = counts.get(st, 0) + 1
            if i % 500 == 0:
                print(f"{i:,}/{len(todo):,} {counts} {time.time() - t0:.0f}s", flush=True)
    (out_dir / "status.json").write_text(json.dumps({"firms": len(todo), "counts": counts}, indent=2))
    print(f"done {len(todo):,} {counts}")
    return counts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--date")
    r.add_argument("--workers", type=int, default=3)
    r.add_argument("--limit", type=int)
    r.add_argument("--kinds", default="sec,state")
    a = ap.parse_args(argv)
    run(a.date, a.workers, a.limit, tuple(a.kinds.split(",")))


if __name__ == "__main__":
    main()
