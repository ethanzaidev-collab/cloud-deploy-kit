"""Which requests may be paid for.

The gate rebuilds the request from the few fields it understands instead of passing the original
on. Everything that costs extra or that the byte count does not bound (tools, images, documents,
caching, streaming, priority or regional processing) is refused because it is not on the list.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .config import Config

FIELDS = {"model", "max_tokens", "system", "messages", "temperature", "stream"}
MAX_MESSAGES = 20


class Refused(ValueError):
    pass


@dataclass(frozen=True)
class Call:
    model: str
    max_tokens: int
    system: str
    messages: tuple[tuple[str, str], ...]
    temperature: float | None = None

    @property
    def user(self) -> str:
        return self.messages[-1][1]

    def body(self) -> bytes:
        data: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": role, "content": text} for role, text in self.messages],
        }
        if self.system:
            data["system"] = self.system
        if self.temperature is not None:
            data["temperature"] = self.temperature
        # Not escaped to ASCII, so that the byte count is that of the text itself.
        return json.dumps(data, ensure_ascii=False).encode("utf-8")


def _text(value: Any, where: str) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, list) and value:
        for block in value:
            if not isinstance(block, dict) or set(block) != {"type", "text"} or block["type"] != "text" or not isinstance(block["text"], str):
                raise Refused(f"{where} may only hold plain text")
        text = "\n".join(block["text"] for block in value)
    else:
        raise Refused(f"{where} may only hold plain text")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as err:
        raise Refused(f"{where} is not valid text") from err
    return text


def parse(raw: bytes, config: Config) -> Call:
    if len(raw) > config.max_body:
        raise Refused("the request is too large")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as err:
        raise Refused("the request is not JSON") from err
    if not isinstance(data, dict):
        raise Refused("the request is not a JSON object")
    extra = sorted(str(name)[:40] for name in set(data) - FIELDS)
    if extra:
        raise Refused(f"not supported by this gate: {', '.join(extra[:5])}")
    model, max_tokens = data.get("model"), data.get("max_tokens")
    if not isinstance(model, str) or model not in config.models:
        raise Refused("this model is not enabled")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= config.max_output_tokens:
        raise Refused(f"max_tokens must be between 1 and {config.max_output_tokens}")
    if data.get("stream") not in (None, False):
        raise Refused("streaming is not supported")
    temperature = data.get("temperature")
    if temperature is not None and (isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not 0 <= temperature <= 1):
        raise Refused("temperature must be between 0 and 1")
    messages = data.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise Refused(f"messages must be a list of 1 to {MAX_MESSAGES}")
    turns = []
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"} or message["role"] not in ("user", "assistant"):
            raise Refused("a message has a role (user or assistant) and content")
        turns.append((message["role"], _text(message["content"], "a message")))
    system = _text(data["system"], "system") if data.get("system") is not None else ""
    call = Call(model, max_tokens, system, tuple(turns), None if temperature is None else float(temperature))
    if len(call.body()) > config.max_body:
        raise Refused("the request is too large")
    return call
