"""The running stack, seen by a visitor's browser and by somebody poking at it.

make up && make smoke               offline: no model is connected
make up-fake && make smoke-fake     a stand-in provider, and a budget of ten cents
"""

from __future__ import annotations

import json
import os
import re
import subprocess

import httpx
import pytest
from playwright.sync_api import Page, expect, sync_playwright

SITE = "https://localhost:8290"
STACK = os.environ.get("KIT_STACK", "offline")
SHOTS = os.environ.get("KIT_SHOTS")
only_offline = pytest.mark.skipif(STACK != "offline", reason="needs make up")
only_fake = pytest.mark.skipif(STACK != "fake", reason="needs make up-fake")


def inside(container: str, code: str, *flags: str) -> subprocess.CompletedProcess[str]:
    command = ["docker", "exec", *flags, f"cloud-deploy-kit-{container}", "python", "-c", code]
    return subprocess.run(command, capture_output=True, text=True, timeout=60)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as playwright:
        running = playwright.chromium.launch(channel="chrome")
        yield running
        running.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": 1280, "height": 860})
    view = context.new_page()
    view.problems = []
    view.on("pageerror", lambda error: view.problems.append(str(error)))
    view.on("console", lambda message: view.problems.append(message.text) if "Content Security Policy" in message.text else None)
    view.goto(SITE)
    expect(view.get_by_role("heading", name="Ask Your Database")).to_be_visible(timeout=30_000)
    yield view
    context.close()


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png")


def ask(page: Page, question: str) -> None:
    box = page.get_by_placeholder("Ask about customers, orders, products or revenue")
    box.fill(question)
    box.press("Enter")


def test_a_sample_question_is_answered_with_a_chart(page):
    page.get_by_role("button", name="Show monthly revenue for 2025").click()
    expect(page.get_by_text("Governed answer: built from the official metric definitions.")).to_be_visible(timeout=20_000)
    expect(page.locator('[data-testid="stVegaLiteChart"] canvas, [data-testid="stVegaLiteChart"] svg').first).to_be_visible()
    page.wait_for_timeout(1_000)
    shot(page, f"{STACK}-answer")
    assert page.problems == []


def test_the_page_says_what_it_is_and_nothing_is_hidden_behind_the_strip(page):
    strip = page.locator("#demo-strip")
    expect(strip).to_contain_text("Personal demo on synthetic data")
    shot(page, f"{STACK}-start")
    bottom = strip.bounding_box()["height"]
    assert page.locator('[data-testid="stApp"]').bounding_box()["y"] >= bottom
    chat = page.locator('[data-testid="stChatInput"]').bounding_box()
    assert chat["y"] + chat["height"] <= 860


def test_on_a_phone_the_page_fits(browser):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": 390, "height": 780})
    view = context.new_page()
    view.goto(SITE)
    expect(view.get_by_role("heading", name="Ask Your Database")).to_be_visible(timeout=30_000)
    expect(view.locator("#demo-strip .budget")).not_to_be_empty()
    view.wait_for_timeout(500)
    shot(view, f"{STACK}-phone")
    assert view.evaluate("document.documentElement.scrollWidth") <= 390
    assert view.evaluate(
        "[...document.querySelectorAll('#demo-strip span')].every(s => s.getBoundingClientRect().right <= innerWidth && s.scrollWidth <= s.clientWidth + s.offsetWidth)"
    )
    strip, title = view.locator("#demo-strip").bounding_box(), view.locator('[data-testid="stApp"]').bounding_box()
    assert title["y"] >= strip["height"]
    chat = view.locator('[data-testid="stChatInput"]').bounding_box()
    assert chat["y"] + chat["height"] <= 780, chat
    context.close()


def test_a_visitor_cannot_open_the_audit_log(page):
    expect(page.get_by_text("Role: analyst.")).to_be_visible()
    assert page.get_by_text("Show audit log").count() == 0


@only_offline
def test_without_a_model_a_free_question_gets_an_honest_no(page):
    expect(page.locator("#demo-strip")).to_contain_text("No model connected")
    ask(page, "Who is our best supplier?")
    expect(page.get_by_text("running without a language model")).to_be_visible(timeout=20_000)
    assert page.get_by_text("API key").count() == 0


@only_fake
def test_the_budget_runs_out_and_the_demo_goes_on(page):
    """The storyboard's cost scene: paid answers, the limit, offline answers, and no further paid call."""
    ask(page, "Revenue by sales channel")
    expect(page.get_by_text("Written by the stand-in provider.")).to_be_visible(timeout=20_000)
    count = "import urllib.request;print(urllib.request.urlopen('http://fake-provider:8080/calls').read().decode())"
    for _ in range(12):
        page.get_by_role("button", name="New conversation").click()
        page.get_by_role("button", name="Revenue by sales channel").click()
        done = page.get_by_text(re.compile("Written by the stand-in provider|Offline demo mode: showing"))
        expect(done).to_be_visible(timeout=20_000)
        if page.get_by_text("Offline demo mode: showing").count():
            break
    paid = json.loads(inside("gate", count).stdout)["calls"]
    assert paid >= 2
    page.reload()
    expect(page.locator("#demo-strip")).to_contain_text("Today's model budget is used up", timeout=20_000)
    ask(page, "Who is our best supplier?")
    expect(page.get_by_text("Today's model budget for this demo is used up.")).to_be_visible(timeout=20_000)
    shot(page, "fake-budget-used")
    page.get_by_role("button", name="New conversation").click()
    page.get_by_role("button", name="Revenue by sales channel").click()
    expect(page.get_by_text("Governed answer")).to_be_visible(timeout=20_000)
    after = json.loads(inside("gate", count).stdout)["calls"]
    spent = float(
        re.search(r'gate_spent_usd\{period="day"\} (\S+)', inside("gate", "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9100').read().decode())").stdout)[1]
    )
    assert spent <= 0.10
    # Smaller calls, such as summaries, may still fit; what counts is that the provider's own
    # count times the price of each call never passes the limit.
    assert after * (3_000 * 2 + 400 * 10) / 1e6 <= 0.10


@only_fake
def test_the_budget_survives_a_restart_of_the_gate():
    read = "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/status').read().decode())"
    before = json.loads(inside("gate", read).stdout)
    subprocess.run(["docker", "restart", "cloud-deploy-kit-gate"], check=True, capture_output=True, timeout=60)
    for _ in range(50):
        again = inside("gate", read)
        if again.returncode == 0:
            break
    assert before["used_today"] > 0 and json.loads(again.stdout) == before


@pytest.mark.parametrize("path", ["/_stcore/metrics", "/_stcore/agent/openapi.json", "/metrics", "/status", "/v1/messages", "/readme"])
def test_internal_paths_are_not_served(path):
    assert httpx.get(SITE + path, verify=False).status_code == 404


def test_a_large_upload_is_refused():
    assert httpx.post(SITE + "/", content=b"x" * 200_000, verify=False).status_code in (405, 413)


@pytest.mark.parametrize("container", ["app", "edge"])
def test_only_the_gate_can_reach_the_internet(container):
    out = inside(container, "import socket; socket.create_connection(('1.1.1.1', 443), 3)")
    assert out.returncode != 0 and re.search("unreachable|timed out", out.stderr)


@pytest.mark.parametrize("container", ["app", "edge", "gate"])
def test_containers_run_without_rights_they_do_not_need(container):
    code = "import os; print(os.getuid()); open('/srv/x', 'w')"
    out = inside(container, code)
    assert out.stdout.strip() == "10001" and "Read-only file system" in out.stderr
    state = json.loads(subprocess.run(["docker", "inspect", f"cloud-deploy-kit-{container}"], capture_output=True, text=True, check=True).stdout)[0]["HostConfig"]
    assert state["ReadonlyRootfs"] and state["CapDrop"] == ["ALL"] and "no-new-privileges:true" in state["SecurityOpt"] and not state["PortBindings"]


def test_the_application_holds_no_key_and_only_the_gate_names_one():
    code = "import os; print(os.environ.get('ANTHROPIC_API_KEY'), os.environ.get('AWS_SECRET_ACCESS_KEY'))"
    assert inside("app", code).stdout.split() == ["held-by-the-gate", "None"]
    assert inside("edge", code).stdout.split() == ["None", "None"]
