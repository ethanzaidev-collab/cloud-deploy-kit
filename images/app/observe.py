"""Start the application with a trace around each question, without changing its code.

The application at the pinned commit has no request ids. This wrapper replaces two of its
functions with versions that do the same and also time the work, name the trace in the call to
the model, and write one log line. The line says how a question went, never what was asked.

The end-to-end test follows one question through all three logs. If a new pinned commit moves
either function, that test finds out, not a visitor.
"""

from __future__ import annotations

import functools
import os
import sys
import time
from typing import Any

from common.logs import log
from common.trace import current, span


def install(on_question: Any = lambda outcome, seconds: None) -> None:
    from askdb import agent, llm

    ask, create_client = agent.ask, llm.AnthropicLLM.__init__

    @functools.wraps(ask)
    def traced_ask(*args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        with span("question", "app", session=_from_edge("X-Session")) as this:
            answer = ask(*args, **kwargs)
            if answer.clarification:
                outcome = "asked"
            elif answer.answered:
                outcome = answer.source or "answered"
            else:
                outcome = "failed" if answer.error else "declined"
            seconds = time.monotonic() - started
            this.facts.update(outcome=outcome, attempts=answer.attempts)
            this.failed = outcome == "failed"
            level = "error" if outcome == "failed" else "info"
            # The error's type only: its text can repeat what the visitor typed.
            problem = (answer.error or "").split(":")[0][:60] or None
            log("question", service="app", level=level, session=_from_edge("X-Session"), outcome=outcome, attempts=answer.attempts, ms=round(1000 * seconds), problem=problem)
        on_question(outcome, seconds)
        return answer

    @functools.wraps(create_client)
    def traced_client(self: Any, *args: Any, **kwargs: Any) -> None:
        create_client(self, *args, **kwargs)
        messages = self.client.messages
        create = messages.create

        def create_with_trace(**request: Any) -> Any:
            around = current()
            if around is not None:
                names = {"traceparent": around.header, "X-Visitor": _from_edge("X-Visitor") or "unknown"}
                request["extra_headers"] = {**(request.get("extra_headers") or {}), **names}
            return create(**request)

        messages.create = create_with_trace

    agent.ask, llm.AnthropicLLM.__init__ = traced_ask, traced_client


def _from_edge(header: str) -> str | None:
    """What the edge said about this visit: X-Session names it, X-Visitor stands for its source."""
    try:
        import streamlit

        return streamlit.context.headers.get(header)
    except Exception:  # no session, such as in a test
        return None


def main() -> None:
    from prometheus_client import Histogram, start_http_server

    seconds = Histogram("app_question_seconds", "From question to answer", ["outcome"], buckets=(0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120))
    install(lambda outcome, took: seconds.labels(outcome).observe(took))
    start_http_server(int(os.environ.get("APP_METRICS_PORT", "9101")))

    from streamlit.web.cli import main as streamlit

    sys.argv = ["streamlit", "run", *sys.argv[1:]]
    streamlit()


if __name__ == "__main__":
    main()
