"""The HTTP side of the gate: one paid route, a health check and a budget status for the edge."""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import Counter, Gauge, start_http_server

from common.logs import log

from .config import Config, from_env
from .ledger import DynamoLedger, Ledger, LedgerUnavailable, MemoryLedger, Verdict, dynamo_client
from .offline import as_message, offline_text
from .pricing import NANO, PRICES, actual_cost, worst_case
from .request import Refused, parse

REPLIES = Counter("gate_replies_total", "Replies by outcome", ["outcome"])
COST = Counter("gate_cost_usd_total", "Cost of finished paid calls as booked")
SPENT = Gauge("gate_spent_usd", "Booked in the current period, calls in flight included", ["period"])
LIMIT = Gauge("gate_limit_usd", "The configured limit", ["period"])
LEDGER_ERRORS = Counter("gate_ledger_errors_total", "Ledger operations that failed", ["operation"])
OVER_RESERVATION = Counter("gate_over_reservation_total", "Calls that cost more than was set aside; must stay at zero")

# The provider refused these before doing any work. After any other failure the call may have been
# billed, so its reservation stays booked.
NOT_BILLED = {400, 401, 403, 404, 413, 422, 429, 529}
_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")


def _error(status: int, kind: str, message: str) -> JSONResponse:
    body = {"type": "error", "error": {"type": kind, "message": message}}
    # Retries are decided here, not by the client library: each one would be another paid call.
    return JSONResponse(body, status, headers={"x-should-retry": "false"})


def make_ledger(config: Config) -> Ledger:
    if config.ledger == "memory":
        return MemoryLedger(config.daily_limit, config.monthly_limit)
    return DynamoLedger(dynamo_client(config.ledger_endpoint, config.region), config.table, config.daily_limit, config.monthly_limit)


def create_app(
    config: Config,
    ledger: Ledger | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    book = ledger or make_ledger(config)
    upstream = httpx.AsyncClient(
        base_url=config.upstream,
        timeout=httpx.Timeout(config.timeout_s, connect=5.0),
        transport=transport,
        follow_redirects=False,  # a redirect would carry the key to another host
        trust_env=False,
    )
    LIMIT.labels("day").set(config.daily_limit / NANO)
    LIMIT.labels("month").set(config.monthly_limit / NANO)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        log("started", service="gate", offline=config.offline, models=sorted(config.models))
        yield
        await upstream.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def offline(call: Any, reason: str, request_id: str) -> JSONResponse:
        REPLIES.labels(f"offline_{reason}").inc()
        log("answered_offline", service="gate", request_id=request_id, reason=reason)
        return JSONResponse(as_message(offline_text(call.system, call.user, reason), call.model), headers={"x-gate-mode": "offline"})

    async def settle(call_id: str, actual: int, request_id: str) -> None:
        try:
            await asyncio.to_thread(book.settle, call_id, actual)
        except LedgerUnavailable as err:
            LEDGER_ERRORS.labels("settle").inc()
            log("settle_failed", service="gate", level="error", request_id=request_id, error=str(err), kept="reservation")

    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        given = request.headers.get("x-request-id", "")
        request_id = given if _ID.fullmatch(given) else uuid.uuid4().hex
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > config.max_body:
                REPLIES.labels("refused").inc()
                return _error(413, "request_too_large", "the request is too large")
        try:
            call = parse(bytes(raw), config)
        except Refused as err:
            REPLIES.labels("refused").inc()
            log("refused", service="gate", level="warning", request_id=request_id, problem=str(err))
            return _error(400, "invalid_request_error", str(err))
        if config.offline:
            return offline(call, "no_key", request_id)

        price, body = PRICES[call.model], call.body()
        reserved, call_id = worst_case(price, len(body), call.max_tokens), uuid.uuid4().hex
        try:
            verdict = await asyncio.to_thread(book.reserve, call_id, reserved, clock())
        except LedgerUnavailable as err:
            LEDGER_ERRORS.labels("reserve").inc()
            log("reserve_failed", service="gate", level="error", request_id=request_id, error=str(err))
            return offline(call, "ledger_unavailable", request_id)
        if verdict is not Verdict.OK:
            return offline(call, verdict.value, request_id)

        # From here on the money is booked. Nothing below may give it back unless it is certain
        # that the call was not billed or what it cost.
        headers = {"x-api-key": config.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        try:
            reply = await upstream.post("/v1/messages", content=body, headers=headers)
        except httpx.ConnectError:
            await settle(call_id, 0, request_id)  # the request never left
            REPLIES.labels("upstream_error").inc()
            log("upstream_unreachable", service="gate", level="error", request_id=request_id)
            return _error(502, "api_error", "the model provider could not be reached")
        except httpx.HTTPError as err:
            REPLIES.labels("upstream_error").inc()
            log("upstream_failed", service="gate", level="error", request_id=request_id, error=type(err).__name__, kept="reservation")
            return _error(502, "api_error", "the model provider did not answer")
        if reply.status_code != 200:
            if reply.status_code in NOT_BILLED:
                await settle(call_id, 0, request_id)
            REPLIES.labels("upstream_error").inc()
            # The provider's message stays in here: it can name the account.
            log("upstream_refused", service="gate", level="error", request_id=request_id, status=reply.status_code)
            return _error(502, "api_error", "the model provider refused the request")
        try:
            message = reply.json()
        except ValueError:
            message = None
        cost = actual_cost(price, message.get("usage") if isinstance(message, dict) else None)
        if cost is None:
            log("usage_missing", service="gate", level="error", request_id=request_id, kept="reservation")
            cost = reserved
        else:
            if cost > reserved:
                OVER_RESERVATION.inc()
                log("over_reservation", service="gate", level="error", request_id=request_id, reserved=reserved, cost=cost)
            await settle(call_id, cost, request_id)
        COST.inc(cost / NANO)
        if not isinstance(message, dict):
            REPLIES.labels("upstream_error").inc()
            return _error(502, "api_error", "the model provider sent an unreadable reply")
        REPLIES.labels("paid").inc()
        log("answered", service="gate", request_id=request_id, model=call.model, cost_usd=cost / NANO, reserved_usd=reserved / NANO)
        return Response(json.dumps(message), media_type="application/json", headers={"x-gate-mode": "live"})

    # What a typical question sets aside. With less than this left, the next question goes offline.
    typical = max(worst_case(PRICES[m], 10_000, config.max_output_tokens) for m in config.models)

    @app.get("/status")
    async def status() -> dict[str, Any]:
        if config.offline:
            return {"mode": "offline", "reason": "no_key", "used_today": None}
        try:
            spent = await asyncio.to_thread(book.spent, clock())
        except LedgerUnavailable:
            LEDGER_ERRORS.labels("read").inc()
            return {"mode": "offline", "reason": "ledger_unavailable", "used_today": None}
        SPENT.labels("day").set(spent.day / NANO)
        SPENT.labels("month").set(spent.month / NANO)
        reason = None
        if spent.day + typical > config.daily_limit:
            reason = Verdict.DAY.value
        elif spent.month + typical > config.monthly_limit:
            reason = Verdict.MONTH.value
        used = min(1.0, spent.day / config.daily_limit) if config.daily_limit else 1.0
        return {"mode": "offline" if reason else "live", "reason": reason, "used_today": round(used, 3)}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}  # an unreachable ledger or provider means offline answers, not a dead service

    return app


def main() -> None:
    import uvicorn

    start_http_server(int(os.environ.get("GATE_METRICS_PORT", "9100")))
    uvicorn.run(create_app(from_env()), host="0.0.0.0", port=8080, access_log=False, log_level="warning", server_header=False)  # noqa: S104


if __name__ == "__main__":
    main()
