from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from common import trace


def test_spans_inside_each_other_share_one_trace():
    with trace.span("outer", "a") as outer:
        with trace.span("inner", "a") as inner:
            assert trace.current() is inner
            assert (inner.trace, inner.parent) == (outer.trace, outer.id)
        with trace.span("next service", "b", inner.header) as continued:
            assert (continued.trace, continued.parent) == (outer.trace, inner.id)
    assert trace.current() is None


ZEROS, ONES = "0" * 32, "1" * 32
WRONG = [None, "", "x", f"00-{ZEROS}-{ONES[:16]}-01", f"00-{ONES}-{ZEROS[:16]}-01", f"00-{'A' * 32}-{ONES[:16]}-01", f"00-{ONES}-{ONES[:16]}-01\n{{}}"]


@pytest.mark.parametrize("header", WRONG)
def test_a_wrong_header_starts_a_new_trace(header):
    with trace.span("x", "a", header) as this:
        assert this.parent is None and len(this.trace) == 32 and set(this.trace) != {"1"}


def test_an_exception_marks_the_span_and_passes_on():
    with pytest.raises(KeyError), trace.span("x", "a") as this:
        raise KeyError
    assert this.failed and trace.current() is None


def test_spans_reach_a_collector_and_a_missing_one_does_no_harm():
    got, arrived = [], threading.Event()

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            self.send_response(200)
            self.end_headers()
            arrived.set()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Collector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    exporter = trace._Exporter(f"http://127.0.0.1:{server.server_port}")
    this = trace.Span("question", "1" * 32, "2" * 16, facts={"ok": True, "n": 3, "usd": 0.5, "none": None, "text": "a"})
    exporter.add("app", this, this.began + 5)
    assert arrived.wait(5)
    server.shutdown()
    path, body = got[0]
    span = body["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert path == "/v1/traces" and span["traceId"] == "1" * 32 and span["parentSpanId"] == "2" * 16
    assert {a["key"]: a["value"] for a in span["attributes"]} == {"ok": {"boolValue": True}, "n": {"intValue": "3"}, "usd": {"doubleValue": 0.5}, "text": {"stringValue": "a"}}

    lost = trace._Exporter("http://127.0.0.1:9")
    for _ in range(3_000):  # more than the queue holds
        lost.add("app", this, this.began + 5)
