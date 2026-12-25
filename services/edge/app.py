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
import uuid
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

from .clients import Buckets, Connections, source_of
from .config import Config, from_env

HERE = Path(__file__).parent / "public"

REQUESTS = Counter("edge_requests_total", "HTTP requests by status class", ["status"])
LATENCY = Histogram("edge_request_seconds", "Time to the first byte of an HTTP reply")
SOCKETS = Gauge("edge_websockets_open", "Open WebSockets")
MESSAGES = Counter("edge_messages_total", "WebSocket messages from visitors", ["handled"])
REFUSED = Counter("edge_refused_total", "Requests and connections turned away", ["why"])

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
STRIP = b'<link rel="stylesheet" href="/demo/strip.css"><script defer src="/demo/strip.js"></script></head>'


def create_app(config: Config, transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    app_http = httpx.AsyncClient(
        base_url=f"http://{config.app_host}:{config.app_port}",
        timeout=httpx.Timeout(30.0, connect=3.0),
        transport=transport,
        trust_env=False,
    )
    gate_http = httpx.AsyncClient(base_url=config.gate_url, timeout=4.0, transport=transport, trust_env=False)
    requests = Buckets(config.http_burst, config.http_per_second)
    messages = Buckets(config.message_burst, config.messages_per_second)
    connections = Connections(config.ws_per_source, config.ws_total)
    salt = secrets.token_bytes(16)
    status_cache: dict[str, object] = {"at": -1e9, "value": None}
    status_lock = asyncio.Lock()

    def source(connection: Request | WebSocket) -> str:
        peer = connection.client.host if connection.client else None
        header = connection.headers.get(config.client_header) if config.client_header else None
        return source_of(peer, header, config.trusted_proxies)

    def alias(key: str) -> str:
        """Tells sources apart in the log of this process without writing down an address."""
        return hashlib.blake2s(key.encode(), key=salt, digest_size=5).hexdigest()

    def finish(response: Response, request_id: str) -> Response:
        for name, value in HEADERS.items():
            response.headers[name] = value
        if config.secure:
            response.headers["strict-transport-security"] = "max-age=31536000"
        response.headers["x-request-id"] = request_id
        return response

    async def budget() -> dict[str, object]:
        async with status_lock:
            if time.monotonic() - float(status_cache["at"]) > 3:  # type: ignore[arg-type]
                try:
                    reply = await gate_http.get("/status")
                    data = reply.json() if reply.status_code == 200 else {}
                except (httpx.HTTPError, ValueError):
                    data = {}
                value = {name: data.get(name) for name in ("mode", "reason", "used_today")}
                value["mode"] = value["mode"] or "unknown"
                status_cache.update(at=time.monotonic(), value=value)
            return dict(status_cache["value"])  # type: ignore[call-overload]

    async def answer(request: Request, path: str) -> Response:
        if path == "/healthz":
            return JSONResponse({"status": "ok"})
        if path == "/readyz":
            # For the load balancer: a release whose application does not come up must never get visitors.
            try:
                ready = (await app_http.get("/_stcore/health", timeout=3.0)).status_code == 200
                ready = ready and (await gate_http.get("/healthz", timeout=3.0)).status_code == 200
            except httpx.HTTPError:
                ready = False
            return JSONResponse({"status": "ok" if ready else "not ready"}, 200 if ready else 503)
        if path == "/demo/status":
            return JSONResponse(await budget(), headers={"cache-control": "no-store"})
        if path in ("/demo/strip.js", "/demo/strip.css"):
            kind = "text/javascript" if path.endswith("js") else "text/css"
            return Response((HERE / path.rsplit("/", 1)[1]).read_bytes(), media_type=kind, headers={"cache-control": "no-cache"})
        if not ALLOWED.fullmatch(path) or ".." in path:
            REFUSED.labels("path").inc()
            return PlainTextResponse("Not found", 404)

        forward = {name: request.headers[name] for name in SEND_ON if name in request.headers}
        forward |= {"host": config.public_host, "accept-encoding": "identity"}
        try:
            reply = await app_http.send(app_http.build_request("GET", path, headers=forward), stream=True)
        except httpx.HTTPError as err:
            log("app_unreachable", service="edge", level="error", error=type(err).__name__)
            return PlainTextResponse("The demo is starting or restarting. Please reload in a moment.", 503, headers={"retry-after": "5"})
        back = {name: reply.headers[name] for name in PASS_BACK if name in reply.headers}
        if path == "/":
            page = await reply.aread()
            await reply.aclose()
            if page.count(b"</head>") == 1:
                page = page.replace(b"</head>", STRIP)
            for name in ("content-length", "etag", "last-modified"):
                back.pop(name, None)
            response: Response = Response(page, reply.status_code, headers=back | {"cache-control": "no-cache"})
        else:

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
        started, request_id, path = time.monotonic(), uuid.uuid4().hex, request.url.path
        key = source(request)
        if path not in ("/healthz", "/readyz") and not requests.allow(key):
            REFUSED.labels("request_rate").inc()
            response: Response = PlainTextResponse("Too many requests. Please wait a moment.", 429, headers={"retry-after": "10"})
        else:
            response = await answer(request, path)
        seconds = time.monotonic() - started
        REQUESTS.labels(f"{response.status_code // 100}xx").inc()
        LATENCY.observe(seconds)
        if path not in ("/healthz", "/readyz", "/demo/status") and not (path.startswith("/static/") and response.status_code < 400):
            log("request", service="edge", request_id=request_id, client=alias(key), path=path[:200], status=response.status_code, ms=round(seconds * 1000))
        return finish(response, request_id)

    async def stream(visitor: WebSocket) -> None:
        key, request_id = source(visitor), uuid.uuid4().hex
        # Another site must not be able to open a session from a visitor's browser. A client that
        # sends no origin is not a browser, and this demo is only for browsers.
        if visitor.headers.get("origin") != config.public_origin:
            REFUSED.labels("origin").inc()
            await visitor.close(1008)
            return
        if not requests.allow(key) or not connections.enter(key):
            REFUSED.labels("connections").inc()
            log("socket_refused", service="edge", level="warning", request_id=request_id, client=alias(key))
            await visitor.close(1013)
            return
        SOCKETS.inc()
        started, count = time.monotonic(), 0
        try:
            offered = [p.strip() for p in visitor.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
            extra = {"cookie": visitor.headers["cookie"]} if "cookie" in visitor.headers else {}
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
                log("app_unreachable", service="edge", level="error", request_id=request_id, error=type(err).__name__)
                await visitor.close(1013)
                return
            async with inside:
                await visitor.accept(subprotocol=inside.subprotocol)

                async def inward() -> int:
                    nonlocal count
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
                        wait = messages.delay(key)
                        MESSAGES.labels("slowed" if wait else "passed").inc()
                        if wait:
                            # While this sleeps nothing more is read from this visitor, so a flood
                            # waits in its own connection.
                            await asyncio.sleep(wait)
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
                        log("socket_failed", service="edge", level="error", request_id=request_id, error=type(problem).__name__)
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await visitor.close(code if code not in (1005, 1006) else 1011)
        finally:
            SOCKETS.dec()
            connections.leave(key)
            log("socket_closed", service="edge", request_id=request_id, client=alias(key), messages=count, seconds=round(time.monotonic() - started, 1))

    @asynccontextmanager
    async def lifespan(_: Starlette):
        log("started", service="edge", origin=config.public_origin)
        yield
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
