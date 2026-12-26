"""Do the tests have teeth?  python scripts/mutation_check.py  (needs KIT_TEST_LEDGER; "make mutants" sets it)

Takes one protection out at a time, in a copy, and requires the test suite to fail each time.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MUTANTS = [
    (
        "the deployed ledger does not compare with the limit",
        "gate/ledger.py",
        "attribute_not_exists(spent) OR spent <= :at_most",
        "attribute_not_exists(spent) OR spent <> :at_most",
    ),
    ("the memory ledger ignores the call being reserved", "gate/ledger.py", "self._totals.get(day, 0) + amount > self._daily", "self._totals.get(day, 0) > self._daily"),
    ("a call can be settled twice", "gate/ledger.py", "attribute_exists(pk) AND attribute_not_exists(settled)", "attribute_exists(pk)"),
    (
        "a failing ledger lets calls through",
        "gate/app.py",
        '            return offline(call, "ledger_unavailable")\n        if verdict',
        "            verdict = Verdict.OK\n        if verdict",
    ),
    ("money comes back after every provider error", "gate/app.py", "if reply.status_code in NOT_BILLED:", "if True:"),
    ("the reply is left out of the reservation", "gate/pricing.py", " + max_tokens * price.output", ""),
    ("unknown request fields are accepted", "gate/request.py", "    if extra:", "    if False:"),
    ("the client library may retry", "gate/app.py", '"x-should-retry": "false"', '"x-should-retry": "true"'),
    ("the key follows a redirect", "gate/app.py", "follow_redirects=False", "follow_redirects=True"),
    ("X-Forwarded-For is believed", "edge/app.py", '"proxy_headers": False', '"proxy_headers": True'),
    ("the address header is believed from anyone", "edge/clients.py", " and any(address in network for network in trusted)", ""),
    ("a flood is not slowed", "edge/app.py", "await asyncio.sleep(wait)", "await asyncio.sleep(0)"),
    ("other sites may open a session", "edge/app.py", 'if visitor.headers.get("origin") != config.public_origin:', "if False:"),
    ("every path is forwarded", "edge/app.py", 'if not ALLOWED.fullmatch(path) or ".." in path or "." in path.split("/"):', "if False:"),
    (
        "dot-dot is not refused",
        "edge/app.py",
        'if not ALLOWED.fullmatch(path) or ".." in path or "." in path.split("/"):',
        'if not ALLOWED.fullmatch(path) or "." in path.split("/"):',
    ),
    ("a single dot is tidied away after the check", "edge/app.py", ' or "." in path.split("/"):', ":"),
    ("the switch is not part of the booking", "gate/ledger.py", '"ConditionExpression": "attribute_not_exists(paused)"', '"ConditionExpression": "attribute_not_exists(nothing)"'),
    (
        "a paused demo still forwards questions",
        "edge/app.py",
        '                        if (await budget())["mode"] == "paused":\n                            return 1001\n',
        "",
    ),
    ("page files count like questions", "edge/app.py", '(files if path.startswith(("/static/", "/demo/strip")) else requests)', "requests"),
    ("a rewritten audit log replaces the stored one", "archive/run.py", "            self._part += 1\n", ""),
    ("counters appear with their first event", "gate/app.py", "    REPLIES.labels(_outcome)\n", "    pass\n"),
    ("closed connections keep their place", "edge/app.py", "            connections.leave(key)\n", ""),
    ("any visitor may empty the shared cache", "edge/messages.py", "ALLOWED = {7, 11, 17}", "ALLOWED = {5, 7, 11, 17}"),
    ("a forbidden message hides behind an allowed one", "edge/messages.py", "bad = sorted(found - ALLOWED)", "bad = [] if found & ALLOWED else sorted(found)"),
    ("the visitor's own entry in the address header counts", "edge/clients.py", "entries[-hops]", "entries[0]"),
    ("one visitor may use the whole budget", "gate/ledger.py", "self._add(share, amount, self._each - amount, expires)", "self._add(share, amount, self._daily - amount, expires)"),
    ("a visitor's share never gets change back", "gate/ledger.py", '                self._add(call["share"]["S"], change, None),\n', ""),
    ("a made-up visitor name gets a share of its own", "gate/app.py", 'given if _VISITOR.fullmatch(given) else "unknown"', 'given or "unknown"'),
    ("a visitor may ask for the health page without end", "edge/app.py", " and not (config.client_header and config.client_header in request.headers)", ""),
    ("every call waits for a ledger that hangs", "gate/app.py", "if time.monotonic() < ledger_rests_until:", "if False:"),
    ("every message waits for a slow gate", "edge/app.py", "if age > 10 and refreshing:", "if refreshing:"),
    ("every page request reaches the application", "edge/app.py", "if age > 5 and (page_task", "if age > -1 and (page_task"),
    ("a busy application holds up the page", "edge/app.py", "if page_age() > 30 and page_task is not None:", "if page_age() > -1 and page_task is not None:"),
    ("the page grows old while nobody asks", "edge/app.py", "        fresh = asyncio.create_task(keep_page_fresh())\n        yield\n        fresh.cancel()\n", "        yield\n"),
    ("an open page uses up the allowance for questions", "edge/app.py", "(signals if is_cheap(data) else messages).delay(key)", "messages.delay(key)"),
]


def main() -> int:
    survived = 0
    with tempfile.TemporaryDirectory(dir=ROOT / ".tools" if (ROOT / ".tools").is_dir() else None) as folder:
        copy = Path(folder)
        shutil.copy(ROOT / "pyproject.toml", copy)
        for same in (".app", "deploy", "scripts", "infra", "images", "security"):
            os.symlink(ROOT / same, copy / same)
        for name, file, original, changed in [("nothing changed", "gate/app.py", "", ""), *MUTANTS]:
            for part in ("services", "tests"):
                shutil.rmtree(copy / part, ignore_errors=True)
                shutil.copytree(ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__"))
            target = copy / "services" / file
            text = target.read_text(encoding="utf-8")
            if original not in text:
                print(f"STALE     {name}: the code this mutant changes is gone, update it")
                survived += 1
                continue
            target.write_text(text.replace(original, changed, 1) if original else text, encoding="utf-8")
            command = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"]
            result = subprocess.run(command, cwd=copy, capture_output=True, text=True, timeout=300)  # noqa: S603
            if not original:
                if result.returncode:
                    print(result.stdout[-3000:])
                    raise SystemExit("the tests fail before anything was changed")
                continue
            by = next((line.split(" ")[1].split("::")[-1] for line in result.stdout.splitlines() if line.startswith("FAILED")), "")
            caught = result.returncode == 1
            survived += not caught
            print(f"{'caught  ' if caught else 'SURVIVED'}  {name}  {by}", flush=True)
    print(f"{len(MUTANTS) - survived} of {len(MUTANTS)} caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
