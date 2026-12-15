"""Hosted MCP server over HTTP: `riagraph serve`. What claude.ai's "Add custom connector" points at.

  /mcp     the MCP endpoint (streamable HTTP)
  /exports/<id>-<name>.csv   a CSV made by export_csv (unguessable link, lasts 24 h); only with RIAGRAPH_EXPORT_DIR
  /optout  POST {"email", "needs_human"} from the optout@riagraph.com email Worker, with Authorization: Bearer
           $RIAGRAPH_OPTOUT_SECRET; appends the address's sha256 to RIAGRAPH_OPTOUT_DIR/requests.txt (deploy/optout.sh
           scrubs the live data from it) and a masked line to log.txt. Off unless both are set. No address is stored.
  /health  200 when a real query against the data works, else 503 (for the watchdog and uptime checks)
  /stats   counts, errors, 429s, p50/p95 per tool, data date. Loopback only, never through the proxy.

Fail-safes, so an open server can't hurt the box it shares:
- rate limits per MCP session (claude.ai traffic all comes from Anthropic's IPs, so per-IP alone would throttle
  every claude.ai user together) and, looser, per client IP;
- a cap on queries running at once and a time limit on each (server.build_server(hosted=...));
- request body cap; DuckDB threads/memory capped via RIAGRAPH_THREADS / RIAGRAPH_MEMORY_LIMIT (data.connect).
X-Forwarded-For is trusted only from a trusted peer: loopback, plus RIAGRAPH_TRUSTED_PROXIES (comma-separated; in
Docker, the bridge gateway Caddy's connections arrive from). /stats answers only a trusted peer with no
X-Forwarded-For, i.e. someone on the box, never a request that came through Caddy.

One JSON line per request on the "riagraph.access" logger: time, path, tool, status, ms, and the client and session
as salted hashes (the salt changes daily and lives only in memory), so no raw IPs are stored.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timezone

from riagraph import data

log = logging.getLogger("riagraph.access")
LOOPBACK = {"127.0.0.1", "::1"}


def trusted_peers():
    return LOOPBACK | {p.strip() for p in os.environ.get("RIAGRAPH_TRUSTED_PROXIES", "").split(",") if p.strip()}


def _env(name, default, cast=float):
    v = os.environ.get(name)
    return cast(v) if v else default


@dataclass
class Limits:
    session_per_min: float = 60
    session_burst: float = 20
    ip_per_min: float = 600
    ip_burst: float = 120
    max_inflight: int = 4
    queue_wait: float = 10.0
    query_timeout: float = 20.0
    max_body: int = 256 * 1024
    # export_csv download links; off unless export_dir is set
    export_dir: str | None = None
    public_url: str = "https://mcp.riagraph.com"
    export_max_rows: int = 50_000
    export_ttl: float = 24 * 3600
    export_max_bytes: int = 2 * 1024**3
    export_per_hour: float = 10
    # POST /optout from the email Worker; off unless both are set
    optout_dir: str | None = None
    optout_secret: str | None = None

    @classmethod
    def from_env(cls):
        return cls(session_per_min=_env("RIAGRAPH_SESSION_PER_MIN", 60), session_burst=_env("RIAGRAPH_SESSION_BURST", 20),
                   ip_per_min=_env("RIAGRAPH_IP_PER_MIN", 600), ip_burst=_env("RIAGRAPH_IP_BURST", 120),
                   max_inflight=_env("RIAGRAPH_MAX_INFLIGHT", 4, int), queue_wait=_env("RIAGRAPH_QUEUE_WAIT", 10),
                   query_timeout=_env("RIAGRAPH_QUERY_TIMEOUT", 20), max_body=_env("RIAGRAPH_MAX_BODY", 256 * 1024, int),
                   export_dir=os.environ.get("RIAGRAPH_EXPORT_DIR") or None,
                   public_url=os.environ.get("RIAGRAPH_PUBLIC_URL", "https://mcp.riagraph.com"),
                   export_max_rows=_env("RIAGRAPH_EXPORT_MAX_ROWS", 50_000, int),
                   export_ttl=_env("RIAGRAPH_EXPORT_TTL", 24 * 3600),
                   export_max_bytes=_env("RIAGRAPH_EXPORT_MAX_BYTES", 2 * 1024**3, int),
                   export_per_hour=_env("RIAGRAPH_EXPORT_PER_HOUR", 10),
                   optout_dir=os.environ.get("RIAGRAPH_OPTOUT_DIR") or None,
                   optout_secret=os.environ.get("RIAGRAPH_OPTOUT_SECRET") or None)


EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")


def mask_email(email):
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


class Buckets:
    """Token buckets per key. take() returns 0 when allowed, else the seconds to wait. Oldest keys are dropped past
    max_keys so memory stays bounded."""

    def __init__(self, per_min, burst, clock=time.monotonic, max_keys=50_000):
        self.rate, self.burst, self.clock, self.max_keys = per_min / 60, burst, clock, max_keys
        self.b = OrderedDict()
        self.lock = threading.Lock()

    def take(self, key):
        now = self.clock()
        with self.lock:
            tokens, last = self.b.pop(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            wait = 0 if tokens >= 1 else (1 - tokens) / self.rate
            self.b[key] = (tokens - 1 if not wait else tokens, now)
            while len(self.b) > self.max_keys:
                self.b.popitem(last=False)
        return wait


class Stats:
    def __init__(self):
        self.started = time.time()
        self.requests = self.errors = self.limited = self.too_large = 0
        self.tools = defaultdict(lambda: {"calls": 0, "errors": 0, "ms": deque(maxlen=1000)})
        self.sessions = set()
        self.lock = threading.Lock()

    def record(self, status, tool, ms, session):
        with self.lock:
            self.requests += 1
            self.errors += status >= 500
            self.limited += status == 429
            self.too_large += status == 413
            if session:
                self.sessions.add(session)
            if tool:
                t = self.tools[tool]
                t["calls"] += 1
                t["errors"] += status >= 400
                t["ms"].append(ms)

    def snapshot(self):
        def pct(xs, p):
            xs = sorted(xs)
            return round(xs[min(len(xs) - 1, int(p * len(xs)))], 1) if xs else None
        with self.lock:
            return {"uptime_s": round(time.time() - self.started), "requests": self.requests, "errors_5xx": self.errors,
                    "rate_limited": self.limited, "too_large": self.too_large, "sessions": len(self.sessions),
                    "tools": {k: {"calls": v["calls"], "errors": v["errors"], "p50_ms": pct(v["ms"], .5),
                                  "p95_ms": pct(v["ms"], .95)} for k, v in sorted(self.tools.items())}}


class _Hasher:
    def __init__(self):
        self.day, self.salt = None, b""

    def __call__(self, value):
        if not value:
            return None
        today = date.today()
        if today != self.day:
            self.day, self.salt = today, secrets.token_bytes(16)
        return hashlib.sha256(self.salt + value.encode()).hexdigest()[:12]


async def _send_json(send, status, obj, headers=()):
    body = json.dumps(obj).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            *headers]})
    await send({"type": "http.response.body", "body": body})


def _rpc_error(req_id, status, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": message, "data": {"http": status}}}


class HostedApp:
    def __init__(self, inner, srv, limits, stats):
        self.inner, self.srv, self.limits, self.stats = inner, srv, limits, stats
        self.trusted = trusted_peers()
        self.ip_buckets = Buckets(limits.ip_per_min, limits.ip_burst)
        self.session_buckets = Buckets(limits.session_per_min, limits.session_burst)
        self.export_buckets = Buckets(limits.export_per_hour / 60, limits.export_per_hour)
        self.hash = _Hasher()
        self.optout_lock = threading.Lock()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.inner(scope, receive, send)
        if scope["type"] != "http":
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        peer = (scope.get("client") or ("", 0))[0]
        proxied = "x-forwarded-for" in headers
        client = headers["x-forwarded-for"].split(",")[0].strip() if proxied and peer in self.trusted else peer
        path = scope["path"].rstrip("/") or "/"
        if path == "/health":
            ok, body = await asyncio.to_thread(self._health)
            return await _send_json(send, 200 if ok else 503, body)
        if path == "/stats" and peer in self.trusted and not proxied:
            return await _send_json(send, 200, {**self.stats.snapshot(), **(await asyncio.to_thread(self._health))[1]})
        if path.startswith("/exports/") and scope["method"] in ("GET", "HEAD"):
            return await self._download(scope, send, path.removeprefix("/exports/"))
        if path == "/optout" and self.limits.optout_dir and self.limits.optout_secret:
            if scope["method"] != "POST":
                return await _send_json(send, 405, {"error": "POST only"})
            return await self._optout(receive, send, headers, client)
        if path != "/mcp":
            return await _send_json(send, 404, {"error": "not found; the MCP endpoint is /mcp"})
        return await self._mcp(scope, receive, send, headers, client)

    async def _download(self, scope, send, name):
        from riagraph import exports
        f = exports.find(self.limits.export_dir, name, self.limits.export_ttl)
        if f is None:
            return await _send_json(send, 404, {"error": "no such export, or its link expired (links last 24 h)"})
        size = f.stat().st_size
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"text/csv; charset=utf-8"), (b"content-length", str(size).encode()),
            (b"content-disposition", f'attachment; filename="{exports.download_name(name)}"'.encode()),
            (b"cache-control", b"private, no-store"), (b"x-content-type-options", b"nosniff")]})
        if scope["method"] == "HEAD":
            return await send({"type": "http.response.body", "body": b""})
        with open(f, "rb") as fh:
            while chunk := await asyncio.to_thread(fh.read, 1 << 16):
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})

    async def _optout(self, receive, send, headers, client):
        if wait := self.ip_buckets.take(client):
            return await _send_json(send, 429, {"error": "rate limited"}, [(b"retry-after", str(round(wait) or 1).encode())])
        auth = headers.get("authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {self.limits.optout_secret}".encode()):
            return await _send_json(send, 401, {"error": "unauthorized"})
        body, more = b"", True
        while more and len(body) <= 4096:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body += msg.get("body", b"")
            more = msg.get("more_body", False)
        try:
            req = json.loads(body)
            email = req["email"].strip().lower()
        except (ValueError, KeyError, TypeError, AttributeError):
            return await _send_json(send, 400, {"error": "expected JSON {\"email\": ...}"})
        if len(body) > 4096 or not EMAIL_RE.match(email):
            return await _send_json(send, 400, {"error": "not an email address"})
        added = await asyncio.to_thread(self._record_optout, email, bool(req.get("needs_human")))
        log.info(json.dumps({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "m": "POST",
                             "path": "/optout", "status": 200, "client": self.hash(client)}))
        return await _send_json(send, 200, {"ok": True, "added": added})

    def _record_optout(self, email, needs_human):
        from riagraph import emails
        d = os.path.abspath(self.limits.optout_dir)
        os.makedirs(d, exist_ok=True)
        h = emails.optout_hash(email)
        with self.optout_lock:
            req = os.path.join(d, "requests.txt")
            have = set(open(req).read().split()) if os.path.exists(req) else set()
            if h not in have:
                with open(req, "a") as fh:
                    fh.write(h + "\n")
            with open(os.path.join(d, "log.txt"), "a") as fh:
                t = datetime.now(timezone.utc).isoformat(timespec="seconds")
                fh.write(f"{t}\t{mask_email(email)}\t{'new' if h not in have else 'repeat'}"
                         f"{chr(9) + 'needs_human' if needs_human else ''}\n")
        return h not in have

    def _health(self):
        try:
            con = self.srv.db.get()
            as_of = con.execute("select value from _meta where key = 'as_of'").fetchone()[0]
            return True, {"ok": True, "as_of": as_of}
        except Exception as e:  # noqa: BLE001
            return False, {"ok": False, "error": f"{type(e).__name__}: {e}"}

    async def _mcp(self, scope, receive, send, headers, client):
        t0 = time.perf_counter()
        session = headers.get("mcp-session-id")
        body, more = b"", True
        while more:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            body += msg.get("body", b"")
            more = msg.get("more_body", False)
            if len(body) > self.limits.max_body:
                break
        req_id, tool, method = None, None, None
        try:
            rpc = json.loads(body) if body else {}
            if isinstance(rpc, dict):
                req_id, method = rpc.get("id"), rpc.get("method")
                if method == "tools/call":
                    tool = str((rpc.get("params") or {}).get("name"))[:64]
        except ValueError:
            pass
        status = None

        async def respond(code, message, extra=()):
            nonlocal status
            status = code
            await _send_json(send, code, _rpc_error(req_id, code, message), extra)

        try:
            if len(body) > self.limits.max_body:
                return await respond(413, f"request too large (max {self.limits.max_body} bytes)")
            wait = self.ip_buckets.take(client) if scope["method"] == "POST" else 0
            if not wait and session and method == "tools/call":
                wait = self.session_buckets.take(session)
            if wait:
                return await respond(429, f"rate limit reached; retry in {wait:.0f} s",
                                     [(b"retry-after", str(max(1, round(wait))).encode())])
            if tool == "export_csv" and (wait := self.export_buckets.take(session or client)):
                return await respond(429, f"export limit reached ({self.limits.export_per_hour:g} an hour); "
                                          f"retry in {wait / 60:.0f} min",
                                     [(b"retry-after", str(max(1, round(wait))).encode())])
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}

            async def capture(msg):
                nonlocal status
                if msg["type"] == "http.response.start":
                    status = msg["status"]
                await send(msg)

            await self.inner(scope, replay, capture)
        finally:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            st = status or 500
            self.stats.record(st, tool, ms, self.hash(session))
            log.info(json.dumps({"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "m": scope["method"],
                                 "rpc": method, "tool": tool, "status": st, "ms": ms, "client": self.hash(client),
                                 "session": self.hash(session)}))


def create_app(limits=None, allowed_hosts=None):
    from mcp.server.transport_security import TransportSecuritySettings

    from riagraph import server
    limits = limits or Limits.from_env()
    srv = server.build_server(hosted=limits)
    hosts = allowed_hosts or [h.strip() for h in os.environ.get("RIAGRAPH_HOSTS", "localhost,127.0.0.1").split(",")]
    hosts = hosts + [f"{h}:*" for h in hosts if ":" not in h]
    inner = srv.streamable_http_app(json_response=True, max_sessions=5000, session_idle_timeout=1800,
                                    max_request_body_size=limits.max_body,
                                    transport_security=TransportSecuritySettings(allowed_hosts=hosts))
    return HostedApp(inner, srv, limits, Stats())


def main(host="127.0.0.1", port=8095):
    import uvicorn
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    log.setLevel(logging.INFO)
    if not data.db_path().exists():
        raise SystemExit(f"no data at {data.db_path()}: set RIAGRAPH_DB or run `riagraph data update` first")
    uvicorn.run(create_app(), host=host, port=port, log_level="warning", access_log=False, proxy_headers=False,
                timeout_graceful_shutdown=10)
