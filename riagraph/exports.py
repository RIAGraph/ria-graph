"""Download links for the hosted export_csv tool.

Files are written to one folder as <32 hex>-<slug>.csv; the random part makes the link unguessable, so it needs no
login (the data is public anyway). A file is served for `ttl` seconds after it is written, then swept on the next
export. Total size is capped so a burst of exports can't fill the disk."""

import re
import secrets
import time
from pathlib import Path

NAME = re.compile(r"[0-9a-f]{32}-[a-z0-9-]{1,60}\.csv")


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", (name or "export").lower()).strip("-")[:60] or "export"


def new_path(folder, name=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{secrets.token_hex(16)}-{slug(name)}.csv"


def sweep(folder, ttl, now=None):
    """Delete expired exports (and stray partial files); return the bytes still in use."""
    now = time.time() if now is None else now
    used = 0
    for p in Path(folder).glob("*"):
        try:
            st = p.stat()
            if now - st.st_mtime > ttl or not NAME.fullmatch(p.name):
                p.unlink(missing_ok=True)
            else:
                used += st.st_size
        except OSError:
            pass
    return used


def find(folder, name, ttl, now=None):
    """The file for a download link, or None if the name is malformed, unknown or expired."""
    if not folder or not NAME.fullmatch(name):
        return None
    p = Path(folder) / name
    try:
        if (time.time() if now is None else now) - p.stat().st_mtime > ttl:
            return None
    except OSError:
        return None
    return p


def download_name(name):
    return name.split("-", 1)[1]
