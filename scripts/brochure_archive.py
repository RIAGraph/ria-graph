"""SEC Form ADV Part 2 brochures (2007-2024) -> one text JSONL per zip.

Streams the 82 archive zips (2007-2019) and 90 monthly zips (2020-2024) listed in config/sec_brochure_*.txt: download one zip, pull the text of
every PDF with pdftotext, write data/raw/sec_brochures_archive/<zip>.jsonl.gz, then delete the zip. A <zip>.done.json
marker makes reruns skip finished zips, so it can be stopped and restarted.

Each row: crd, brochure_id, version, date (filed), file, firm_name, sec_number, brochure_name, filing_id, text.

  .venv/bin/python scripts/brochure_archive.py [--only 2007] [--workers 8] [--keep-zips]

The SEC needs a declared User-Agent: set SEC_UA in the environment (never hardcode a contact address here).
"""
import argparse
import csv
import gzip
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = {"2007-2019": ROOT / "config" / "sec_brochure_archive_2007_2019.txt",
             "2020-2024": ROOT / "config" / "sec_brochure_monthly_2020_2024.txt"}
DOWNLOAD_TRIES = 4
OUT_DIR = ROOT / "data" / "raw" / "sec_brochures_archive"
PDF_NAME = re.compile(r"(\d+)_(\d+)_(\d+)_(\d{4})(\d{2})(\d{2})\.pdf$", re.I)


def parse_pdf_name(name):
    m = PDF_NAME.search(name.rsplit("/", 1)[-1])
    if not m:
        return None
    crd, bid, ver, y, mo, d = m.groups()
    return {"crd": crd, "brochure_id": bid, "version": ver, "date": f"{y}-{mo}-{d}"}


def read_mapping(data):
    """ADV_Brochure_Mapping_*.csv bytes -> {pdf file name: firm/brochure fields}."""
    text = data.decode("utf-8-sig") if data.startswith(b"\xef\xbb\xbf") else data.decode("latin-1")
    out = {}
    for r in csv.DictReader(io.StringIO(text, newline="")):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        if r.get("PDFFileName"):
            out[r["PDFFileName"]] = {"firm_name": r.get("FirmName", ""), "sec_number": r.get("SECNumber", ""),
                                     "brochure_name": r.get("BrochureName", ""), "filing_id": r.get("FilingID", "")}
    return out


def load_manifest(path):
    lines = [s.strip() for s in Path(path).read_text().splitlines()]
    return ["https://www.sec.gov" + s for s in lines if s and not s.startswith("#")]


def pdftotext(data):
    p = subprocess.run(["pdftotext", "-q", "-", "-"], input=data, capture_output=True, timeout=120)
    if p.returncode != 0 and not p.stdout:
        raise ValueError(f"pdftotext exit {p.returncode}")
    return p.stdout.decode("utf-8", "replace")


def _job(args):
    extract, name, data = args
    if data is None:
        return name, None, "unreadable zip member"
    try:
        return name, extract(data), None
    except Exception as e:  # one corrupt PDF must not stop the zip
        return name, None, repr(e)


def process_zip(zip_path, out_path, extract=pdftotext, workers=8):
    """Some monthly zips (2021-2023) hold the PDFs inside a second zip; those are unpacked to a temp folder."""
    with zipfile.ZipFile(zip_path) as zf, tempfile.TemporaryDirectory(dir=Path(out_path).parent) as td:
        archives = [zf]
        for n in zf.namelist():
            if n.lower().endswith(".zip"):
                archives.append(zipfile.ZipFile(zf.extract(n, td)))
        mapping, pdfs = {}, []
        for z in archives:
            for n in z.namelist():
                if n.lower().endswith(".csv") and "mapping" in n.lower():
                    mapping.update(read_mapping(z.read(n)))
            pdfs += [(z, n) for n in sorted(z.namelist()) if parse_pdf_name(n)]
        stats = {"pdfs": len(pdfs), "ok": 0, "failed": 0}
        tmp = Path(str(out_path) + ".part")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            def jobs():
                for z, n in pdfs:
                    try:
                        yield extract, n, z.read(n)
                    except Exception:  # corrupt zip member
                        yield extract, n, None
            if workers > 1:
                pool = ProcessPoolExecutor(workers)
                results = pool.map(_job, jobs(), chunksize=8)
            else:
                pool, results = None, map(_job, jobs())
            for name, text, err in results:
                if err is not None:
                    stats["failed"] += 1
                    continue
                base = name.rsplit("/", 1)[-1]
                row = {**parse_pdf_name(name), "file": base,
                       **mapping.get(base, {"firm_name": "", "sec_number": "", "brochure_name": "", "filing_id": ""}),
                       "text": text}
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                stats["ok"] += 1
            if pool:
                pool.shutdown()
        for z in archives[1:]:
            z.close()
        tmp.replace(out_path)
    return stats


def download(url, dest):
    ua = os.environ.get("SEC_UA")
    if not ua:
        sys.exit("Set SEC_UA (the SEC requires a declared User-Agent).")
    tmp = Path(str(dest) + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=600) as r, open(tmp, "wb") as fh:
        while chunk := r.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)


def run(urls, out_dir=OUT_DIR, extract=pdftotext, workers=8, keep_zips=False):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for url in urls:
        stem = url.rsplit("/", 1)[-1].removesuffix(".zip")
        done = out_dir / f"{stem}.done.json"
        if done.exists():
            continue
        zpath = out_dir / f"{stem}.zip"
        t0 = time.time()
        try:
            for attempt in range(DOWNLOAD_TRIES):
                if zpath.exists():
                    break
                try:
                    download(url, zpath)
                except (OSError, ConnectionError) as e:  # the SEC drops long downloads now and then
                    if attempt == DOWNLOAD_TRIES - 1:
                        raise
                    print(f"{stem}: retry {attempt + 1} after {e!r}", flush=True)
                    time.sleep(30 * (attempt + 1))
            stats = process_zip(zpath, out_dir / f"{stem}.jsonl.gz", extract=extract, workers=workers)
        except Exception as e:
            print(f"{stem}: FAILED {e!r}", flush=True)
            continue
        stats.update(url=url, seconds=round(time.time() - t0))
        done.write_text(json.dumps(stats))
        if not keep_zips:
            zpath.unlink(missing_ok=True)
        print(f"{stem}: {stats['ok']:,} ok, {stats['failed']} failed, {stats['seconds']}s", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", choices=sorted(MANIFESTS), action="append",
                    help="which zip list(s) to pull (default: all)")
    ap.add_argument("--only", help="only zips whose name contains this (e.g. 2007)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--keep-zips", action="store_true")
    a = ap.parse_args(argv)
    urls = [u for k in (a.manifest or sorted(MANIFESTS)) for u in load_manifest(MANIFESTS[k]) if not a.only or a.only in u.rsplit("/", 1)[-1]]
    run(urls, workers=a.workers, keep_zips=a.keep_zips)


if __name__ == "__main__":
    main()
