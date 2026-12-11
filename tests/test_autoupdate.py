"""Daily check for a newer data release: a 3.5 KB manifest compare, then a detached download; never blocks a query."""
import gzip
import json
import os
import shutil
import time

import duckdb
import pytest

from riagraph import data


@pytest.fixture
def setup(tmp_path, built_db, monkeypatch):
    """An installed release (built at T1) and a server that offers one built at T2."""
    monkeypatch.delenv("RIAGRAPH_NO_AUTO_UPDATE", raising=False)
    monkeypatch.delenv("RIAGRAPH_DB", raising=False)
    for k in ("RIAGRAPH_GH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    home, srv = tmp_path / "home", tmp_path / "srv"
    home.mkdir(), srv.mkdir()
    monkeypatch.setenv("RIAGRAPH_HOME", str(home))
    shutil.copy(built_db, home / "riagraph.duckdb")
    (home / "manifest.json").write_text(json.dumps({"as_of": "2026-01-15", "built": "2026-01-16T00:00:00+00:00"}))
    (srv / "riagraph.duckdb.gz").write_bytes(gzip.compress(built_db.read_bytes()))
    (srv / "manifest.json").write_text(json.dumps({"as_of": "2026-02-15", "built": "2026-02-16T00:00:00+00:00"}))
    monkeypatch.setenv("RIAGRAPH_RELEASE_URL", srv.as_uri())
    spawned = []
    monkeypatch.setattr(data, "_spawn_update", lambda: spawned.append(1))
    return home, srv, spawned


def test_newer_release_compares_built(setup):
    home, srv, _ = setup
    assert data.newer_release()["as_of"] == "2026-02-15"
    (srv / "manifest.json").write_text((home / "manifest.json").read_text())
    assert data.newer_release() is None


def test_update_if_newer_downloads_only_when_newer(setup):
    home, srv, _ = setup
    assert data.update_if_newer()["as_of"] == "2026-02-15"
    assert json.loads((home / "manifest.json").read_text())["as_of"] == "2026-02-15"
    assert data.update_if_newer() == {"updated": False, "reason": "already the latest release"}


def test_auto_update_runs_once_a_day(setup):
    home, _, spawned = setup
    data.auto_update()
    data.auto_update()
    assert spawned == [1]
    old = time.time() - 25 * 3600
    os.utime(home / "last_check", (old, old))
    data.auto_update()
    assert spawned == [1, 1]


@pytest.mark.parametrize("env", ["RIAGRAPH_NO_AUTO_UPDATE", "RIAGRAPH_DB"])
def test_auto_update_off(setup, monkeypatch, env, built_db):
    monkeypatch.setenv(env, "1" if env == "RIAGRAPH_NO_AUTO_UPDATE" else str(built_db))
    data.auto_update()
    assert setup[2] == []


def test_auto_update_skips_when_not_installed(setup):
    home, _, spawned = setup
    (home / "riagraph.duckdb").unlink()
    data.auto_update()  # the first download is the server's / `data update`'s job, in the foreground
    assert spawned == []


def test_one_download_at_a_time(setup):
    home, _, _ = setup
    (home / "update.lock").write_text("123")
    with pytest.raises(data.UpdateBusy):
        data.update()
    old = time.time() - 3 * 3600  # a stale lock from a killed download is ignored
    os.utime(home / "update.lock", (old, old))
    assert data.update()["as_of"] == "2026-02-15"
    assert not (home / "update.lock").exists()


def test_status_reports_download_in_progress(setup):
    home, _, _ = setup
    assert data.status()["updating"] is False
    (home / "update.lock").write_text("123")
    assert data.status()["updating"] is True


def test_server_reopens_after_the_file_is_replaced(tmp_path, built_db, monkeypatch):
    from riagraph import server
    db_file = tmp_path / "live.duckdb"
    shutil.copy(built_db, db_file)
    monkeypatch.setenv("RIAGRAPH_DB", str(db_file))
    db = server._DB()
    assert db.get().execute("select value from _meta where key='as_of'").fetchone()[0] == "2026-01-15"
    new = tmp_path / "new.duckdb"
    shutil.copy(built_db, new)
    con = duckdb.connect(str(new))
    con.execute("update _meta set value='2026-02-15' where key='as_of'")
    con.close()
    os.replace(new, db_file)
    assert db.get().execute("select value from _meta where key='as_of'").fetchone()[0] == "2026-02-15"


def test_private_release_uses_github_token(monkeypatch):
    """A private repo's assets need the API and a token; the token must not follow the redirect to storage."""
    monkeypatch.delenv("RIAGRAPH_RELEASE_URL", raising=False)
    monkeypatch.setenv("RIAGRAPH_GH_TOKEN", "tok")
    seen = []

    class Resp:
        def __init__(self, body):
            self.body = body

        def read(self, *a):
            b, self.body = self.body, b""
            return b

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=None):
        seen.append(req)
        if req.full_url.endswith("/releases/latest"):
            return Resp(json.dumps({"assets": [{"name": "manifest.json", "url": "https://api.github.com/a/1"}]}).encode())
        return Resp(b'{"built": "x"}')

    monkeypatch.setattr(data.urllib.request, "urlopen", fake)
    assert data._fetch(f"{data.RELEASE_URL}/manifest.json") == b'{"built": "x"}'
    api, asset = seen
    assert api.get_header("Authorization") == "Bearer tok"
    assert asset.full_url == "https://api.github.com/a/1"
    assert asset.get_header("Accept") == "application/octet-stream"
    assert asset.unredirected_hdrs.get("Authorization") == "Bearer tok" and "Authorization" not in asset.headers
