"""Stands in for the mailbox or chat channel that alerts would go to. It only remembers them."""

from __future__ import annotations

from datetime import UTC, datetime

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

received: list[dict] = []


async def alerts(request: Request) -> JSONResponse:
    if request.method == "POST":
        for alert in (await request.json()).get("alerts", []):
            received.append(
                {"at": datetime.now(UTC).strftime("%H:%M:%S"), "name": alert["labels"]["alertname"], "status": alert["status"], "summary": alert["annotations"].get("summary")}
            )
            print(received[-1], flush=True)
    return JSONResponse(received)


app = Starlette(routes=[Route("/alerts", alerts, methods=["GET", "POST"])])

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="warning")  # noqa: S104
