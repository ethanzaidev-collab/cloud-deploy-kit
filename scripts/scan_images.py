"""Refuse images with serious known vulnerabilities, and write down what is inside them.

    python scripts/scan_images.py [tag]      (needs grype and syft; "make tools" fetches both)

A high or critical finding fails the build unless security/accepted.json lists it with a reason.
An accepted finding fails again when a fix exists, when its review date has passed, or when it
appears in another package. "No fix available" alone is not a reason: somebody has to have looked.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
IMAGES = ["app", "edge", "archive", "gate"]
SERIOUS = {"High", "Critical"}


def judge(matches: Iterable[dict[str, Any]], accepted: list[dict[str, Any]], today: date) -> tuple[list[str], set[str]]:
    """What is wrong with one image, and which acceptances it used."""
    known = {entry["id"]: entry for entry in accepted}
    problems, used = [], set()
    for match in matches:
        finding, package = match["vulnerability"], match["artifact"]["name"]
        if finding["severity"] not in SERIOUS:
            continue
        where = f"{finding['id']} ({finding['severity']}) in {package} {match['artifact']['version']}"
        entry = known.get(finding["id"])
        fixes = finding.get("fix", {}).get("versions") or []
        if entry is None or package not in entry["packages"]:
            problems.append(f"{where}: {'fixed in ' + ', '.join(fixes) if fixes else 'not fixed yet, and nobody has judged it'}")
        elif fixes:
            problems.append(f"{where}: accepted earlier, but there is a fix now: {', '.join(fixes)}")
        elif date.fromisoformat(entry["review_by"]) < today:
            problems.append(f"{where}: accepted until {entry['review_by']}, look at it again")
        else:
            used.add(finding["id"])
    return sorted(set(problems)), used


def tool(*command: str) -> str:
    path = f"{ROOT / '.tools/bin'}{os.pathsep}{os.environ['PATH']}"
    result = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "PATH": path})  # noqa: S603
    if result.returncode:
        raise SystemExit(f"{command[0]} failed:\n{result.stderr[-2000:]}")
    return result.stdout


def main(tag: str) -> int:
    accepted = json.loads((ROOT / "security/accepted.json").read_text(encoding="utf-8"))
    out = ROOT / "build/images"
    out.mkdir(parents=True, exist_ok=True)
    failed, used = False, set()

    def look_into(name: str) -> tuple[str, str]:
        image = f"docker:cloud-deploy-kit-{name}:{tag}"
        return tool("syft", "-q", image, "-o", "spdx-json"), tool("grype", "-q", image, "-o", "json")

    with ThreadPoolExecutor() as pool:
        reports = pool.map(look_into, IMAGES)
    for name, (contents, report) in zip(IMAGES, reports, strict=True):
        image = f"cloud-deploy-kit-{name}:{tag}"
        (out / f"{name}.spdx.json").write_text(contents, encoding="utf-8")
        (out / f"{name}.vulnerabilities.json").write_text(report, encoding="utf-8")
        matches = json.loads(report)["matches"]
        problems, accepted_here = judge(matches, accepted, datetime.now(UTC).date())
        used |= accepted_here
        packages = len(json.loads((out / f"{name}.spdx.json").read_text(encoding="utf-8"))["packages"])
        print(f"{image}: {packages} packages, {len(matches)} findings, {len(accepted_here)} accepted, {len(problems)} to act on")
        for problem in problems:
            print(f"  {problem}")
        failed = failed or bool(problems)
    for entry in accepted:
        if entry["id"] not in used:
            print(f"note: {entry['id']} is accepted but no longer found; remove it from security/accepted.json")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "local"))
