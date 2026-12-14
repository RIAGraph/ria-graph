"""Hosted export_csv: the CSV is written on the server and handed back as a download link (no keys, no install)."""
import csv
import io
import os
import re
import time

import pytest
from starlette.testclient import TestClient

from riagraph import hosted
from tests.test_hosted import _call, _result, _session


@pytest.fixture
def env(built_db, tmp_path, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    return tmp_path / "exports"


def _app(export_dir, **kw):
    limits = hosted.Limits(export_dir=str(export_dir), public_url="https://mcp.example.com", **kw)
    return hosted.create_app(limits, allowed_hosts=["testserver"])


def _path(url):
    assert url.startswith("https://mcp.example.com/exports/")
    return url.removeprefix("https://mcp.example.com")


def test_export_returns_a_link_that_downloads_the_csv(env):
    with TestClient(_app(env)) as c:
        h = _session(c)
        out = _result(_call(c, h, "export_csv", {"query": "select crd, name from firms order by crd",
                                                 "name": "All firms!"}))
        assert out["rows"] >= 2 and out["truncated"] is False and out["columns"] == ["crd", "name"]
        assert "expires" in out and out["as_of"] == "2026-01-15"
        assert re.fullmatch(r"https://mcp\.example\.com/exports/[0-9a-f]{32}-all-firms\.csv", out["url"])
        r = c.get(_path(out["url"]))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="all-firms.csv"' in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == ["crd", "name"] and len(rows) == out["rows"] + 1


def test_export_caps_rows(env):
    with TestClient(_app(env, export_max_rows=1)) as c:
        h = _session(c)
        out = _result(_call(c, h, "export_csv", {"query": "select crd from firms"}))
        assert out["rows"] == 1 and out["truncated"] is True
        assert len(c.get(_path(out["url"])).text.strip().splitlines()) == 2


def test_export_rate_limited_per_session(env):
    with TestClient(_app(env, export_per_hour=2)) as c:
        h = _session(c)
        for i in range(2):
            assert "url" in _result(_call(c, h, "export_csv", {"query": "select 1 as x"}, id_=10 + i))
        r = _call(c, h, "export_csv", {"query": "select 1 as x"}, id_=20)
        assert r.status_code == 429
        assert "url" not in r.text
        # other tools are not affected by the export limit
        assert _result(_call(c, h, "data_status", id_=21))["installed"] is True


def test_expired_and_unknown_links_404(env):
    with TestClient(_app(env, export_ttl=60)) as c:
        h = _session(c)
        url = _result(_call(c, h, "export_csv", {"query": "select 1 as x"}))["url"]
        f = next(env.iterdir())
        old = time.time() - 120
        os.utime(f, (old, old))
        assert c.get(_path(url)).status_code == 404
        assert c.get("/exports/" + "0" * 32 + "-x.csv").status_code == 404
        assert c.get("/exports/../riagraph.duckdb").status_code == 404
        assert c.get("/exports/%2e%2e%2fetc%2fpasswd").status_code == 404
        # the next export sweeps the expired file
        _call(c, h, "export_csv", {"query": "select 1 as x"}, id_=3)
        assert not f.exists()


def test_export_refused_when_storage_full(env):
    with TestClient(_app(env, export_max_bytes=10)) as c:
        h = _session(c)
        env.mkdir(parents=True, exist_ok=True)
        (env / ("a" * 32 + "-big.csv")).write_text("x" * 100)
        out = _result(_call(c, h, "export_csv", {"query": "select 1 as x"}))
        assert "url" not in out and "storage" in out["error"]


def test_export_rejects_non_select(env):
    with TestClient(_app(env)) as c:
        h = _session(c)
        out = _result(_call(c, h, "export_csv", {"query": "create table t as select 1"}))
        assert "error" in out and not any(env.glob("*.csv"))


def test_no_export_tool_without_export_dir(built_db, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    app = hosted.create_app(hosted.Limits(), allowed_hosts=["testserver"])
    with TestClient(app) as c:
        h = _session(c)
        tools = {t["name"] for t in c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 9,
                                                                     "method": "tools/list"}).json()["result"]["tools"]}
        assert "export_csv" not in tools
        assert c.get("/exports/" + "0" * 32 + "-x.csv").status_code == 404


def test_instructions_mention_the_link_only_when_exports_are_on(env, built_db):
    on = _app(env).srv.instructions
    off = hosted.create_app(hosted.Limits(), allowed_hosts=["testserver"]).srv.instructions
    assert "export_csv" in on and "download link" in on
    assert "export_csv" not in off
