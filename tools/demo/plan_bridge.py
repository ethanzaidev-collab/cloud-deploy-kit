"""Only for recording the video: answer the gate's calls on the recorder's own ChatGPT plan.

    FILM_KEY=... PYTHONPATH=.app .venv/bin/python tools/demo/plan_bridge.py ADDRESS PORT MOST_CALLS

The gate speaks the Anthropic API and nothing else. This program takes such a request, lets the
application's own sign-in code ask the plan, and answers in the same shape, with the token counts
the plan reports. It runs on the machine of the person who signed in, for that person, and stops
after MOST_CALLS. The sign-in never enters a container. A deployment needs an API key instead.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from askdb import chatgpt_plan

used = threading.local()


class CountingPlan(chatgpt_plan.ChatGPTPlanLLM):
    """The application's class returns the text only. The gate also needs to know how many tokens it took."""

    def _stream(self, body: dict[str, Any], token: str) -> str:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "text/event-stream"}
        request = urllib.request.Request(f"{self.endpoints.api}/responses", json.dumps(body).encode(), headers, method="POST")  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=50) as response:  # noqa: S310 - the application's fixed https address
                for raw in response:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data: {"):
                        continue
                    event = json.loads(line[6:])
                    if event.get("type") == "response.completed":
                        used.tokens = (event.get("response") or {}).get("usage") or {}
                        return "".join(self.pieces()) or chatgpt_plan._final_text(event)
                    if event.get("type") == "response.output_text.delta":
                        self.pieces().append(str(event.get("delta", "")))
        except urllib.error.HTTPError as err:
            raise chatgpt_plan.PlanError("the plan refused the request", f"http_{err.code}", err.code) from None
        raise chatgpt_plan.PlanError("the reply was cut off")

    def pieces(self) -> list[str]:
        if not hasattr(used, "pieces"):
            used.pieces = []
        return used.pieces


def main() -> None:
    address, port, most = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    key, plan, lock, calls = os.environ["FILM_KEY"], CountingPlan(), threading.Lock(), [0]
    print(f"model: {plan.model()}", flush=True)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            asked = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 100_000))
            if not hmac.compare_digest(self.headers.get("x-api-key") or "", key):
                return self.reply(401, {"type": "error"})
            with lock:
                calls[0] += 1
                number = calls[0]
            if number > most:
                print("the limit of calls for this recording is reached", flush=True)
                return self.reply(429, {"type": "error"})
            question = json.loads(asked)
            used.pieces, used.tokens = [], {}
            try:
                text = plan.complete(question.get("system", ""), question["messages"][-1]["content"])
            except chatgpt_plan.PlanError as err:
                print(f"call {number}: failed ({err.code or type(err).__name__})", flush=True)
                return self.reply(529, {"type": "error"})
            usage = {name: int(used.tokens.get(name) or 0) for name in ("input_tokens", "output_tokens")}
            print(f"call {number}: {usage}", flush=True)
            body = {"id": f"msg_film_{number}", "type": "message", "role": "assistant", "model": question["model"], "stop_reason": "end_turn", "stop_sequence": None}
            return self.reply(200, body | {"content": [{"type": "text", "text": text}], "usage": usage})

        def reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_: Any) -> None:
            """No request lines: they would only repeat what is printed above."""

    ThreadingHTTPServer((address, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
