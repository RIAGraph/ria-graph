"""Where the release database lives, how it is downloaded, and how it is opened.

RIAGRAPH_DB    use this database file (e.g. one you built with `riagraph release build`)
RIAGRAPH_HOME  download folder (default ~/.riagraph)
RIAGRAPH_RELEASE_URL  where releases are served (default: this repo's latest GitHub release)
RIAGRAPH_NO_AUTO_UPDATE  set to turn off the daily check for a newer release
RIAGRAPH_THREADS / RIAGRAPH_MEMORY_LIMIT / RIAGRAPH_TEMP_DIR  DuckDB limits (the hosted server caps all three)
RIAGRAPH_GH_TOKEN / GH_TOKEN / GITHUB_TOKEN  used for the default GitHub release while the repo is private

Once a day the CLI and the MCP server compare the release's manifest.json (a few KB) with the installed one; when a
newer release is out, a detached `riagraph data update --if-newer` downloads it. Queries keep using the old file
until the new one is swapped in whole.
"""

import gzip
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import duckdb

RELEASE_URL = "https://github.com/RIAGraph/ria-graph/releases/latest/download"


def home():
    return Path(os.environ.get("RIAGRAPH_HOME") or Path.home() / ".riagraph")


def db_path():
    return Path(os.environ["RIAGRAPH_DB"]) if os.environ.get("RIAGRAPH_DB") else home() / "riagraph.duckdb"


API_LATEST = "https://api.github.com/repos/RIAGraph/ria-graph/releases/latest"
CHECK_EVERY = 24 * 3600
STALE_LOCK = 2 * 3600  # a download killed half way leaves its lock; ignore it after this long
UA = {"User-Agent": "riagraph"}


class UpdateBusy(RuntimeError):
    pass


def _token():
    return next((os.environ[k] for k in ("RIAGRAPH_GH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(k)), None)


def _open(url, timeout=60, headers=None):
    """Open a release file. With a GitHub token and the default release, go through the API so a private repo works;
    the token is sent to api.github.com only, never along the redirect to file storage."""
    tok = _token()
    if tok and url.startswith(RELEASE_URL + "/"):
        name = url.rsplit("/", 1)[1]
        req = urllib.request.Request(API_LATEST, headers={**UA, "Accept": "application/vnd.github+json",
                                                          "Authorization": f"Bearer {tok}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            assets = json.loads(r.read())["assets"]
        asset = next((a for a in assets if a["name"] == name), None)
        if asset is None:
            raise FileNotFoundError(f"{name} is not in the latest release")
        req = urllib.request.Request(asset["url"], headers={**UA, "Accept": "application/octet-stream", **(headers or {})})
        req.add_unredirected_header("Authorization", f"Bearer {tok}")
        return urllib.request.urlopen(req, timeout=timeout)
    return urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **(headers or {})}), timeout=timeout)


def _fetch(url, timeout=30):
    with _open(url, timeout) as r:
        return r.read()


def _get(url, dest, tries=6):
    """Download url to dest. A dropped connection (common on a ~850 MB file) resumes from where it stopped with an
    HTTP Range request, or starts over if the server ignores Range; gives up after `tries` attempts."""
    dest = Path(dest)
    dest.unlink(missing_ok=True)
    for attempt in range(1, tries + 1):
        have = dest.stat().st_size if dest.exists() else 0
        try:
            with _open(url, headers={"Range": f"bytes={have}-"} if have else None) as r:
                resumed = have and getattr(r, "status", None) == 206
                want = r.headers.get("Content-Length")
                with open(dest, "ab" if resumed else "wb") as fh:
                    start = fh.tell()
                    shutil.copyfileobj(r, fh, 1 << 20)
                    got = fh.tell() - start
            if want is not None and got < int(want):  # urllib returns a short body without raising
                raise http.client.IncompleteRead(b"", int(want) - got)
            return
        except (OSError, http.client.HTTPException) as e:
            if attempt == tries:
                raise OSError(f"download of {url} failed after {tries} tries: {e}") from e
            print(f"download interrupted ({type(e).__name__}); retrying ({attempt}/{tries - 1})...",
                  file=sys.stderr, flush=True)
            time.sleep(min(2 ** attempt, 30))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def _base(base_url=None):
    return (base_url or os.environ.get("RIAGRAPH_RELEASE_URL") or RELEASE_URL).rstrip("/")


def _lock():
    p = home() / "update.lock"
    if p.exists() and time.time() - p.stat().st_mtime > STALE_LOCK:
        p.unlink(missing_ok=True)
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise UpdateBusy("another download is already running") from None
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return p


def update(base_url=None):
    """Download the latest release into RIAGRAPH_HOME (atomic: a failed download leaves the old copy in place)."""
    base = _base(base_url)
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    lock = _lock()
    tmp_gz, tmp_db = h / "download.duckdb.gz.part", h / "download.duckdb.part"
    try:
        _get(f"{base}/manifest.json", h / "manifest.json.part")
        _get(f"{base}/riagraph.duckdb.gz", tmp_gz)
        want = json.loads((h / "manifest.json.part").read_text()).get("sha256_gz")
        if want and sha256_file(tmp_gz) != want:  # releases before 2027-01 have no checksum
            raise OSError("download failed its checksum check (corrupt or altered file); the old copy is unchanged")
        with gzip.open(tmp_gz, "rb") as src, open(tmp_db, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp_db, h / "riagraph.duckdb")
        os.replace(h / "manifest.json.part", h / "manifest.json")
    finally:
        for p in (tmp_gz, tmp_db, h / "manifest.json.part", lock):
            p.unlink(missing_ok=True)
    return json.loads((h / "manifest.json").read_text())


def newer_release(base_url=None):
    """The release's manifest if it was built after the installed one, else None."""
    local = home() / "manifest.json"
    mine = json.loads(local.read_text()) if local.exists() else {}
    remote = json.loads(_fetch(f"{_base(base_url)}/manifest.json"))
    return remote if (remote.get("built") or "") > (mine.get("built") or "") else None


def update_if_newer(base_url=None):
    if newer_release(base_url) is None:
        return {"updated": False, "reason": "already the latest release"}
    return update(base_url)


def _spawn_update():
    subprocess.Popen([sys.executable, "-m", "riagraph.cli", "data", "update", "--if-newer"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def auto_update():
    """At most once a day, start a detached check-and-download. Never blocks and never raises: a query must not
    wait on, or fail because of, the network. Off for RIAGRAPH_DB files and before the first install."""
    try:
        if os.environ.get("RIAGRAPH_NO_AUTO_UPDATE") or os.environ.get("RIAGRAPH_DB"):
            return
        h = home()
        stamp = h / "last_check"
        if not (h / "riagraph.duckdb").exists():
            return
        if stamp.exists() and time.time() - stamp.stat().st_mtime < CHECK_EVERY:
            return
        stamp.touch()
        os.utime(stamp)
        _spawn_update()
    except Exception:  # noqa: BLE001
        pass


def ensure_installed():
    """First run: download the release in the foreground (the shell has nothing to answer from until it is in)."""
    if os.environ.get("RIAGRAPH_DB") or db_path().exists():
        return
    print(f"Downloading the RIAGraph data release to {home()} (first run only, about 900 MB)...",
          file=sys.stderr, flush=True)
    update()


def connect(path=None):
    """Read-only, with no file or network access from SQL, locked so a query can't turn either back on."""
    config = {"enable_external_access": False}
    for env, key in (("RIAGRAPH_THREADS", "threads"), ("RIAGRAPH_MEMORY_LIMIT", "memory_limit"),
                     ("RIAGRAPH_TEMP_DIR", "temp_directory")):
        if os.environ.get(env):
            config[key] = int(os.environ[env]) if key == "threads" else os.environ[env]
    return duckdb.connect(str(path or db_path()), read_only=True, config={**config, "lock_configuration": True})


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
            "updating": (home() / "update.lock").exists(),
            "freshness": ("Free release: rebuilt monthly. A paid hosted version (daily feed, verified emails, API) may "
                          "come; join the waitlist at https://tally.so/r/PRAZyQ")}
