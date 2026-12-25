"""Release new images to the two running services, and know how it ended.

    python deploy/release.py --tag <commit>       release the images with this tag
    python deploy/release.py --keep-images        restart with the current images and the newest settings

The gate goes first and the site second. ECS starts the new task beside the old one, moves
visitors over when it is healthy, and goes back by itself when it is not. This program only asks
for that, watches, and reports how long it took. If the site fails after the gate has succeeded,
the gate is taken back too, so the two are always from the same release.

Running it twice with the same tag changes nothing the second time.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# What describe_task_definition returns beside the fields that register_task_definition accepts.
READ_ONLY = {"taskDefinitionArn", "revision", "status", "requiresAttributes", "compatibilities", "registeredAt", "registeredBy", "deregisteredAt", "deleteRequestedAt"}


class ReleaseFailed(RuntimeError):
    pass


@dataclass
class Outcome:
    service: str
    changed: bool
    seconds: float
    before: str


class Releaser:
    def __init__(
        self,
        ecs: Any,
        cluster: str,
        registry: str | None,
        tag: str | None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout_s: float = 1_200,
        say: Callable[[str], None] = print,
    ) -> None:
        self._ecs, self._cluster, self._registry, self._tag = ecs, cluster, registry, tag
        self._clock, self._sleep, self._timeout, self._say = clock, sleep, timeout_s, say

    def _service(self, name: str) -> dict[str, Any]:
        found = self._ecs.describe_services(cluster=self._cluster, services=[name])["services"]
        if not found or found[0]["status"] != "ACTIVE":
            raise ReleaseFailed(f"{name}: no such service")
        return found[0]

    def _definition(self, name: str) -> dict[str, Any]:
        return self._ecs.describe_task_definition(taskDefinition=name)["taskDefinition"]

    def _wanted(self, name: str, running: dict[str, Any]) -> dict[str, Any]:
        """The newest settings (from the infrastructure code) with the images of this release."""
        newest = {key: value for key, value in self._definition(name).items() if key not in READ_ONLY}
        now = {c["name"]: c["image"] for c in running["containerDefinitions"]}
        containers = []
        for container in newest["containerDefinitions"]:
            image = now.get(container["name"], container["image"])
            release = self._release_of(running)
            if self._tag:
                image, release = f"{self._registry}/{self._cluster}/{container['name']}:{self._tag}", self._tag
            settings = [e for e in container.get("environment", []) if e["name"] != "RELEASE"]
            containers.append(container | {"image": image, "environment": sorted([*settings, {"name": "RELEASE", "value": release}], key=lambda e: e["name"])})
        return newest | {"containerDefinitions": containers}

    @staticmethod
    def _release_of(definition: dict[str, Any]) -> str:
        for container in definition["containerDefinitions"]:
            for entry in container.get("environment", []):
                if entry["name"] == "RELEASE":
                    return entry["value"]
        return "first"

    def release(self, name: str) -> Outcome:
        began = self._clock()
        service = self._service(name)
        if any(d["rolloutState"] == "IN_PROGRESS" for d in service["deployments"]):
            raise ReleaseFailed(f"{name}: another release is still running")
        before = service["taskDefinition"]
        running = self._definition(before)
        wanted = self._wanted(name, running)
        if wanted == {key: value for key, value in running.items() if key not in READ_ONLY}:
            self._say(f"{name}: this is what is running already, nothing to do")
            return Outcome(name, False, 0.0, before)
        arn = self._ecs.register_task_definition(**wanted)["taskDefinition"]["taskDefinitionArn"]
        self._switch(name, arn)
        took = self._clock() - began
        self._say(f"{name}: released in {took:.0f} s")
        return Outcome(name, True, took, before)

    def _switch(self, name: str, arn: str) -> None:
        began = self._clock()
        self._ecs.update_service(cluster=self._cluster, service=name, taskDefinition=arn)
        failed_at: float | None = None
        while self._clock() - began < self._timeout:
            deployments = self._service(name)["deployments"]
            ours = next((d for d in deployments if d["taskDefinition"] == arn), None)
            primary = next((d for d in deployments if d["status"] == "PRIMARY"), None)
            if ours is not None and ours["status"] == "PRIMARY" and ours["rolloutState"] == "COMPLETED":
                return
            if failed_at is None and (ours is None or ours["rolloutState"] == "FAILED" or primary is not ours):
                failed_at = self._clock()
                reason = (ours or {}).get("rolloutStateReason", "ECS took it back")
                self._say(f"{name}: did not become healthy after {failed_at - began:.0f} s ({reason}); going back")
            if failed_at is not None and primary is not None and primary is not ours and primary["rolloutState"] == "COMPLETED":
                total = self._clock() - began
                raise ReleaseFailed(f"{name}: rolled back. Failure noticed after {failed_at - began:.0f} s, old version confirmed after {total:.0f} s")
            self._sleep(5)
        raise ReleaseFailed(f"{name}: no result after {self._timeout:.0f} s; look at the service in the console")

    def back(self, done: Outcome) -> None:
        if done.changed:
            self._say(f"{done.service}: going back to the version before")
            self._switch(done.service, done.before)

    def release_all(self, names: list[str], check: Callable[[], None]) -> list[Outcome]:
        done: list[Outcome] = []
        try:
            for name in names:
                done.append(self.release(name))
            if any(outcome.changed for outcome in done):
                check()
        except ReleaseFailed:
            for outcome in reversed(done):
                self.back(outcome)
            raise
        return done


def site_check(url: str, tag: str | None, sleep: Callable[[float], None] = time.sleep) -> None:
    """Ask the public address, as a visitor would."""
    problem = "no answer"
    for _ in range(12):
        try:
            with urllib.request.urlopen(f"{url}/healthz", timeout=10) as reply:  # noqa: S310 - our own https address
                release = json.load(reply).get("release")
            with urllib.request.urlopen(url, timeout=10) as page:  # noqa: S310
                text = page.read().decode()
            if tag and release != tag:
                problem = f"the site still reports release {release}"
            elif "/demo/strip.js" not in text:
                problem = "the start page is not the expected one"
            else:
                return
        except (OSError, ValueError) as err:
            problem = str(err)
        sleep(5)
    raise ReleaseFailed(f"the public address does not work: {problem}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--tag")
    what.add_argument("--keep-images", action="store_true")
    parser.add_argument("--project", default="cloud-deploy-kit")
    parser.add_argument("--registry", default=os.environ.get("REGISTRY"))
    parser.add_argument("--url", default=os.environ.get("SITE_URL"))
    options = parser.parse_args()
    if options.tag and not options.registry:
        parser.error("--registry (or REGISTRY) is needed with --tag")
    if not (options.url or "").startswith("https://"):
        parser.error("--url (or SITE_URL) must be the https address of the site")
    import boto3

    releaser = Releaser(boto3.client("ecs", region_name=os.environ.get("AWS_REGION", "eu-central-1")), options.project, options.registry, options.tag)
    try:
        releaser.release_all([f"{options.project}-gate", f"{options.project}-web"], lambda: site_check(options.url.rstrip("/"), options.tag))
    except ReleaseFailed as err:
        print(f"RELEASE FAILED: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
