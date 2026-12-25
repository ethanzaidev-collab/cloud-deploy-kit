"""One number per question, from the visitor's click to the model provider and back.

The number is a W3C trace id. It travels in the ``traceparent`` header, appears as ``trace`` in
every log line about the question, and names the trace in Tempo when TRACE_ENDPOINT is set. Spans
are sent as OTLP over HTTP in its JSON form, which needs no library, from a background thread
that drops them when it cannot keep up: watching the service must never slow it down.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import queue
import re
import secrets
import threading
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

_HEADER = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")
_current: contextvars.ContextVar[Span | None] = contextvars.ContextVar("span", default=None)


@dataclass
class Span:
    name: str
    trace: str
    parent: str | None = None
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    began: int = field(default_factory=time.time_ns)
    facts: dict[str, Any] = field(default_factory=dict)
    failed: bool = False
    quiet: bool = False  # routine work that nobody will want to look up

    @property
    def header(self) -> str:
        return f"00-{self.trace}-{self.id}-01"


def current() -> Span | None:
    return _current.get()


def read(header: str | None) -> tuple[str, str] | None:
    """The trace and the parent span named by a ``traceparent`` header, if it is a valid one."""
    match = _HEADER.fullmatch(header or "")
    if match is None or set(match[1]) == {"0"} or set(match[2]) == {"0"}:
        return None
    return match[1], match[2]


@contextlib.contextmanager
def span(name: str, service: str, header: str | None = None, **facts: Any) -> Iterator[Span]:
    """Time a piece of work. It continues the given header, else the surrounding span, else starts a trace."""
    given, around = read(header), _current.get()
    if given:
        this = Span(name, given[0], given[1])
    elif around:
        this = Span(name, around.trace, around.id)
    else:
        this = Span(name, secrets.token_hex(16))
    this.facts.update(facts)
    token = _current.set(this)
    try:
        yield this
    except BaseException:
        this.failed = True
        raise
    finally:
        _current.reset(token)
        if not this.quiet:
            _exporter.add(service, this, time.time_ns())


def _value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": str(value)[:200]}


def _attributes(facts: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": key, "value": _value(value)} for key, value in facts.items() if value is not None]


def encode(service: str, this: Span, ended: int) -> dict[str, Any]:
    data = {
        "traceId": this.trace,
        "spanId": this.id,
        "name": this.name,
        "kind": 1,
        "startTimeUnixNano": str(this.began),
        "endTimeUnixNano": str(ended),
        "attributes": _attributes(this.facts),
        "status": {"code": 2 if this.failed else 1},
    }
    if this.parent:
        data["parentSpanId"] = this.parent
    return {"resource": {"attributes": _attributes({"service.name": service})}, "scopeSpans": [{"scope": {"name": "cloud-deploy-kit"}, "spans": [data]}]}


class _Exporter:
    def __init__(self, endpoint: str) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._waiting: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1_000)
        self._started = threading.Lock()

    def add(self, service: str, this: Span, ended: int) -> None:
        if not self._endpoint:
            return
        if self._started.acquire(blocking=False):  # taken once and kept: one sender per process
            threading.Thread(target=self._send, name="trace-export", daemon=True).start()
        with contextlib.suppress(queue.Full):
            self._waiting.put_nowait(encode(service, this, ended))

    def _send(self) -> None:
        while True:
            batch = [self._waiting.get()]
            time.sleep(0.5)
            with contextlib.suppress(queue.Empty):
                while len(batch) < 200:
                    batch.append(self._waiting.get_nowait())
            body = json.dumps({"resourceSpans": batch}).encode()
            request = urllib.request.Request(f"{self._endpoint}/v1/traces", body, {"content-type": "application/json"})  # noqa: S310 - from our own settings
            with contextlib.suppress(OSError):
                urllib.request.urlopen(request, timeout=3).close()  # noqa: S310


_exporter = _Exporter(os.environ.get("TRACE_ENDPOINT", ""))
