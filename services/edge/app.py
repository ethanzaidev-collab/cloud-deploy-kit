"""A reverse proxy for one Streamlit application, closed by default.

Streamlit answers a question over a WebSocket, not with one HTTP request per question. A limit on
HTTP requests alone would therefore not see a visitor who asks in a loop, so this proxy also
counts the messages inside each WebSocket. A source that sends too many is slowed down, never the
others.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import websockets
from prometheus_client import Counter, Gauge, Histogram, start_http_server
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from common.logs import log
from common.trace import span

from .clients import Buckets, Connections, source_of
from .config import Config, from_env
from .messages import is_cheap, refused

HERE = Path(__file__).parent / "public"

REQUESTS = Counter("edge_requests_total", "HTTP requests by status class", ["status"])
LATENCY = Histogram("edge_request_seconds", "Time to the first byte of an HTTP reply")
LEDGER_USED = Gauge("edge_budget_used", "Share of today's model budget the gate reports, 0 to 1")
SOCKETS = Gauge("edge_websockets_open", "Open WebSockets")
MESSAGES = Counter("edge_messages_total", "WebSocket messages from visitors", ["handled"])
REFUSED = Counter("edge_refused_total", "Requests and connections turned away", ["why"])

# Counters start at zero, not at their first event: see the note in gate/app.py.
for _status in ("2xx", "4xx", "5xx"):
    REQUESTS.labels(_status)
for _handled in ("passed", "slowed"):
    MESSAGES.labels(_handled)
for _why in ("path", "request_rate", "origin", "connections", "message_size", "message_kind"):
    REFUSED.labels(_why)

# The parts of Streamlit that a browser needs. Everything else stays inside: its metrics, uploads,
# script health check and the agent API, which would answer questions over plain HTTP.
ALLOWED = re.compile(
    r"/|/favicon\.png|/manifest\.json|/static/[\w./-]+|/media/[\w.-]+"
    r"|/_stcore/(?:health|host-config)"
)

# Streamlit starts from an inline script, and its charts compile their expressions at run time, so
# scripts need these two allowances. What matters most here still holds: the page can only load
# from and send to this site, so text planted in an answer cannot carry data elsewhere.
CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'none'",
        "frame-src 'none'",
        "frame-ancestors 'none'",
    ]
)
HEADERS = {
    "content-security-policy": CSP,
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "permissions-policy": "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
    "cross-origin-opener-policy": "same-origin",
}
SEND_ON = ("accept", "accept-language", "range", "if-none-match", "if-modified-since", "cookie")
PASS_BACK = ("content-type", "content-length", "content-range", "accept-ranges", "cache-control", "etag", "last-modified")
NOTICE = (HERE / "notice.html").read_text(encoding="utf-8")


def notice(title: str, text: str, status: int, retry_s: int, reload: bool = False) -> Response:
    """A page of our own, in the look of the application, for the times when the application is not there to answer."""
    page = NOTICE.replace("<!--title-->", title).replace("<!--text-->", text)
    page = page.replace("<!--refresh-->", f'<meta http-equiv="refresh" content="{retry_s}">' if reload else "")
    return Response(page, status, {"retry-after": str(retry_s), "cache-control": "no-store"}, "text/html")


STRIP = b'<link rel="stylesheet" href="/demo/strip.css"><script defer src="/demo/strip.js"></script></head>'


def create_app(config: Config, transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    app_http = httpx.AsyncClient(
        base_url=f"http://{config.app_host}:{config.app_port}",
        timeout=httpx.Timeout(30.0, connect=3.0),
        transport=transport,
        trust_env=False,
    )
    gate_http = httpx.AsyncClient(base_url=config.gate_url, timeout=1.0, transport=transport, trust_env=False)
    requests = Buckets(config.http_burst, config.http_per_second)
    # Files that never change are cheap to serve, and a page that is refused some of them is broken.
    files = Buckets(config.static_burst, config.static_per_second)
    messages = Buckets(config.message_burst, config.messages_per_second)
    signals = Buckets(config.http_burst, config.http_per_second)
    connections = Connections(config.ws_per_source, config.ws_total)
    salt = secrets.token_bytes(16)
    status_cache: dict[str, object] = {"at": -1e9, "value": {"mode": "unknown", "reason": None, "used_today": None, "limit_today_usd": None}}
    refreshing: set[asyncio.Task[None]] = set()
    start_page: dict[str, object] = {"at": -1e9, "body": b""}
    page_task: asyncio.Task[None] | None = None

    def source(connection: Request | WebSocket) -> str:
        peer = connection.client.host if connection.client else None
        headers = connection.headers.getlist(config.client_header) if config.client_header else []
        return source_of(peer, headers, config.trusted_proxies, config.client_hops)

    def alias(key: str) -> str:
        """Tells sources apart in the log of this process without writing down an address."""
        return hashlib.blake2s(key.encode(), key=salt, digest_size=5).hexdigest()

    def finish(response: Response, trace: str) -> Response:
        for name, value in HEADERS.items():
            response.headers[name] = value
        if config.secure:
            response.headers["strict-transport-security"] = "max-age=31536000"
        response.headers["x-request-id"] = trace
        return response

    async def ask_gate() -> None:
        try:
            reply = await gate_http.get("/status")
            data = reply.json() if reply.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            data = {}
        value = {name: data.get(name) for name in ("mode", "reason", "used_today", "limit_today_usd")}
        value["mode"] = value["mode"] or "unknown"
        if isinstance(value["used_today"], (int, float)):
            LEDGER_USED.set(value["used_today"])
        status_cache.update(at=time.monotonic(), value=value)

    async def budget() -> dict[str, object]:
        """What the gate last said. Every page and every message asks, so a slow gate must not hold them up:
        an answer that is a few seconds old is used while a newer one is fetched on the side."""
        age = time.monotonic() - float(status_cache["at"])  # type: ignore[arg-type]
        if age > 3 and not refreshing:
            task = asyncio.create_task(ask_gate())
            refreshing.add(task)
            task.add_done_callback(refreshing.discard)
        if age > 10 and refreshing:
            await asyncio.wait(set(refreshing), timeout=1.0)
        return dict(status_cache["value"])  # type: ignore[call-overload]

    async def load_start_page() -> None:
        # Without a single header from the visitor: nobody can shape what others get.
        reply = await app_http.get("/", headers={"host": config.public_host, "accept": "text/html", "accept-encoding": "identity"})
        if reply.status_code != 200 or reply.content.count(b"</head>") != 1:
            raise httpx.HTTPError("this is not the start page")
        start_page.update(at=time.monotonic(), body=reply.content.replace(b"</head>", STRIP))

    def page_age() -> float:
        """Seconds since the start page was fetched. When it is getting old, a new one is on its way."""
        nonlocal page_task
        age = time.monotonic() - float(start_page["at"])  # type: ignore[arg-type]
        if age > 5 and (page_task is None or page_task.done()):
            page_task = asyncio.create_task(load_start_page())
            page_task.add_done_callback(lambda task: task.cancelled() or task.exception())
        return age

    async def keep_page_fresh() -> None:
        """Also while nobody asks. Otherwise the first crowd after a quiet minute would wait for the application."""
        while True:
            await asyncio.sleep(config.page_every_s)
            page_age()

    async def current_start_page() -> bytes:
        """The same for everybody, so page requests do not have to reach the application, nor wait for it when it is busy."""
        if page_age() > 30 and page_task is not None:
            await asyncio.shield(page_task)
        return start_page["body"]  # type: ignore[return-value]

    async def answer(request: Request, path: str) -> Response:
        if path == "/healthz":
            return JSONResponse({"status": "ok", "release": os.environ.get("RELEASE", "local")})
        if path == "/readyz":
            # For the load balancer: a release whose application does not come up must never get visitors.
            try:
                # Not the gate: it is a service of its own, and restarting this one would not mend it.
                ready = (await app_http.get("/_stcore/health", timeout=10.0)).status_code == 200
            except httpx.HTTPError:
                ready = False
            return JSONResponse({"status": "ok" if ready else "not ready"}, 200 if ready else 503)
        if path == "/demo/status":
            return JSONResponse(await budget() | {"full": connections.total >= config.ws_total}, headers={"cache-control": "no-store"})
        if path in ("/demo/strip.js", "/demo/strip.css"):
            kind = "text/javascript" if path.endswith("js") else "text/css"
            return Response((HERE / path.rsplit("/", 1)[1]).read_bytes(), media_type=kind, headers={"cache-control": "no-cache"})
        # The client library below tidies dots away, and what it asks for must be what was checked here.
        if not ALLOWED.fullmatch(path) or ".." in path or "." in path.split("/"):
            REFUSED.labels("path").inc()
            return PlainTextResponse("Not found", 404)

        if path == "/" and (await budget())["mode"] == "paused":
            return notice("This demo is switched off", "Its owner has paused it, so no questions are answered at the moment. Please come back later.", 503, 3600)

        forward = {name: request.headers[name] for name in SEND_ON if name in request.headers}
        forward |= {"host": config.public_host, "accept-encoding": "identity"}
        try:
            if path == "/":
                return Response(await current_start_page(), media_type="text/html", headers={"cache-control": "no-cache"})
            reply = await app_http.send(app_http.build_request("GET", path, headers=forward), stream=True)
        except httpx.HTTPError as err:
            log("app_unreachable", service="edge", level="error", error=type(err).__name__)
            if path == "/":
                return notice("The demo is starting", "This takes a few seconds. The page reloads by itself.", 503, 5, reload=True)
            return PlainTextResponse("The demo is starting. Please try again in a moment.", 503, headers={"retry-after": "5"})
        back = {name: reply.headers[name] for name in PASS_BACK if name in reply.headers}

        async def body():
            try:
                async for chunk in reply.aiter_raw():
                    yield chunk
            finally:
                await reply.aclose()

        response = StreamingResponse(body(), reply.status_code, headers=back)
        for cookie in reply.headers.get_list("set-cookie"):
            if config.secure and "secure" not in cookie.lower().replace(" ", "").split(";"):
                cookie += "; Secure"
            response.headers.append("set-cookie", cookie)
        return response

    async def http(request: Request) -> Response:
        path, key = request.url.path, source(request)
        # Only our own balancer asks without a visitor's address. Anyone else who asks is counted.
        quiet = path in ("/healthz", "/readyz") and not (config.client_header and config.client_header in request.headers)
        with span("page request", "edge", path=path[:200]) as this:
            started = time.monotonic()
            if not quiet and not (files if path.startswith(("/static/", "/demo/strip")) else requests).allow(key):
                REFUSED.labels("request_rate").inc()
                if path == "/":
                    response = notice("Too many requests", "This page was opened very often from your address. It reloads by itself in ten seconds.", 429, 10, reload=True)
                else:
                    response = PlainTextResponse("Too many requests. Please wait a moment.", 429, headers={"retry-after": "10"})
            else:
                response = await answer(request, path)
            seconds = time.monotonic() - started
            this.facts["status"] = response.status_code
            this.failed = response.status_code >= 500
            if not quiet:
                REQUESTS.labels(f"{response.status_code // 100}xx").inc()
                LATENCY.observe(seconds)
            this.quiet = response.status_code < 400 and (quiet or path == "/demo/status" or path.startswith("/static/"))
            if not this.quiet:
                level = "error" if response.status_code >= 500 else "info"
                log("request", service="edge", level=level, client=alias(key), path=path[:200], status=response.status_code, ms=round(seconds * 1000))
            return finish(response, this.trace)

    async def stream(visitor: WebSocket) -> None:
        with span("visit", "edge") as visit:
            await serve(visitor, visit.trace)

    async def serve(visitor: WebSocket, session: str) -> None:
        key = source(visitor)
        # Another site must not be able to open a session from a visitor's browser. A client that
        # sends no origin is not a browser, and this demo is only for browsers.
        if visitor.headers.get("origin") != config.public_origin:
            REFUSED.labels("origin").inc()
            await visitor.close(1008)
            return
        if (await budget())["mode"] == "paused":
            await visitor.close(1013)
            return
        if not requests.allow(key) or not connections.enter(key):
            REFUSED.labels("connections").inc()
            log("socket_refused", service="edge", level="warning", client=alias(key))
            await visitor.close(1013)
            return
        SOCKETS.inc()
        started, count, slowed = time.monotonic(), 0, False
        try:
            offered = [p.strip() for p in visitor.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
            # The application names this session in its own log lines, which ties a question to its visit.
            # The second name stands for the source, so that the gate can give each a share of the budget.
            extra = {"x-session": session, "x-visitor": alias(key)}
            if "cookie" in visitor.headers:
                extra["cookie"] = visitor.headers["cookie"]
            try:
                inside = await websockets.connect(
                    f"ws://{config.public_host}/_stcore/stream",
                    host=config.app_host,
                    port=config.app_port,
                    origin=config.public_origin,
                    subprotocols=offered or None,
                    additional_headers=extra,
                    compression=None,
                    max_size=None,
                    open_timeout=10,
                    proxy=None,
                )
            except (OSError, TimeoutError, websockets.exceptions.WebSocketException) as err:
                log("app_unreachable", service="edge", level="error", error=type(err).__name__)
                await visitor.close(1013)
                return
            async with inside:
                await visitor.accept(subprotocol=inside.subprotocol)

                async def inward() -> int:
                    nonlocal count, slowed
                    while True:
                        try:
                            event = await asyncio.wait_for(visitor.receive(), config.idle_s)
                        except TimeoutError:
                            return 1001
                        if event["type"] == "websocket.disconnect":
                            return 1000
                        data = event.get("bytes")
                        if data is None:
                            return 1003  # Streamlit speaks binary only
                        if len(data) > config.max_message:
                            REFUSED.labels("message_size").inc()
                            return 1009
                        why = refused(data)
                        if why:
                            REFUSED.labels("message_kind").inc()
                            log("message_refused", service="edge", level="warning", client=alias(key), kind=why)
                        wait = (signals if is_cheap(data) else messages).delay(key)
                        MESSAGES.labels("slowed" if wait else "passed").inc()
                        if wait:
                            if not slowed:
                                slowed = True
                                log("visitor_slowed", service="edge", level="warning", client=alias(key))
                            # While this sleeps nothing more is read from this visitor, so a flood
                            # waits in its own connection.
                            await asyncio.sleep(wait)
                        if (await budget())["mode"] == "paused":
                            return 1001
                        if why == "malformed":
                            return 1002
                        if why:
                            continue
                        count += 1
                        await inside.send(data)

                async def outward() -> int:
                    async for data in inside:
                        if isinstance(data, bytes):
                            await visitor.send_bytes(data)
                    return inside.close_code or 1011

                tasks = [asyncio.create_task(inward()), asyncio.create_task(outward())]
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                code = 1011
                for task in done:
                    problem = task.exception()
                    if problem is None:
                        code = task.result()
                    elif not isinstance(problem, (WebSocketDisconnect, websockets.exceptions.ConnectionClosed, RuntimeError)):
                        log("socket_failed", service="edge", level="error", error=type(problem).__name__)
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await visitor.close(code if code not in (1005, 1006) else 1011)
        finally:
            SOCKETS.dec()
            connections.leave(key)
            log("socket_closed", service="edge", client=alias(key), messages=count, seconds=round(time.monotonic() - started, 1))

    @asynccontextmanager
    async def lifespan(_: Starlette):
        log("started", service="edge", origin=config.public_origin)
        fresh = asyncio.create_task(keep_page_fresh())
        yield
        fresh.cancel()
        await app_http.aclose()
        await gate_http.aclose()

    return Starlette(
        lifespan=lifespan,
        routes=[WebSocketRoute("/_stcore/stream", stream), Route("/{path:path}", http, methods=["GET"])],
    )


def server_options(config: Config) -> dict[str, object]:
    """How uvicorn must run this app. The tests start it with the same options."""
    return {
        "access_log": False,
        "server_header": False,
        # The source address is worked out in clients.py under its own trust rule. Left on, uvicorn
        # would believe X-Forwarded-For first, and a visitor could pick a new address every time.
        "proxy_headers": False,
        "ws_max_size": config.max_message + 1,
        "ws_max_queue": 4,
        "ws_per_message_deflate": False,
        "h11_max_incomplete_event_size": 16_384,
        "timeout_keep_alive": 75,
        "timeout_graceful_shutdown": 20,
    }


def main() -> None:
    import uvicorn

    config = from_env()
    start_http_server(int(os.environ.get("EDGE_METRICS_PORT", "9100")))
    log("limits", service="edge", limits=json.loads(json.dumps({k: v for k, v in vars(config).items() if isinstance(v, (int, float))})))
    uvicorn.run(create_app(config), host="0.0.0.0", port=8000, log_level="warning", **server_options(config))  # noqa: S104


if __name__ == "__main__":
    main()
