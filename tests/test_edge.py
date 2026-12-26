"""The edge between a real WebSocket client and a stand-in for Streamlit, over real sockets."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import random
import re
import socket

import httpx
import pytest
import uvicorn
import websockets
from hypothesis import given, settings
from hypothesis import strategies as st
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route, WebSocketRoute

from edge.app import create_app, server_options
from edge.clients import Buckets, Connections, source_of
from edge.config import Config, from_env

ORIGIN = "https://demo.example"
PROXY = (ipaddress.ip_network("127.0.0.0/8"),)


def rerun(text: bytes = b"") -> bytes:
    """What a browser sends for a click: Streamlit's message number 11 with something inside."""
    return b"\x5a" + bytes([len(text)]) + text


def test_an_address_header_counts_only_when_our_own_proxy_sent_it():
    trusted = (ipaddress.ip_network("10.0.0.0/8"),)
    assert source_of("10.0.0.5", ["203.0.113.7"], trusted) == "203.0.113.7"
    assert source_of("203.0.113.9", ["198.51.100.1"], trusted) == "203.0.113.9"
    assert source_of("10.0.0.5", [], trusted) == "10.0.0.5"
    assert source_of("10.0.0.5", ["not an address"], trusted) == "10.0.0.5"
    assert source_of(None, ["203.0.113.7"], trusted) == "unknown"


@settings(max_examples=300, deadline=None)
@given(st.lists(st.text(alphabet="0123456789abcdef.:, []x\t", max_size=40), max_size=4))
def test_nothing_a_visitor_writes_into_the_header_changes_who_he_is(written):
    """CloudFront adds the visitor to the end, the balancer adds CloudFront. All that stands before is the visitor's."""
    trusted = (ipaddress.ip_network("10.0.0.0/8"),)
    last = ", ".join([*written[-1:], "203.0.113.7", "192.0.2.1"])
    assert source_of("10.0.0.5", [*written[:-1], last], trusted, 2) == "203.0.113.7"
    assert source_of("10.0.0.5", [*written, "203.0.113.7,192.0.2.1"], trusted, 2) == "203.0.113.7"


def test_address_forms():
    trusted = (ipaddress.ip_network("10.0.0.0/8"),)
    assert source_of("10.0.0.5", ["2001:db8:1:2:3:4:5:6, 192.0.2.1"], trusted, 2) == "2001:db8:1:2::/64"
    assert source_of("10.0.0.5", ["203.0.113.7"], trusted, 2) == "10.0.0.5"  # a proxy is missing: do not guess
    assert source_of("2001:db8:1:2::9", [], ()) == source_of("2001:db8:1:2:ffff::1", [], ())
    assert source_of("::ffff:203.0.113.7", [], ()) == "203.0.113.7"


def test_a_bucket_allows_a_burst_then_the_steady_rate():
    now = [0.0]
    bucket = Buckets(3, 0.5, clock=lambda: now[0])
    assert [bucket.allow("a") for _ in range(4)] == [True, True, True, False]
    assert bucket.allow("b") is True
    now[0] = 2.0
    assert [bucket.allow("a"), bucket.allow("a")] == [True, False]
    assert [bucket.delay("c") for _ in range(5)] == [0, 0, 0, 2.0, 4.0]


def test_waiting_has_an_upper_bound():
    bucket = Buckets(3, 0.5, clock=lambda: 0.0)
    assert max(bucket.delay("a") for _ in range(1_000)) == 3 / 0.5


def test_the_table_of_sources_stays_small():
    bucket = Buckets(3, 1, keep=100)
    for number in range(1_000):
        bucket.allow(str(number))
    assert len(bucket._levels) == 100


def test_connections_are_counted_per_source_and_in_total():
    open_ones = Connections(2, 3)
    assert [open_ones.enter("a"), open_ones.enter("a"), open_ones.enter("a")] == [True, True, False]
    assert [open_ones.enter("b"), open_ones.enter("c")] == [True, False]
    open_ones.leave("a")
    assert open_ones.enter("c") and open_ones.total == 3


def test_a_header_without_a_trusted_proxy_is_a_wrong_configuration():
    with pytest.raises(ValueError):
        from_env({"EDGE_PUBLIC_ORIGIN": ORIGIN, "EDGE_CLIENT_HEADER": "X-Client-Address"})
    for origin in ("demo.example", "https://demo.example/path", "ftp://demo.example"):
        with pytest.raises(ValueError):
            from_env({"EDGE_PUBLIC_ORIGIN": origin})


# ---------------------------------------------------------------------------------------------


class FakeStreamlit:
    """Records what reaches it. Everything it serves outside the allowed paths says LEAK."""

    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.headers: dict[str, str] = {}
        self.paths: list[str] = []
        self.page_headers: dict[str, str] = {}
        self.mode = "live"
        self.page_delay, self.page_status = 0.0, 200

    def app(self) -> Starlette:
        async def page(request):
            self.paths.append(request.url.path)
            if request.url.path == "/":
                self.page_headers = dict(request.headers)
                await asyncio.sleep(self.page_delay)
                return HTMLResponse("<html><head><title>x</title></head><body><div id=root></div></body></html>", self.page_status)
            if request.url.path == "/_stcore/health":
                reply = PlainTextResponse("ok")
                reply.set_cookie("_streamlit_xsrf", "t")
                return reply
            return PlainTextResponse("LEAK")

        async def stream(ws):
            self.headers = dict(ws.headers)
            offered = ws.headers.get("sec-websocket-protocol", "").split(",")[0].strip() or None
            await ws.accept(subprotocol=offered)
            with contextlib.suppress(Exception):
                while True:
                    data = await ws.receive_bytes()
                    self.received.append(data)
                    await ws.send_bytes(b"echo:" + data)

        async def status(_):
            return JSONResponse({"mode": self.mode, "reason": None, "used_today": 0.25, "limit_today_usd": 1.0, "internal": "LEAK"})

        return Starlette(routes=[Route("/status", status), Route("/healthz", page), WebSocketRoute("/_stcore/stream", stream), Route("/{p:path}", page, methods=["GET", "POST"])])


@contextlib.asynccontextmanager
async def serve(app, **options):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", **options))
    task = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - uvicorn offers no event for this
        await asyncio.sleep(0.01)
    try:
        yield port
    finally:
        server.should_exit = True
        await task


@contextlib.asynccontextmanager
async def stack(**limits):
    inner = FakeStreamlit()
    async with serve(inner.app()) as inner_port:
        setup = Config(ORIGIN, "127.0.0.1", inner_port, f"http://127.0.0.1:{inner_port}", client_header="x-client-address", trusted_proxies=PROXY, **limits)
        async with serve(create_app(setup), **server_options(setup)) as port:
            yield inner, port


def visit(port: int, address: str = "203.0.113.1", origin: str | None = ORIGIN, **extra):
    headers = {"x-client-address": address} | extra.pop("headers", {})
    return websockets.connect(f"ws://127.0.0.1:{port}/_stcore/stream", origin=origin, additional_headers=headers, proxy=None, **extra)


def test_a_browser_session_passes_through_unchanged():
    async def run():
        async with stack() as (inner, port):
            async with visit(port, subprotocols=["streamlit", "token"], headers={"cookie": "_streamlit_xsrf=t"}) as ws:
                await ws.send(rerun(b"\x01\x02"))
                assert await ws.recv() == b"echo:" + rerun(b"\x01\x02")
                assert ws.subprotocol == "streamlit"
            assert inner.headers["host"] == "demo.example" and inner.headers["origin"] == ORIGIN
            assert inner.headers["cookie"] == "_streamlit_xsrf=t"
            assert "x-client-address" not in inner.headers
            assert len(inner.headers["x-session"]) == 32 and len(inner.headers["x-visitor"]) == 10

    asyncio.run(run())


@pytest.mark.parametrize("origin", ["https://evil.example", "http://demo.example", "https://demo.example.evil.example", "null", None])
def test_other_sites_cannot_open_a_session(origin):
    async def run():
        async with stack() as (inner, port):
            with pytest.raises(websockets.exceptions.InvalidStatus):
                async with visit(port, origin=origin):
                    pass
            assert inner.headers == {}

    asyncio.run(run())


def test_a_flood_is_slowed_and_the_others_do_not_notice():
    async def run():
        async with stack(message_burst=5, messages_per_second=2.0) as (inner, port), visit(port, "203.0.113.66") as noisy, visit(port, "203.0.113.67") as quiet:
            for _ in range(100):
                await noisy.send(rerun(b"flood"))
            loop = asyncio.get_running_loop()
            waits = []
            for _ in range(4):
                began = loop.time()
                await quiet.send(rerun(b"hello"))
                assert await asyncio.wait_for(quiet.recv(), 2) == b"echo:" + rerun(b"hello")
                waits.append(loop.time() - began)
                await asyncio.sleep(0.2)
            assert max(waits) < 0.5
            assert 5 <= inner.received.count(rerun(b"flood")) <= 9

    asyncio.run(run())


def test_a_second_connection_or_a_made_up_address_gives_no_new_allowance():
    async def run():
        async with stack(message_burst=3, messages_per_second=0.5) as (inner, port):
            async with visit(port, "203.0.113.5") as one, visit(port, "203.0.113.5", headers={"x-forwarded-for": "198.51.100.9"}) as two:
                for _ in range(5):
                    await one.send(rerun(b"m"))
                    await two.send(rerun(b"m"))
                await asyncio.sleep(0.4)
                assert inner.received.count(rerun(b"m")) == 3

    asyncio.run(run())


def test_too_many_connections_from_one_source():
    async def run():
        async with stack(ws_per_source=2) as (_, port):
            async with visit(port), visit(port):
                with pytest.raises(websockets.exceptions.InvalidStatus):
                    async with visit(port):
                        pass
                async with visit(port, "203.0.113.2"):
                    pass
            await asyncio.sleep(0.1)
            async with visit(port):  # closing gives the place back
                pass

    asyncio.run(run())


@pytest.mark.parametrize(("message", "code"), [(b"x" * 65_537, 1009), (b"x" * 200_000, 1009), ("text", 1003)])
def test_oversized_and_text_messages_end_the_connection(message, code):
    async def run():
        async with stack() as (inner, port), visit(port) as ws:
            with contextlib.suppress(websockets.exceptions.ConnectionClosed):
                await ws.send(message)
            await asyncio.wait_for(ws.wait_closed(), 3)
            assert ws.close_code == code and inner.received == []

    asyncio.run(run())


def test_an_idle_connection_is_closed():
    async def run():
        async with stack(idle_s=0.2) as (_, port), visit(port) as ws:
            await asyncio.wait_for(ws.wait_closed(), 3)
            assert ws.close_code == 1001

    asyncio.run(run())


HIDDEN = [
    "/_stcore/metrics", "/_stcore/script-health-check", "/_stcore/agent/interact", "/_stcore/agent/openapi.json", "/_stcore/agent/mcp",
    "/_stcore/upload_file/a/b", "/_stcore/bidi-components/x", "/component/x", "/app/static/x", "/metrics", "/status", "/v1/messages", "/.env",
    "/static/../_stcore/metrics", "/static/%2e%2e/_stcore/metrics", "/static/..%2f_stcore%2fmetrics", "/%5fstcore/metrics", "//_stcore/metrics",
    "/_stcore/health/../metrics", "/_STCORE/METRICS", "/static//x/../../status", "/media/../status", "/static/x%00", "/static/x%0a", "/media/.", "/static/./a",
]  # fmt: skip


@pytest.mark.parametrize("path", HIDDEN)
def test_internal_paths_do_not_exist_from_outside(path):
    async def run():
        async with stack() as (inner, port):
            # Written by hand, because a client library would tidy the path up before sending it.
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"GET {path} HTTP/1.1\r\nHost: demo.example\r\nConnection: close\r\n\r\n".encode())
            reply = await asyncio.wait_for(reader.read(), 3)
            writer.close()
            assert b" 404 " in reply.split(b"\r\n")[0] and b"LEAK" not in reply
            assert inner.paths == []

    asyncio.run(run())


def test_pages_headers_and_methods():
    async def run():
        async with stack() as (_, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"x-client-address": "203.0.113.1"}) as web:
            page = await web.get("/")
            assert page.status_code == 200 and page.text.count("/demo/strip.js") == 1
            for name in ("content-security-policy", "strict-transport-security", "x-content-type-options", "x-frame-options", "referrer-policy"):
                assert name in page.headers
            assert "server" not in page.headers
            assert (await web.get("/demo/status")).json() == {"mode": "live", "reason": None, "used_today": 0.25, "limit_today_usd": 1.0, "full": False}
            health = await web.get("/_stcore/health")
            assert "Secure" in health.headers["set-cookie"]
            assert (await web.get("/readyz")).status_code == 200
            for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
                assert (await web.request(method, "/")).status_code == 405

    asyncio.run(run())


def test_http_requests_have_a_limit_per_source():
    async def run():
        async with stack(http_burst=5, http_per_second=0.1) as (_, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web:
            codes = [(await web.get("/", headers={"x-client-address": "203.0.113.1"})).status_code for _ in range(7)]
            assert codes == [200] * 5 + [429] * 2
            assert (await web.get("/", headers={"x-client-address": "203.0.113.2"})).status_code == 200
            # The balancer asks without a visitor's address and is never refused. A visitor who asks is counted.
            assert {(await web.get("/readyz")).status_code for _ in range(10)} == {200}
            assert (await web.get("/readyz", headers={"x-client-address": "203.0.113.1"})).status_code == 429

    asyncio.run(run())


def test_an_office_behind_one_address_can_open_the_page_together():
    """One page is well over a hundred files. Counting them like other requests left visitors with half a page."""

    async def run():
        async with stack() as (_, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"x-client-address": "203.0.113.1"}) as web:
            for _ in range(10):
                assert (await web.get("/")).status_code == 200
                codes = {(await web.get(f"/static/js/{number}.js")).status_code for number in range(150)}
                assert codes == {200}
            assert 429 in {(await web.get("/")).status_code for _ in range(400)}

    asyncio.run(run())


def test_when_the_application_is_down_the_visitor_gets_a_sentence_and_the_balancer_a_no():
    async def run():
        setup = Config(ORIGIN, "127.0.0.1", 9, "http://127.0.0.1:9")
        async with serve(create_app(setup), **server_options(setup)) as port, httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web:
            reply = await web.get("/")
            assert reply.status_code == 503 and "reload" in reply.text
            assert (await web.get("/readyz")).status_code == 503
            assert (await web.get("/healthz")).status_code == 200
            assert (await web.get("/demo/status")).json()["mode"] == "unknown"

    asyncio.run(run())


def test_the_log_has_no_addresses(capsys):
    async def run():
        async with stack() as (_, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web:
            await web.get("/", headers={"x-client-address": "203.0.113.77"})
            async with visit(port, "203.0.113.77") as ws:
                await ws.send(rerun(b"private words"))
                await ws.recv()

    asyncio.run(run())
    written = capsys.readouterr().out
    events = [json.loads(line)["event"] for line in written.splitlines()]
    assert "request" in events and "socket_closed" in events
    assert "203.0.113.77" not in written and "private" not in written


def test_the_switch_closes_the_page_and_open_visits(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("edge.app.time", type("T", (), {"monotonic": staticmethod(lambda: now[0])}))

    async def run():
        async with stack() as (inner, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web, visit(port) as ws:
            await ws.send(rerun(b"before"))
            assert await ws.recv() == b"echo:" + rerun(b"before")
            inner.mode = "paused"
            now[0] += 11  # the edge asks the gate every few seconds, not for every message
            page = await web.get("/")
            assert page.status_code == 503 and "switched off" in page.text and "content-security-policy" in page.headers
            await ws.send(rerun(b"after"))
            await asyncio.wait_for(ws.wait_closed(), 3)
            assert inner.received == [rerun(b"before")]
            with pytest.raises(websockets.exceptions.InvalidStatus):
                async with visit(port):
                    pass
            assert (await web.get("/healthz")).status_code == 200
            inner.mode = "live"
            now[0] += 11
            assert (await web.get("/")).status_code == 200

    asyncio.run(run())


def test_a_slow_gate_does_not_hold_up_the_visitors():
    """Every message asks for the state of the budget. A gate that hangs must cost them nothing but the first look."""

    async def run():
        inner = FakeStreamlit()

        async def hang(reader, writer):
            await reader.read(65_536)
            await asyncio.sleep(30)

        silent = await asyncio.start_server(hang, "127.0.0.1", 0)
        gate = f"http://127.0.0.1:{silent.sockets[0].getsockname()[1]}"
        async with serve(inner.app()) as inner_port:
            setup = Config(ORIGIN, "127.0.0.1", inner_port, gate, client_header="x-client-address", trusted_proxies=PROXY, message_burst=50)
            async with serve(create_app(setup), **server_options(setup)) as port, visit(port) as ws:
                loop, waits = asyncio.get_running_loop(), []
                for _ in range(20):
                    began = loop.time()
                    await ws.send(rerun(b"q"))
                    await asyncio.wait_for(ws.recv(), 5)
                    waits.append(loop.time() - began)
                    await asyncio.sleep(0.2)
                assert max(waits) < 0.5, waits
        silent.close()

    asyncio.run(run())


def test_a_flood_of_page_requests_does_not_reach_the_application():
    async def run():
        async with stack() as (inner, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web:
            replies = await asyncio.gather(*(web.get("/", headers={"x-client-address": f"203.0.113.{n}"}) for n in range(200)))
            assert {reply.status_code for reply in replies} == {200} and len({reply.text for reply in replies}) == 1
            assert inner.paths == ["/"]

    asyncio.run(run())


def test_nobody_can_shape_the_page_that_others_get():
    async def run():
        async with stack() as (inner, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web:
            crafted = {"if-none-match": '"x"', "range": "bytes=0-3", "accept": "x/y", "cookie": "a=b", "accept-language": "xx", "x-client-address": "203.0.113.1"}
            first = await web.get("/?x=1", headers=crafted)
            assert first.status_code == 200 and "root" in first.text
            assert not {"if-none-match", "range", "cookie", "accept-language"} & set(inner.page_headers)
            assert inner.page_headers["accept"] == "text/html"

    asyncio.run(run())


def test_a_full_demo_says_so():
    async def run():
        async with stack(ws_total=1) as (_, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as web:
            async with visit(port):
                assert (await web.get("/demo/status")).json()["full"] is True
                with pytest.raises(websockets.exceptions.InvalidStatus):
                    async with visit(port, "203.0.113.2"):
                        pass
            await asyncio.sleep(0.1)
            assert (await web.get("/demo/status")).json()["full"] is False

    asyncio.run(run())


def test_a_page_left_open_does_not_use_up_the_allowance_for_questions():
    async def run():
        async with stack(message_burst=2, messages_per_second=0.01) as (inner, port), visit(port) as ws:
            for _ in range(50):
                await ws.send(b"\x88\x01\x01")  # Streamlit's heartbeat
            await ws.send(rerun(b"q"))
            for _ in range(51):
                last = await asyncio.wait_for(ws.recv(), 2)
            assert last == b"echo:" + rerun(b"q")

    asyncio.run(run())


PIECES = """/ // . .. %2e%2e %2E ..; %2f %5c \\ _stcore %5fstcore _STCORE metrics agent health host-config upload_file stream static media component
app status v1 messages readyz demo strip.js index.html a.js %00 %0d%0a %c0%ae ? x=1 ; ~""".split()  # noqa: SIM905 - easier to read than a list
SAFE = {"/", "/favicon.png", "/manifest.json", "/_stcore/health", "/_stcore/host-config"}


def test_no_combination_of_path_pieces_reaches_an_internal_page():
    """What arrives at the application is always on the short list, however the path was put together."""
    chance = random.Random(8290)
    starts = ["", "/static", "/media", "/_stcore", "/_stcore/health", "/demo"]
    paths = [chance.choice(starts) + "/" + "".join(piece + chance.choice(["/", ""]) for piece in chance.choices(PIECES, k=chance.randint(1, 6))) for _ in range(3_000)]

    async def run():
        async with stack(http_burst=10_000, static_burst=10_000) as (inner, port):

            async def some(part: list[str]) -> None:
                for path in part:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
                    assert (await asyncio.wait_for(reader.read(), 5)).startswith(b"HTTP/1.1 ")
                    writer.close()

            await asyncio.gather(*(some(paths[n::30]) for n in range(30)))
            assert len(set(inner.paths)) > 5, set(inner.paths)  # some were fine, so this test does reach the other side
            wrong = [p for p in inner.paths if p not in SAFE and not re.fullmatch(r"/(static|media)/[\w./-]+", p) or ".." in p]
            assert wrong == []

    asyncio.run(run())


def test_a_busy_application_does_not_hold_up_the_page_but_a_dead_one_is_noticed(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("edge.app.time", type("T", (), {"monotonic": staticmethod(lambda: now[0])}))

    async def run():
        async with stack() as (inner, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) as web:
            assert (await web.get("/")).status_code == 200
            inner.page_delay = 1.0
            now[0] += 10
            loop = asyncio.get_running_loop()
            began = loop.time()
            assert (await web.get("/")).status_code == 200
            assert loop.time() - began < 0.5
            await asyncio.sleep(1.2)
            inner.page_delay, inner.page_status = 0.0, 500
            now[0] += 31
            assert (await web.get("/")).status_code == 503

    asyncio.run(run())


def test_the_first_crowd_after_a_quiet_time_does_not_wait_for_a_busy_application(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("edge.app.time", type("T", (), {"monotonic": staticmethod(lambda: now[0])}))

    async def run():
        async with stack(page_every_s=0.05) as (inner, port), httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5) as web:
            for _ in range(10):  # a hundred seconds in which nobody asks
                now[0] += 10
                await asyncio.sleep(0.12)
            inner.page_delay = 2.0
            loop = asyncio.get_running_loop()
            began = loop.time()
            assert (await web.get("/")).status_code == 200
            assert loop.time() - began < 0.5

    asyncio.run(run())
