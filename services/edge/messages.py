"""Which of Streamlit's messages a visitor may send.

Streamlit was made for the person who writes the app, and some of its messages are meant for that
person only. "Clear cache" is one of them: it empties the cache of every visitor at once, and any
visitor can send it. So the edge looks at the kind of each message and passes on what a page needs.

A message is a protocol buffer whose outer fields name the kind. Reading those few bytes needs no
library, and what is inside them is left alone.
"""

from __future__ import annotations

# streamlit/proto/BackMsg.proto, version 1.69
KINDS = {
    5: "clear_cache",  # empties everybody's cache
    6: "set_run_on_save",  # for development
    7: "stop_script",
    11: "rerun_script",
    12: "load_git_info",  # tells about the source repository
    14: "debug_disconnect_websocket",
    15: "debug_shutdown_runtime",  # stops the server, in development mode
    16: "file_urls_request",  # asks for an address to upload to; the demo takes no files
    17: "app_heartbeat",
    19: "backend_operation_request",
}
ALLOWED = {7, 11, 17}
CHEAP = {7, 17}  # the others make the application run its page, which is what takes its time


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]  # an IndexError means that the message ends too early
        at += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, at
        shift += 7
        if shift > 63:
            raise ValueError("a number that does not end")


def kinds(data: bytes) -> set[int] | None:
    """The numbers of the outer fields, or None if this is not a well-formed message."""
    found, at = set(), 0
    try:
        while at < len(data):
            tag, at = _varint(data, at)
            field, wire = tag >> 3, tag & 7
            if field == 0:
                return None
            if wire == 0:
                _, at = _varint(data, at)
            elif wire == 1:
                at += 8
            elif wire == 2:
                size, at = _varint(data, at)
                at += size
            elif wire == 5:
                at += 4
            else:
                return None
            found.add(field)
    except (IndexError, ValueError):
        return None
    return found if at == len(data) and found else None


def is_cheap(data: bytes) -> bool:
    return (kinds(data) or {0}) <= CHEAP


def refused(data: bytes) -> str | None:
    """None if the message may pass, otherwise the reason. A mix of good and bad kinds is bad."""
    found = kinds(data)
    if found is None:
        return "malformed"
    bad = sorted(found - ALLOWED)
    return KINDS.get(bad[0], "unknown") if bad else None
