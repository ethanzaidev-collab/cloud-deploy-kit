"""Which of Streamlit's messages get through. The list of kinds is Streamlit's own, at the version the application uses."""

from __future__ import annotations

import asyncio

import pytest
import websockets
from hypothesis import given, settings
from hypothesis import strategies as st
from test_edge import rerun, stack, visit

from edge.messages import ALLOWED, KINDS, kinds, refused


def number(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def field(kind: int, wire: int = 0, body: bytes = b"\x01") -> bytes:
    return number(kind << 3 | wire) + (number(len(body)) if wire == 2 else b"") + body


def example(kind: int) -> bytes:
    return field(kind, 2, b"") if kind in (11, 16, 19) else field(kind)


def test_only_what_a_page_needs_is_let_through():
    assert {KINDS[kind] for kind in ALLOWED} == {"rerun_script", "stop_script", "app_heartbeat"}
    for kind, name in KINDS.items():
        assert refused(example(kind)) == (None if kind in ALLOWED else name)
    assert refused(field(999)) == "unknown"


@settings(max_examples=300, deadline=None)
@given(st.sets(st.integers(1, 2_000), min_size=1, max_size=6), st.randoms())
def test_a_forbidden_kind_cannot_hide_among_allowed_ones(chosen, chance):
    """The receiver keeps the last kind it finds, so every one of them counts."""
    order = [*chosen, 11]
    chance.shuffle(order)
    assert (refused(b"".join(example(kind) for kind in order)) is None) is (chosen <= ALLOWED)


@settings(max_examples=500, deadline=None)
@given(st.binary(max_size=200))
def test_garbage_is_an_answer_never_a_crash(data):
    found = kinds(data)
    assert found is None or all(kind > 0 for kind in found)
    refused(data)


@settings(max_examples=300, deadline=None)
@given(st.binary(min_size=1, max_size=100), st.data())
def test_a_message_cut_short_is_malformed(inside, data):
    whole = field(11, 2, inside)
    assert refused(whole) is None
    assert refused(whole[: data.draw(st.integers(0, len(whole) - 1))]) == "malformed"


@pytest.mark.parametrize("data", [b"", b"\x00", b"\x5b\x5c", b"\xff" * 30, field(11, 2, b"") + b"\x07", b"\x5a\xff\xff\xff\xff\x0f"])
def test_these_are_malformed(data):
    assert refused(data) == "malformed"


def test_a_visitor_cannot_empty_the_cache_or_stop_the_server():
    async def run():
        async with stack() as (inner, port), visit(port) as ws:
            for kind in sorted(set(KINDS) - ALLOWED):
                await ws.send(example(kind))
                await ws.send(rerun(b"") + example(kind))
            await ws.send(rerun(b"after"))  # an ordinary click still works in the same connection
            assert await asyncio.wait_for(ws.recv(), 3) == b"echo:" + rerun(b"after")
            assert inner.received == [rerun(b"after")]

    asyncio.run(run())


def test_refused_messages_are_counted_like_others():
    async def run():
        async with stack(message_burst=3, messages_per_second=0.1) as (inner, port), visit(port) as ws:
            for _ in range(3):
                await ws.send(example(5))
            await ws.send(rerun(b"late"))
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(ws.recv(), 0.5)
            assert inner.received == []

    asyncio.run(run())


def test_a_malformed_message_ends_the_visit():
    async def run():
        async with stack() as (inner, port), visit(port) as ws:
            await ws.send(b"\xff\xff")
            await asyncio.wait_for(ws.wait_closed(), 3)
            assert ws.close_code == 1002 and inner.received == []
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await ws.send(rerun())

    asyncio.run(run())


def test_the_numbers_are_streamlits_own():
    proto = pytest.importorskip("streamlit.proto.BackMsg_pb2", reason="checked in the image by the end-to-end tests")
    theirs = {f.number: f.name for f in proto.BackMsg.DESCRIPTOR.fields}
    assert {number: theirs.get(number) for number in KINDS} == KINDS
