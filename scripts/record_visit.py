"""Record what a browser sends for one question, so that the load test can send the same:

python scripts/record_visit.py          needs a running stack; writes build/load/visit.json
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

SITE = "https://localhost:8290"
TARGET = Path(__file__).resolve().parent.parent / "build/load/visit.json"


def main() -> None:
    sent: list[bytes] = []
    files: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_context(ignore_https_errors=True).new_page()
        page.on("websocket", lambda ws: ws.on("framesent", lambda data: sent.append(data if isinstance(data, bytes) else data.encode())))
        page.on("request", lambda r: files.append(r.url.removeprefix(SITE)) if r.url.startswith(SITE) and r.method == "GET" else None)
        page.goto(SITE)
        expect(page.get_by_role("button", name="Revenue by sales channel")).to_be_visible(timeout=30_000)
        page.wait_for_timeout(1_500)
        opening = len(sent)
        page.get_by_role("button", name="Revenue by sales channel").click()
        expect(page.get_by_text("Governed answer")).to_be_visible(timeout=20_000)
        browser.close()
    clicks = [data for data in sent[opening:] if data[:1] == b"\x5a"]
    if not opening or not clicks:
        raise SystemExit("the browser sent no messages")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    text = {
        "open": [base64.b64encode(data).decode() for data in sent[:opening]],
        "ask": base64.b64encode(clicks[0]).decode(),
        "files": sorted({path for path in files if re.match(r"/(static|demo)/|/$|/_stcore/h", path)}),
    }
    TARGET.write_text(json.dumps(text, indent=1), encoding="utf-8")
    print(f"{opening} messages to open the page, {len(clicks)} to ask, {len(text['files'])} files: {TARGET}")


if __name__ == "__main__":
    main()
