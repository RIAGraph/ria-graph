import json
import logging

import pytest
from starlette.testclient import TestClient

from riagraph import data, hosted

H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


@pytest.fixture
def db_env(built_db, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_DB", str(built_db))
    return built_db


def _app(**limits):
    return hosted.create_app(hosted.Limits(**limits), allowed_hosts=["testserver"])


def _session(c, headers=None):
    r = c.post("/mcp", headers={**H, **(headers or {})}, json=INIT)
    assert r.status_code == 200, r.text
    h = {**H, **(headers or {}), "mcp-session-id": r.headers["mcp-session-id"], "mcp-protocol-version": "2025-06-18"}
    assert c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    return h


def _call(c, h, name, args=None, id_=2):
    r = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": id_, "method": "tools/call",
                                        "params": {"name": name, "arguments": args or {}}})
    return r


def _result(r):
    res = r.json()["result"]
    return res.get("structuredContent") or json.loads(res["content"][0]["text"])


def test_health(db_env):
    with TestClient(_app()) as c:
        r = c.get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["as_of"] == "2026-01-15"


def test_health_fails_without_data(tmp_path, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_DB", str(tmp_path / "missing.duckdb"))
    with TestClient(_app()) as c:
        r = c.get("/health")
    assert r.status_code == 503 and r.json()["ok"] is False


def test_tools_over_http(db_env):
    with TestClient(_app()) as c:
        init = c.post("/mcp", headers=H, json=INIT).json()["result"]
        assert "export_csv" not in init["instructions"] and "text_chart" in init["instructions"]
        h = _session(c)
        tools = {t["name"] for t in c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": 9,
                                                                     "method": "tools/list"}).json()["result"]["tools"]}
        assert {"search_firms", "firm_profile", "sql", "chart", "data_status"} <= tools
        assert not {"update_data", "export_csv"} & tools  # local-only tools
        assert _result(_call(c, h, "search_firms", {"name": "beta"}))["firms"][0]["crd"] == "200"
        chart = _result(_call(c, h, "chart", {"query": "select name, aum_m from firms order by 2 desc"}))
        assert "ACME WEALTH" in chart["text_chart"] and chart.get("path") is None
        st = _result(_call(c, h, "data_status"))
        assert "path" not in st  # no server paths
        assert "tally.so/r/PRAZyQ" in st["freshness"]  # waitlist link reaches claude.ai users


def test_unknown_paths_404(db_env):
    with TestClient(_app()) as c:
        assert c.get("/").status_code == 404
        assert c.get("/stats").status_code == 404  # not from loopback


def test_stats_loopback_only(db_env):
    with TestClient(_app(), client=("127.0.0.1", 5000)) as c:
        h = _session(c)
        _call(c, h, "search_firms", {"name": "acme"})
        s = c.get("/stats").json()
        assert s["requests"] >= 3 and s["tools"]["search_firms"]["calls"] == 1 and "p95_ms" in s["tools"]["search_firms"]
        assert s["as_of"] == "2026-01-15"
        assert c.get("/stats", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 404  # proxied = public


def test_rate_limit_per_session(db_env):
    with TestClient(_app(session_per_min=60, session_burst=3, ip_per_min=6000, ip_burst=100)) as c:
        h = _session(c)  # requests before a session exists count against the IP only
        codes = [_call(c, h, "search_firms", {"name": "acme"}, id_=i).status_code for i in range(5)]
        assert codes[:3] == [200, 200, 200] and codes[-1] == 429
        r = _call(c, h, "search_firms", {"name": "acme"})
        assert r.headers["retry-after"] and "rate" in r.json()["error"]["message"].lower()
        h2 = _session(c)  # another conversation is not affected
        assert _call(c, h2, "search_firms", {"name": "acme"}).status_code == 200


def test_rate_limit_per_ip_uses_forwarded_for_only_from_proxy(db_env):
    with TestClient(_app(ip_per_min=60, ip_burst=2), client=("127.0.0.1", 5000)) as c:
        a = {"X-Forwarded-For": "1.1.1.1"}
        assert [c.post("/mcp", headers={**H, **a}, json=INIT).status_code for _ in range(3)] == [200, 200, 429]
        assert c.post("/mcp", headers={**H, "X-Forwarded-For": "2.2.2.2"}, json=INIT).status_code == 200


def test_query_timeout(db_env):
    with TestClient(_app(query_timeout=0.3)) as c:
        h = _session(c)
        out = _result(_call(c, h, "sql", {"query": "select sum(a.range * b.range) from range(200000) a, "
                                                   "range(200000) b"}))
    assert "time limit" in out["error"]


def test_body_too_large(db_env):
    with TestClient(_app(max_body=1000)) as c:
        h = _session(c)
        assert _call(c, h, "sql", {"query": "select 1 -- " + "x" * 5000}).status_code == 413


def test_access_log_has_no_raw_ip(db_env, caplog):
    caplog.set_level(logging.INFO, logger="riagraph.access")
    with TestClient(_app(), client=("127.0.0.1", 5000)) as c:
        h = _session(c, {"X-Forwarded-For": "9.8.7.6"})
        _call(c, h, "firm_profile", {"crd": "100"})
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name == "riagraph.access"]
    call = next(x for x in lines if x.get("tool") == "firm_profile")
    assert call["status"] == 200 and call["ms"] >= 0 and call["client"] and call["session"]
    assert "9.8.7.6" not in caplog.text


def test_token_bucket():
    t = [0.0]
    b = hosted.Buckets(per_min=60, burst=2, clock=lambda: t[0])
    assert [b.take("k") for _ in range(3)] == [0, 0, pytest.approx(1.0)]
    t[0] = 1.0
    assert b.take("k") == 0


def test_connect_limits_from_env(built_db, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_THREADS", "2")
    monkeypatch.setenv("RIAGRAPH_MEMORY_LIMIT", "256MB")
    con = data.connect(built_db)
    try:
        assert con.execute("select current_setting('threads')").fetchone()[0] == 2
        assert "256" in con.execute("select current_setting('memory_limit')").fetchone()[0] or \
            "244" in con.execute("select current_setting('memory_limit')").fetchone()[0]
    finally:
        con.close()


def test_heavy_sql_cannot_take_every_slot(db_env):
    """Free-form SQL/chart get at most half the slots, so the purpose-built tools always have room."""
    import asyncio

    from mcp import Client

    from riagraph import server
    srv = server.build_server(hosted=hosted.Limits(max_inflight=2, queue_wait=0.2, query_timeout=1.5))
    slow = "select sum(a.range * b.range) from range(200000) a, range(200000) b"

    async def go():
        async with Client(srv) as c:
            return await asyncio.gather(c.call_tool("sql", {"query": slow}), c.call_tool("sql", {"query": slow}),
                                        c.call_tool("search_firms", {"name": "acme"}))

    a, b, firms = asyncio.run(go())
    errs = sorted(r.structured_content["error"][:20] for r in (a, b))
    assert any("busy" in e for e in errs) and any("query stopped" in e for e in errs)
    assert firms.structured_content["firms"][0]["crd"] == "100"


def test_trusted_proxy_from_env(db_env, monkeypatch):
    monkeypatch.setenv("RIAGRAPH_TRUSTED_PROXIES", "172.31.95.1")
    with TestClient(_app(), client=("172.31.95.1", 5000)) as c:
        assert c.get("/stats").status_code == 200
    with TestClient(_app(), client=("172.31.95.7", 5000)) as c:
        assert c.get("/stats").status_code == 404
