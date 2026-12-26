"""Record the film. It drives the real stack; the terminal in it shows the real output of real commands.

    .venv/bin/python tools/demo/record.py TAKE [--last-scene]

Needs docker, the tools from "make tools" and a ChatGPT sign-in of the application (see
plan_bridge.py). The stack is set up between the scenes, with no camera running.
"""

import asyncio
import base64
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(sys.argv[1])
LAST_SCENE_ONLY = "--last-scene" in sys.argv  # build.py can put it in the place of another take's
(OUT / "frames").mkdir(parents=True, exist_ok=True)
SITE, BOARD = "https://localhost:8290", "http://localhost:8292/d/service?kiosk&from=now-5m&to=now"
FAKE = [w for f in ("compose.yml", "compose.monitoring.yml", "compose.fake-provider.yml") for w in ("-f", f)]
FILM = ["-f", "compose.yml", "-f", "compose.monitoring.yml", "-f", "tools/demo/compose.film.yml"]
ENV = {
    **os.environ,
    "PYTHONUNBUFFERED": "1",
    "GATE_DAILY_LIMIT_USD": "1",
    "EDGE_MESSAGE_BURST": "15",
    "EDGE_MESSAGES_PER_SECOND": "0.2",
    "ARCHIVE_EVERY_S": "3",
    "APP_CPUS": "4,5",
    "FILM_KEY": secrets.token_hex(16),
    "GRYPE_DB_AUTO_UPDATE": "false",
}
BAR = 64
LOOK = f"""
#demo-caption{{position:fixed;bottom:0;left:0;right:0;height:{BAR}px;display:flex;align-items:center;justify-content:center;background:#17202A;color:#C5CDD6;
  font:400 20.5px/1.3 "Source Sans","Source Sans 3",-apple-system,"Segoe UI",Roboto,"Noto Sans",sans-serif;z-index:2000000;padding:0 32px;text-align:center;border-top:1px solid #3a4754}}
#demo-caption b{{color:#FFF;font-weight:600}}
#root{{bottom:{BAR}px !important}}
[data-testid="stAppViewContainer"] > div,[data-testid="stAppScrollToBottomContainer"],[data-testid="stMain"]{{max-height:calc(100dvh - var(--demo-strip,38px) - {BAR}px) !important}}
[data-testid="stHeader"],[data-testid="stToolbar"],[data-testid="stStatusWidget"]{{display:none !important}}
#demo-card{{position:fixed;inset:0;background:#FFF;color:#17202A;z-index:2000001;display:flex;flex-direction:column;align-items:flex-start;justify-content:center;padding:0 130px;
  font-family:"Source Sans","Source Sans 3",sans-serif;transition:opacity .5s}}
#demo-card h1{{font-family:"Source Serif","Source Serif 4",Georgia,serif;font-size:62px;letter-spacing:-.015em;margin:0 0 6px;padding:0;font-weight:600}}
#demo-card p{{font-size:24px;margin:0}} #demo-card p.lead{{color:#5B6673;margin-bottom:28px}}
#demo-card ul{{list-style:none;margin:0 0 28px;padding:0;width:100%;border-top:1px solid #D8DDE2}}
#demo-card li{{font-size:22px;padding:11px 0 11px 18px;border-bottom:1px solid #D8DDE2;border-left:3px solid #2646A6;margin:0}} #demo-card li.open{{border-left-color:#D9860F}}
#demo-card p.link{{font-weight:600;font-size:24px}} #demo-card p.small{{font-size:16.5px;line-height:1.45;color:#5B6673;margin-top:12px}}
"""
TERMINAL = f"""<!doctype html><meta charset=utf-8><title>terminal</title><style>
html,body{{margin:0;height:100%;background:#10161d}} #screen{{position:fixed;inset:0 0 {BAR}px 0;overflow:hidden;padding:26px 34px;box-sizing:border-box}}
pre{{margin:0;color:#D5DCE3;font:20px/1.5 "JetBrains Mono","DejaVu Sans Mono",monospace;white-space:pre-wrap}} .prompt{{color:#7FB2FF}} .typed{{color:#FFF}}</style>
<div id=screen><pre id=text></pre></div>"""

frames, marks, notes = [], [], []


def compose(files: list[str], *words: str) -> None:
    subprocess.run(["docker", "compose", "--env-file", "deploy/pins.env", *files, *words], cwd=ROOT, env=ENV, check=True, capture_output=True)


def spent() -> float:
    out = subprocess.run(["docker", "exec", "cloud-deploy-kit-gate", "python", "-m", "gate.tool", "show"], capture_output=True, text=True, check=True).stdout
    return float(re.search(r"today ([\d.]+)", out)[1])


async def main() -> None:
    camera = {}
    try:
        await everything(camera)
    finally:
        if bridge := camera.get("bridge"):
            bridge.terminate()


async def everything(camera: dict) -> None:
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel="chrome", headless=True, args=["--hide-scrollbars", "--force-color-profile=srgb", "--force-device-scale-factor=1.5", "--window-size=1280,807"]
        )
        context = await browser.new_context(no_viewport=True, color_scheme="light", ignore_https_errors=True, timezone_id="UTC")
        web, shell = await context.new_page(), await context.new_page()

        async def look(page) -> None:
            await page.add_style_tag(content=LOOK)
            await page.evaluate(
                "() => { if (!document.getElementById('demo-caption')) { const c = document.createElement('div'); c.id = 'demo-caption'; document.body.append(c); } }"
            )

        async def caption(page, html: str) -> None:
            await page.evaluate("(html) => { document.getElementById('demo-caption').innerHTML = '<span>' + html + '</span>'; }", html)

        async def film(page) -> None:
            """Point the camera at this page."""
            await cut()
            await page.bring_to_front()
            session = await context.new_cdp_session(page)

            async def keep(event) -> None:
                name = f"{len(frames):06d}.jpg"
                frames.append({"file": name, "t": time.time()})
                (OUT / "frames" / name).write_bytes(base64.b64decode(event["data"]))
                try:
                    await session.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
                except Exception:  # noqa: BLE001, S110 - the camera has moved on
                    pass

            session.on("Page.screencastFrame", lambda event: asyncio.ensure_future(keep(event)))
            await session.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": 2000, "maxHeight": 1200, "everyNthFrame": 1})
            camera["on"] = session
            await page.evaluate("() => { const c = document.getElementById('demo-caption'); c.style.opacity = .99; setTimeout(() => { c.style.opacity = 1; }, 60); }")

        async def cut() -> None:
            if session := camera.pop("on", None):
                await asyncio.sleep(0.25)
                await session.send("Page.stopScreencast")
                await asyncio.sleep(0.2)
                frames.append({"file": frames[-1]["file"], "t": time.time()})
                await session.detach()

        async def off_camera(work) -> None:
            """Time that is not on the film at all: the scene has changed."""
            await cut()
            began = time.time()
            await work
            marks.append({"from": began, "to": time.time(), "drop": True, "before": work.__name__})

        async def pause(seconds: float) -> None:
            await asyncio.sleep(seconds)

        async def put(text: str, kind: str = "") -> None:
            await shell.evaluate(
                "([text, kind]) => { const s = document.createElement('span'); s.className = kind; s.textContent = text; document.getElementById('text').append(s);"
                " const b = document.getElementById('screen'); b.scrollTop = b.scrollHeight; }",
                [text, kind],
            )

        async def command(line: str, shorten: bool = True):
            """Type it, run it, and show what it prints, as it prints it."""
            await put("$ ", "prompt")
            for letter in line:
                await put(letter, "typed")
                await asyncio.sleep(0.03)
            await pause(0.3)
            await put("\n")
            process = await asyncio.create_subprocess_shell(line, cwd=ROOT, env=ENV, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)

            async def show() -> None:
                last = time.time()
                async for raw in process.stdout:
                    if shorten and time.time() - last > 2.5:
                        marks.append({"from": last + 0.4, "to": time.time() - 0.2, "command": True})
                    await put(raw.decode())
                    last = time.time()
                if shorten and time.time() - last > 2.5:
                    marks.append({"from": last + 0.4, "to": time.time(), "command": True})
                await process.wait()
                await put("\n")
                notes.append({"command": line, "exit": process.returncode})

            return asyncio.ensure_future(show())

        async def clear() -> None:
            await shell.evaluate("() => { document.getElementById('text').textContent = ''; }")

        async def ask(name: str, sample: bool = True) -> str:
            before = await web.locator('[class*="st-key-answer-"]').count()
            if sample:
                await web.get_by_role("button", name=name).click()
            else:
                box = web.get_by_test_id("stChatInputTextArea")
                await box.click()
                await box.press_sequentially(name, delay=32)
                await pause(0.3)
                await box.press("Enter")
            started = time.time()
            await web.wait_for_function("(n) => document.querySelectorAll('[class*=\"st-key-answer-\"]').length > n", arg=before, timeout=90_000)
            marks.append({"from": started + 0.8, "to": time.time() - 0.3})
            if sample:
                await web.locator('[data-testid="stVegaLiteChart"] canvas, [data-testid="stVegaLiteChart"] svg').first.wait_for(timeout=30_000)
                await pause(0.6)
            # A reader would do the same: the page jumps to the end of an answer, so turn the wheel back.
            await web.mouse.move(740, 330)
            for _ in range(9):
                await web.mouse.wheel(0, -90)
                await pause(0.035)
            await pause(0.9)
            text = await web.locator('[class*="st-key-answer-"]').last.inner_text()
            notes.append({"question": name, "seconds": round(time.time() - started, 1), "answer": text[:500]})
            return text

        await shell.set_content(TERMINAL)
        await look(shell)
        if not LAST_SCENE_ONLY:
            # --- before the film: some ordinary traffic, so that the day has a history -----------------
            compose([*FAKE], "up", "-d", "--wait")
            await asyncio.sleep(12)  # Chrome drops its connections while Docker sets up networks
            subprocess.run([".venv/bin/python", "scripts/record_visit.py"], cwd=ROOT, env=ENV, check=True, capture_output=True)
            subprocess.run(
                [".venv/bin/python", "scripts/load_test.py", "--visitors", "3", "--flood", "0", "--seconds", "60", "--now"], cwd=ROOT, env=ENV, check=True, capture_output=True
            )
            await web.goto(SITE)
            await web.get_by_test_id("stChatInputTextArea").wait_for(timeout=60_000)
            await look(web)
            await web.evaluate(
                """() => { const d = document.createElement('div'); d.id = 'demo-card';
                d.innerHTML = '<h1>Cloud Deploy Kit</h1><p class="lead" style="margin:0">An AI app that only ran on a laptop, made ready for the cloud.</p>'; document.body.append(d); }"""
            )
            await web.wait_for_timeout(500)

            # --- the film -----------------------------------------------------------------------------
            await film(web)
            await pause(3.4)

            await caption(shell, "Four small images, no shell inside. <b>A serious known vulnerability stops the build</b>, unless a person has judged it.")
            await film(shell)
            await (await command("make scan"))
            await pause(1.6)
            await caption(shell, "What AWS would cost, <b>item by item, before anything is created</b>. So far it all runs on one machine, not on AWS.")
            await clear()
            await (await command("make cost"))
            await pause(5.0)

            await clear()
            await caption(shell, "Now ten visitors ask questions, and <b>one source floods the site</b>.")
            flood = await command("make flood", shorten=False)
            await web.goto(BOARD)
            await look(web)
            await web.get_by_text("Model budget used").wait_for(timeout=20_000)
            await caption(web, "The flood is turned away at the edge. <b>The others keep getting their answers.</b>")
            await pause(5.0)
            await film(web)
            await pause(14.0)
            waited = time.time()
            await flood
            marks.append({"from": waited, "to": time.time(), "command": True})
            flooded = json.loads((ROOT / "build/load/results.json").read_text())["runs"][-1]
            print(flooded)
            if flooded["flood_refused"] < 2000 or flooded["visitor_refused"] or flooded["failed"] or flooded["answered"] < 10:
                raise SystemExit("the next caption would not be true: this take is no good")
            await caption(shell, "Thousands of requests refused, and <b>not one of the ordinary visitors</b>.")
            await film(shell)
            await pause(5.5)

            async def nearly_used_up() -> None:
                """The rest of the day's traffic, one call at a time, until just one more question fits."""
                call = "import httpx; httpx.post('http://gate:8080/v1/messages', json={'model': 'claude-sonnet-5-6', 'max_tokens': %d, 'messages': [{'role': 'user', 'content': 'Question: Revenue by sales channel'}]}, headers={'x-visitor': '%010x'}, timeout=20)"
                number = 0
                while (booked := spent()) < 0.9512:
                    subprocess.run(
                        ["docker", "exec", "cloud-deploy-kit-edge", "python", "-c", call % (2048 if booked < 0.94 else 64, number // 12 + 1)], check=True, capture_output=True
                    )
                    number += 1
                print("booked before the live questions:", spent())
                compose(FILM, "up", "-d", "--wait", "gate")
                gateway = subprocess.run(
                    ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"], capture_output=True, text=True, check=True
                ).stdout.strip()
                camera["bridge"] = subprocess.Popen(
                    [".venv/bin/python", "tools/demo/plan_bridge.py", gateway, "8293", "8"],
                    cwd=ROOT,
                    env={**ENV, "PYTHONPATH": ".app"},
                    stdout=(OUT / "bridge.log").open("w"),
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                await asyncio.sleep(12)
                await web.goto(SITE)
                await web.get_by_role("button", name="Show monthly revenue for 2025").wait_for(timeout=60_000)
                await look(web)
                await caption(web, "Most of today's dollar is spent. <b>Before each call, the gate books the most it can cost.</b>")
                await web.wait_for_timeout(1500)

            await off_camera(nearly_used_up())
            await film(web)
            await pause(3.2)
            await ask("Show monthly revenue for 2025")
            await web.wait_for_function("() => document.querySelector('#demo-strip').dataset.mode === 'offline'", timeout=20_000)
            await pause(1.5)
            await caption(web, "The next call might go over the limit, <b>so it is not made</b>. The visitor gets an honest no, and when to come back.")
            await web.get_by_role("button", name="New conversation").click()
            await web.wait_for_function("() => !document.querySelector('[class*=\"st-key-answer-\"]')", timeout=30_000)
            await web.get_by_role("button", name="Revenue by sales channel").wait_for(timeout=30_000)
            await pause(0.8)
            await ask("Who is our best supplier?", sample=False)
            await pause(4.5)

            await caption(shell, "The owner has been told.")
            await clear()
            await film(shell)
            await (await command("make alerts"))
            await pause(3.0)

            async def board() -> None:
                camera["bridge"].terminate()
                await web.goto(BOARD.replace("now-5m", "now-15m"))
                await look(web)
                await web.get_by_text("Model budget used").wait_for(timeout=20_000)
                await caption(web, "The booked cost comes close to the limit. <b>It cannot cross it.</b>")
                await web.wait_for_timeout(5000)

            await off_camera(board())
            await film(web)
            await pause(3.5)
            await web.mouse.move(640, 400)
            for _ in range(9):
                await web.mouse.wheel(0, 60)
                await pause(0.05)
            said = subprocess.run(["docker", "logs", "cloud-deploy-kit-gate"], capture_output=True, text=True, check=True).stdout
            asked = [line for line in map(json.loads, said.splitlines()) if line["event"] == "answered"][-1]["trace"]  # the question a moment ago
            link = web.locator(f'a[href*="{asked}"]').first
            await link.wait_for(timeout=15_000)
            await caption(web, "Any question can be followed, <b>from the click to the model provider and back</b>.")
            await pause(1.8)
            await cut()
            await link.click()
            await web.get_by_text("model provider").first.wait_for(timeout=20_000)
            await web.wait_for_timeout(1200)
            await film(web)
            await pause(5.0)

        async def ready_for_drills() -> None:
            ENV.update(GATE_DAILY_LIMIT_USD="5", GATE_VISITOR_PERCENT="100")
            compose(FAKE, "up", "-d", "--wait")
            await asyncio.sleep(8)
            await clear()

        await off_camera(ready_for_drills())
        await caption(shell, "Now break it, and time it. First <b>the cost gate crashes</b>. Then <b>its ledger is lost</b>, and comes back from an export.")
        await film(shell)
        await (await command('python scripts/drills.py "gate crashes" "ledger is lost"'.replace("python", ".venv/bin/python")))
        await pause(4.5)

        async def last_card() -> None:
            await web.goto(SITE)
            await web.get_by_test_id("stChatInputTextArea").wait_for(timeout=60_000)
            await look(web)
            await web.evaluate(
                """() => { const d = document.createElement('div'); d.id = 'demo-card'; d.innerHTML = `<h1>Cloud Deploy Kit</h1>
                <p class="lead">What stands between a working prototype and real users.</p>
                <ul><li>A hard limit on what the model may cost, booked before each call</li>
                    <li>Floods are held back at the edge, one source at a time</li>
                    <li>Eleven failure drills, each one timed</li>
                    <li class="open">Infrastructure code for AWS, checked but not yet run there</li></ul>
                <p class="link">github.com/ethanzaidev-collab/cloud-deploy-kit</p>
                <p class="small">Recorded on one machine, on synthetic data. The question in the browser was answered by GPT-6.2 Sol through a ChatGPT plan; its tokens are
                counted at the API price of Claude Sonnet 5.6. The load test and the drills used a stand-in for the model. The machine was busy with other work. Waiting for the model and for long commands was shortened.</p>`;
                document.body.append(d); }"""
            )
            await web.wait_for_timeout(700)

        await off_camera(last_card())
        await film(web)
        await pause(6.0)
        await cut()
        await browser.close()
    (OUT / "frames.json").write_text(json.dumps({"frames": frames, "marks": marks, "notes": notes}, indent=1))
    print(len(frames), "frames,", round(frames[-1]["t"] - frames[0]["t"], 1), "s")
    for note in notes:
        print(json.dumps(note)[:420])


asyncio.run(main())
