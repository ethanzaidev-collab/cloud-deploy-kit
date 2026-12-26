"""Break the running stack in one way at a time and time how long it takes to be well again:

    make drills

A watcher asks for the page ten times a second. A visitor's browser asks a question during and
after each fault.
Only containers of this kit are touched. The results go to build/drills.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from playwright.sync_api import Browser, expect, sync_playwright
from playwright.sync_api import TimeoutError as Late

ROOT = Path(__file__).resolve().parent.parent
SITE = "https://localhost:8290"
FILES = [w for f in ("compose.yml", "compose.monitoring.yml", "compose.fake-provider.yml") for w in ("-f", f)]
ENV = {**os.environ, "ARCHIVE_EVERY_S": "3", "GATE_DAILY_LIMIT_USD": "5", "GATE_VISITOR_PERCENT": "100"}
HELPER = "cloud-deploy-kit-gate:local"


def run(*words: str, check: bool = True, **options: object) -> str:
    done = subprocess.run(words, capture_output=True, text=True, cwd=ROOT, env=ENV, **options)  # noqa: S603
    if check and done.returncode:
        raise SystemExit(f"{' '.join(words[:6])}: {done.stderr[-1000:]}")
    return done.stdout + ("" if check else done.stderr)


def compose(*words: str, extra: str | None = None, check: bool = True) -> str:
    return run("docker", "compose", "--env-file", "deploy/pins.env", *FILES, *(["-f", extra] if extra else []), *words, check=check)


def python(container: str, code: str, check: bool = True, **options: object) -> str:
    return run("docker", "exec", *(["-i"] if "input" in options else []), f"cloud-deploy-kit-{container}", "python", "-c", code, check=check, **options)


def kill(container: str) -> None:
    """End the main process as a crash would. "docker kill" would count as a wish to have it stopped.

    The helper runs as the same unprivileged user and has no rights beyond that user's own processes.
    """
    state = json.loads(run("docker", "inspect", f"cloud-deploy-kit-{container}"))[0]
    pid = state["State"]["Pid"]
    if state["Config"]["Labels"].get("com.docker.compose.project") != "cloud-deploy-kit" or pid < 2:
        raise SystemExit(f"{container} is not a running container of this kit")
    run("docker", "run", "--rm", "--pid", "host", "--user", "10001:10001", "--cap-drop", "ALL", "--network", "none", HELPER, "python", "-c", f"import os; os.kill({pid}, 9)")


PROBE = """
import http.client, itertools, json, threading, time
def ask(path, headers):
    try:
        c = http.client.HTTPConnection("edge", 8000, timeout=1)
        c.request("GET", path, headers=headers)
        return c.getresponse().status == 200
    except OSError:
        return False
def watch(what, path, address):
    for n in itertools.count():
        at = time.monotonic()
        fine = ask(path, {"X-Client-Address": f"198.18.{n // 250 % 250}.{n % 250 + 1}"} if address else {})
        print(json.dumps([time.monotonic(), what, fine]) + chr(10), end="", flush=True)
        time.sleep(max(0, 0.1 - (time.monotonic() - at)))
threading.Thread(target=watch, args=("page", "/", True), daemon=True).start()
watch("ready", "/readyz", False)
"""


class Watch:
    """Asks ten times a second, from where the load balancer stands, for the page and for readiness.

    The page can come from the edge's short memory while the application is away. Readiness cannot.
    An answer that takes longer than a second counts as none.
    """

    def __init__(self) -> None:
        name = "cloud-deploy-kit-probe"
        run("docker", "rm", "-f", name, check=False)
        self.seen: list[tuple[float, str, bool]] = []
        command = ["docker", "run", "--rm", "--name", name, "--network", "cloud-deploy-kit-front", "--cap-drop", "ALL", "--read-only", HELPER, "python", "-c", PROBE]
        self._process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)  # noqa: S603
        threading.Thread(target=self._read, daemon=True).start()
        until(lambda: {what for _, what, fine in list(self.seen) if fine} == {"page", "ready"})

    def _read(self) -> None:
        for line in self._process.stdout or ():
            self.seen.append(tuple(json.loads(line)))

    def stop(self) -> None:
        run("docker", "rm", "-f", "cloud-deploy-kit-probe", check=False)
        self._process.wait()

    def gap(self, since: float, wanted: str) -> float:
        """Seconds from the fault to the first good answer after the last bad one; 0 if there was no bad one."""
        after = [(at, fine) for at, what, fine in list(self.seen) if at >= since and what == wanted]
        bad = [at for at, fine in after if not fine]
        if not bad:
            return 0.0
        good = [at for at, fine in after if fine and at > bad[-1]]
        return round(good[0] - since, 1) if good else float("inf")

    def gaps(self, since: float) -> dict[str, float]:
        time.sleep(1)
        return {"page_gone_s": self.gap(since, "page"), "not_ready_s": self.gap(since, "ready")}


def until(check: Callable[[], object], seconds: float = 90) -> float:
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        try:
            if check():
                return round(time.monotonic() - began, 1)
        except (httpx.HTTPError, OSError, ValueError, SystemExit):
            pass
        time.sleep(0.1)
    raise SystemExit("the stack did not recover in time")


def page_ok() -> bool:
    return httpx.get(SITE, verify=False, timeout=5).status_code == 200  # noqa: S501 - a certificate made by the local proxy


def healthy(container: str) -> bool:
    return json.loads(run("docker", "inspect", f"cloud-deploy-kit-{container}"))[0]["State"]["Health"]["Status"] == "healthy"


def question(browser: Browser, wait_s: int = 70) -> tuple[str, float]:
    """Ask something the offline stand-in and the provider stand-in answer differently, and say what the visitor saw."""
    context = browser.new_context(ignore_https_errors=True)
    try:
        page = context.new_page()
        if (page.goto(SITE) or page).status != 200:  # type: ignore[union-attr]
            return "no page", 0.0
        button = page.get_by_role("button", name="Revenue by sales channel")
        expect(button).to_be_visible(timeout=20_000)
        began = time.monotonic()
        button.click()
        reply = page.locator('[class*="st-key-answer-"]')
        expect(reply).to_be_visible(timeout=wait_s * 1000)
        page.wait_for_timeout(300)
        seconds, text = round(time.monotonic() - began, 1), reply.inner_text()
        if "Written by the stand-in provider" in text:
            return "answered with the model", seconds
        if "Governed answer" in text:
            return "answered offline", seconds
        return f'the visitor reads "{text.strip().splitlines()[0]}"', seconds
    except (Late, AssertionError):
        return "no answer", 0.0
    finally:
        context.close()


def mode() -> str:
    return httpx.get(f"{SITE}/demo/status", verify=False, timeout=5).json()["mode"]  # noqa: S501


def spent() -> str:
    return run("docker", "exec", "cloud-deploy-kit-gate", "python", "-m", "gate.tool", "show")


def events(container: str, since: str) -> list[str]:
    lines = run("docker", "logs", "--since", since, f"cloud-deploy-kit-{container}", check=False).splitlines()
    return [json.loads(line)["event"] for line in lines if line.startswith("{")]


DRILLS: list[tuple[str, str, Callable[[Browser, Watch], dict[str, object]]]] = []


def drill(name: str, expected: str) -> Callable:
    return lambda function: DRILLS.append((name, expected, function)) or function


def crash(container: str) -> Callable[[Browser, Watch], dict[str, object]]:
    def go(browser: Browser, site: Watch) -> dict[str, object]:
        at = time.monotonic()
        kill(container)
        time.sleep(1)
        until(lambda: healthy(container))
        time.sleep(1.5)
        return {"actual": f"a new visitor is then {question(browser)[0]}", **site.gaps(at)}

    return go


drill("The application crashes", "a new container within seconds; open conversations are lost")(crash("app"))
drill("The edge crashes", "the page is gone until the container is back")(crash("edge"))


@drill("The gate crashes", "the page stays; a question fails until the gate is back")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    before, at = spent(), time.monotonic()
    kill("gate")
    back = until(lambda: "ok" in python("edge", "import urllib.request as u; print(u.urlopen('http://gate:8080/healthz', timeout=1).read())"))
    until(lambda: healthy("gate"))
    kept = spent() == before
    return {"actual": f"{question(browser)[0]}; the ledger {'kept' if kept else 'LOST'} its total", **site.gaps(at), "service_back_s": back}


@drill("The ledger hangs", "no paid call; visitors get offline answers; back to the model by itself")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    calls = "import urllib.request as u; print(u.urlopen('http://fake-provider:8080/calls').read().decode())"
    before, at = python("gate", calls), time.monotonic()
    run("docker", "pause", "cloud-deploy-kit-ledger")
    try:
        time.sleep(4)
        during, took = question(browser)
        paid = python("gate", calls) != before
    finally:
        run("docker", "unpause", "cloud-deploy-kit-ledger")
    back = until(lambda: mode() == "live")
    return {
        "actual": f"during: {during} after {took} s, {'A PAID CALL' if paid else 'no paid call'}; after: {question(browser)[0]}",
        **site.gaps(at), "service_back_s": back,
    }  # fmt: skip


@drill("The model provider is gone", "the page stays; the visitor sees an error, not a broken page; the money comes back")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    before, at = spent(), time.monotonic()
    run("docker", "stop", "-t", "1", "cloud-deploy-kit-fake-provider")
    try:
        during, took = question(browser)
        same = spent() == before
    finally:
        run("docker", "start", "cloud-deploy-kit-fake-provider")
    back = until(lambda: python("gate", "import urllib.request as u; print(u.urlopen('http://fake-provider:8080/healthz', timeout=1).status)").strip() == "200")
    return {
        "actual": f"during: {during} after {took} s; booked {'nothing' if same else 'MONEY'}; after: {question(browser)[0]}",
        **site.gaps(at), "service_back_s": back,
    }  # fmt: skip


@drill("The model key was withdrawn", "the visitor sees an error; nothing is booked; an alarm says so; a new key ends it")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    compose("up", "-d", "--wait", "gate", extra="compose.withdrawn-key.yml")
    at, before = time.monotonic(), spent()
    during = [question(browser)[0] for _ in range(4)]
    same = spent() == before
    alerts = "import urllib.request as u; print(u.urlopen('http://alert-sink:8080/alerts').read().decode())"
    until(lambda: "ModelNotAnswering" in python("gate", alerts), 120)
    alarm = round(time.monotonic() - at, 1)
    began = time.monotonic()
    compose("up", "-d", "--wait", "gate")
    back = round(time.monotonic() - began, 1)
    return {
        "actual": f"during: {during[-1]}; booked {'nothing' if same else 'MONEY'}; alarm {alarm} s after the first question; after: {question(browser)[0]}",
        **site.gaps(at), "service_back_s": back,
    }  # fmt: skip


@drill("The disk with the audit log is full", "no answer without a record: the application refuses; it answers again once there is room")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    compose("up", "-d", "--wait", "app", "archive", extra="compose.small-disk.yml")
    try:
        first = question(browser)[0]
        at = time.monotonic()
        python("app", "f = open('/var/audit/filler', 'wb', 0)\ntry:\n  while f.write(bytes(4096)): pass\nexcept OSError as e: print(e)")
        # The log's last page may have room for a few more entries.
        number, during = 0, "answered"
        while during.startswith("answered") and number < 15:
            number, during = number + 1, question(browser)[0]
        python("app", "import os; os.remove('/var/audit/filler')")
        began = time.monotonic()
        after, back = question(browser)[0], round(time.monotonic() - began, 1)
        chain = run("docker", "exec", "cloud-deploy-kit-app", "python", "-m", "askdb.audit", "/var/audit/audit.jsonl", check=False).strip()
        gone = site.gaps(at)
    finally:
        compose("up", "-d", "--wait", "app", "archive")
        run("docker", "volume", "rm", "cloud-deploy-kit-small-audit", check=False)
    return {"actual": f"before: {first}; at question {number}: {during}; after: {after}; {chain}", **gone, "service_back_s": back}


@drill("The ledger is lost and restored from an export", "the same totals as before")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    tool = ("docker", "exec", "-i", "cloud-deploy-kit-gate", "python", "-m", "gate.tool")
    before, saved = spent(), run(*tool, "export")
    at = time.monotonic()
    run("docker", "restart", "-t", "1", "cloud-deploy-kit-ledger")  # it keeps everything in memory
    run("docker", "start", "-a", "cloud-deploy-kit-ledger-table")
    empty = spent()
    run(*tool, "restore", input=saved)
    took, after = round(time.monotonic() - at, 1), spent()
    same = "the same totals" if after == before else f"DIFFERENT totals: {before} {after}"
    lost = "it was empty" if empty != before else "IT WAS NOT EMPTY"
    until(lambda: mode() == "live")
    return {"actual": f"{lost}, then {same}, {saved.count(chr(10))} rows; {question(browser)[0]}", **site.gaps(at), "service_back_s": took}


@drill("The site's containers and their disk are lost", "a new, empty audit log; everything stored until then is in the archive, unbroken")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    question(browser)
    entries = int(python("app", "print(open('/var/audit/audit.jsonl').read().count(chr(10)))"))
    time.sleep(4)  # one round of the archive, which is every three seconds here and every minute by default
    at = time.monotonic()
    kill("app")
    compose("rm", "-s", "-f", "app", "archive")
    run("docker", "volume", "rm", "cloud-deploy-kit-audit")
    compose("up", "-d", "--wait", "app", "archive", "proxy")
    back = round(time.monotonic() - at, 1)
    time.sleep(1)
    gone = site.gaps(at)
    began = time.monotonic()
    newest = "import pathlib; print(max(pathlib.Path('/srv/bucket').rglob('*.jsonl'), key=lambda p: p.stat().st_mtime).read_text(), end='')"
    copy = python("archive", newest)
    python("app", "import sys; open('/tmp/copy', 'w').write(sys.stdin.read())", input=copy)
    verdict = run("docker", "exec", "cloud-deploy-kit-app", "python", "-m", "askdb.audit", "/tmp/copy", check=False).strip()  # noqa: S108
    checked = round(time.monotonic() - began, 1)
    return {
        "actual": f"{copy.count(chr(10))} of {entries} entries in the archive, {verdict} in {checked} s; {question(browser)[0]}",
        **gone, "service_back_s": back,
    }  # fmt: skip


@drill("A release that does not start", "it is reported as failed, and going back brings the page back")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    at = time.monotonic()
    command = ["docker", "compose", "--env-file", "deploy/pins.env", *FILES, "-f", "compose.bad-release.yml", "up", "-d", "--wait", "app"]
    failed = subprocess.run(command, capture_output=True, cwd=ROOT, env=ENV).returncode != 0  # noqa: S603
    noticed = round(time.monotonic() - at, 1)
    began = time.monotonic()
    compose("up", "-d", "--wait", "app")
    back = round(time.monotonic() - began, 1)
    until(page_ok)
    told = f"reported as failed after {noticed} s" if failed else "NOT NOTICED"
    return {"actual": f"{told}; after going back: {question(browser)[0]}", **site.gaps(at), "service_back_s": back}


@drill("A cold start of the whole stack", "from nothing to a page that answers, images already built")
def _(browser: Browser, site: Watch) -> dict[str, object]:
    site.stop()
    compose("down", "-v", "--timeout", "5")
    at = time.monotonic()
    compose("up", "-d", "--wait")
    took = round(time.monotonic() - at, 1)
    return {"actual": question(browser)[0], "service_back_s": took}


def say(result: dict[str, object]) -> None:
    """What was seen and how long it took."""
    away, back = result.get("not_ready_s"), result.get("service_back_s")
    figures = [f"site not ready for {away} s" if away else "" if away is None else "site ready all the time", f"repaired in {back} s" if back is not None else ""]
    print(f"  seen:     {result['actual']}\n  measured: {', '.join(f for f in figures if f)}\n", flush=True)


def main() -> None:
    wanted = sys.argv[1:]
    results = []
    compose("up", "-d", "--wait")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        for name, expected, function in DRILLS:
            if wanted and not any(word in name for word in wanted):
                continue
            until(lambda: page_ok() and mode() == "live")
            print(f"{name}\n  expected: {expected}", flush=True)
            site = Watch()
            try:
                result = function(browser, site)
            finally:
                site.stop()
            results.append({"drill": name, "expected": expected, **result})
            say(results[-1])
        browser.close()
    (ROOT / "build").mkdir(exist_ok=True)
    if not wanted:
        (ROOT / "build/drills.json").write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
