"""Where the release database lives, how it is downloaded, and how it is opened.

RIAGRAPH_DB    use this database file (e.g. one you built with `riagraph release build`)
RIAGRAPH_HOME  download folder (default ~/.riagraph)
RIAGRAPH_RELEASE_URL  where releases are served (default: this repo's latest GitHub release)
"""

import gzip
import json
import os
import shutil
import urllib.request
from pathlib import Path

import duckdb

RELEASE_URL = "https://github.com/RIAGraph/ria-graph/releases/latest/download"


def home():
    return Path(os.environ.get("RIAGRAPH_HOME") or Path.home() / ".riagraph")


def db_path():
    return Path(os.environ["RIAGRAPH_DB"]) if os.environ.get("RIAGRAPH_DB") else home() / "riagraph.duckdb"


def _get(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "riagraph"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as fh:
        shutil.copyfileobj(r, fh, 1 << 20)


def update(base_url=None):
    """Download the latest release into RIAGRAPH_HOME (atomic: a failed download leaves the old copy in place)."""
    base = (base_url or os.environ.get("RIAGRAPH_RELEASE_URL") or RELEASE_URL).rstrip("/")
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    tmp_gz, tmp_db = h / "download.duckdb.gz.part", h / "download.duckdb.part"
    try:
        _get(f"{base}/manifest.json", h / "manifest.json.part")
        _get(f"{base}/riagraph.duckdb.gz", tmp_gz)
        with gzip.open(tmp_gz, "rb") as src, open(tmp_db, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp_db, h / "riagraph.duckdb")
        os.replace(h / "manifest.json.part", h / "manifest.json")
    finally:
        for p in (tmp_gz, tmp_db, h / "manifest.json.part"):
            p.unlink(missing_ok=True)
    return json.loads((h / "manifest.json").read_text())


def connect(path=None):
    """Read-only, with no file or network access from SQL, locked so a query can't turn either back on."""
    return duckdb.connect(str(path or db_path()), read_only=True,
                          config={"enable_external_access": False, "lock_configuration": True})


def status():
    p = db_path()
    if not p.exists():
        return {"path": str(p), "installed": False,
                "hint": "run the update_data tool (or `riagraph data update`) to download the dataset"}
    con = connect(p)
    try:
        meta = dict(con.execute("select key, value from _meta").fetchall())
        tables = con.execute("select count(*) from _tables").fetchone()[0]
    finally:
        con.close()
    return {"path": str(p), "installed": True, "as_of": meta.get("as_of"), "built": meta.get("built"),
            "tables": tables, "size_mb": round(p.stat().st_size / 1e6, 1),
            "freshness": "Free release: rebuilt monthly. Daily data is on the hosted tier."}
