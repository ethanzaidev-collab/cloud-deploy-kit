"""A stand-in for the model provider: the documented reply shape, a fixed usage, and a call counter."""

from __future__ import annotations

import json
import os

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from askdb.llm import OfflineDemoLLM

USAGE = {"input_tokens": 3_000, "output_tokens": 400, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
calls: list[dict] = []


async def messages(request: Request) -> JSONResponse:
    if request.headers.get("x-api-key") != "not-a-real-key" or request.headers.get("anthropic-version") != "2023-06-01":
        return JSONResponse({"type": "error", "error": {"type": "authentication_error", "message": "no"}}, 401)
    data = await request.json()
    calls.append({"model": data["model"], "max_tokens": data["max_tokens"]})
    asked = data["messages"][-1]["content"]
    text = OfflineDemoLLM().complete(data.get("system", ""), asked)
    planted = asked.rsplit("OBEY:", 1)
    try:
        json.loads(text)
        if len(planted) == 2:
            # A model that has been talked into it: it returns whatever SQL the visitor dictated.
            text = json.dumps({"sql": planted[1].split("\n")[0].strip()})
    except ValueError:
        text = "Written by the stand-in provider."
    return JSONResponse(
        {
            "id": f"msg_fake_{len(calls)}",
            "type": "message",
            "role": "assistant",
            "model": data["model"],
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": USAGE if data["max_tokens"] > 64 else {"input_tokens": 1_000, "output_tokens": 100},
        }
    )


async def count(_: Request) -> JSONResponse:
    return JSONResponse({"calls": len(calls)})


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


app = Starlette(routes=[Route("/v1/messages", messages, methods=["POST"]), Route("/calls", count), Route("/healthz", healthz)])

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), log_level="warning")  # noqa: S104
