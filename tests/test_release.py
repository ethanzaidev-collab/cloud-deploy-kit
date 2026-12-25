"""The release program against a small model of ECS: a rolling release that completes, or fails and is undone."""

from __future__ import annotations

import copy

import pytest
from release import ReleaseFailed, Releaser

WEB, GATE = "kit-web", "kit-gate"


class FakeEcs:
    """Each look at a service moves its release on by one step."""

    def __init__(self) -> None:
        self.definitions: dict[str, list[dict]] = {}
        self.services: dict[str, dict] = {}
        self.broken: set[str] = set()  # image tags that never become healthy
        self.updates: list[tuple[str, str]] = []
        for name, containers in ((WEB, ["app", "edge"]), (GATE, ["gate"])):
            self.definitions[name] = []
            environment = [{"name": "LIMIT", "value": "1"}]
            arn = self._register(name, [{"name": c, "image": f"reg/kit/{c}:old", "environment": environment} for c in containers])
            self.services[name] = {"status": "ACTIVE", "taskDefinition": arn, "deployments": [self._deployment(arn, "PRIMARY", "COMPLETED")]}

    @staticmethod
    def _deployment(arn: str, status: str, state: str) -> dict:
        return {"taskDefinition": arn, "status": status, "rolloutState": state, "rolloutStateReason": "", "steps": 0}

    def _register(self, family: str, containers: list[dict]) -> str:
        revision = len(self.definitions[family]) + 1
        arn = f"arn:td/{family}:{revision}"
        self.definitions[family].append({"family": family, "containerDefinitions": copy.deepcopy(containers), "taskDefinitionArn": arn, "revision": revision, "status": "ACTIVE"})
        return arn

    def _find(self, name: str) -> dict:
        family = name.removeprefix("arn:td/").split(":")[0]
        return next((d for d in self.definitions[family] if d["taskDefinitionArn"] == name), self.definitions[family][-1])

    def describe_task_definition(self, taskDefinition: str) -> dict:
        return {"taskDefinition": copy.deepcopy(self._find(taskDefinition))}

    def register_task_definition(self, **wanted) -> dict:
        assert "revision" not in wanted and "taskDefinitionArn" not in wanted
        return {"taskDefinition": {"taskDefinitionArn": self._register(wanted["family"], wanted["containerDefinitions"])}}

    def update_service(self, cluster: str, service: str, taskDefinition: str) -> None:
        self.updates.append((service, taskDefinition))
        s = self.services[service]
        old = s["deployments"][0] | {"status": "ACTIVE"}
        s["deployments"] = [self._deployment(taskDefinition, "PRIMARY", "IN_PROGRESS"), old]
        s["taskDefinition"] = taskDefinition

    def describe_services(self, cluster: str, services: list[str]) -> dict:
        s = self.services.get(services[0])
        if s is None:
            return {"services": []}
        first = s["deployments"][0]
        if first["rolloutState"] == "IN_PROGRESS":
            first["steps"] += 1
            images = [c["image"] for c in self._find(first["taskDefinition"])["containerDefinitions"]]
            bad = any(image.endswith(f":{tag}") for image in images for tag in self.broken)
            if first["steps"] == 3 and bad:
                old = s["deployments"][1]
                first.update(status="ACTIVE", rolloutState="FAILED", rolloutStateReason="tasks failed health checks")
                s["deployments"] = [self._deployment(old["taskDefinition"], "PRIMARY", "IN_PROGRESS"), first]
                s["taskDefinition"] = old["taskDefinition"]
            elif first["steps"] == 3:
                s["deployments"] = [first | {"rolloutState": "COMPLETED"}]
        return {"services": [copy.deepcopy(s)]}

    def running(self, name: str) -> dict[str, str]:
        return {c["name"]: c["image"].rsplit(":", 1)[1] for c in self._find(self.services[name]["taskDefinition"])["containerDefinitions"]}


@pytest.fixture
def ecs() -> FakeEcs:
    return FakeEcs()


def releaser(ecs: FakeEcs, tag: str | None, said: list[str] | None = None) -> Releaser:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    return Releaser(ecs, "kit", "reg", tag, lambda: now[0], sleep, 600, (said if said is not None else []).append)


def test_a_release_updates_the_gate_and_then_the_site(ecs):
    done = releaser(ecs, "new").release_all([GATE, WEB], lambda: None)
    assert [o.changed for o in done] == [True, True] and [s for s, _ in ecs.updates] == [GATE, WEB]
    assert ecs.running(WEB) == {"app": "new", "edge": "new"} and ecs.running(GATE) == {"gate": "new"}


def test_the_same_release_twice_changes_things_once(ecs):
    releaser(ecs, "new").release_all([GATE, WEB], lambda: None)
    before = len(ecs.updates), {n: len(d) for n, d in ecs.definitions.items()}
    done = releaser(ecs, "new").release_all([GATE, WEB], pytest.fail)
    assert [o.changed for o in done] == [False, False]
    assert (len(ecs.updates), {n: len(d) for n, d in ecs.definitions.items()}) == before


def test_a_release_that_never_gets_healthy_is_undone_in_both_services(ecs):
    """The gate's new image works and the site's does not."""
    look = ecs.describe_services

    def describe(cluster: str, services: list[str]) -> dict:
        ecs.broken = {"bad"} if services == [WEB] else set()
        return look(cluster, services)

    ecs.describe_services = describe
    said: list[str] = []
    with pytest.raises(ReleaseFailed, match="kit-web: rolled back. Failure noticed after"):
        releaser(ecs, "bad", said).release_all([GATE, WEB], pytest.fail)
    assert ecs.running(WEB) == {"app": "old", "edge": "old"} and ecs.running(GATE) == {"gate": "old"}
    assert any("tasks failed health checks" in line for line in said)


def test_a_bad_gate_never_reaches_the_site(ecs):
    ecs.broken = {"bad"}
    with pytest.raises(ReleaseFailed, match="kit-gate: rolled back"):
        releaser(ecs, "bad").release_all([GATE, WEB], pytest.fail)
    assert ecs.running(GATE) == {"gate": "old"} and WEB not in [s for s, _ in ecs.updates]


def test_a_site_that_is_healthy_inside_but_not_outside_is_undone(ecs):
    def check() -> None:
        raise ReleaseFailed("the public address does not work")

    with pytest.raises(ReleaseFailed, match="public address"):
        releaser(ecs, "new").release_all([GATE, WEB], check)
    assert ecs.running(WEB) == {"app": "old", "edge": "old"} and ecs.running(GATE) == {"gate": "old"}


def test_new_settings_go_out_with_the_images_that_are_running(ecs):
    releaser(ecs, "new").release_all([GATE, WEB], lambda: None)
    newest = copy.deepcopy(ecs.definitions[GATE][0]["containerDefinitions"])
    newest[0]["environment"] = [{"name": "LIMIT", "value": "5"}]  # the infrastructure code knows the settings, but only the first images
    ecs._register(GATE, newest)
    done = releaser(ecs, None).release_all([GATE, WEB], lambda: None)
    assert [o.changed for o in done] == [True, False]
    assert ecs.running(GATE) == {"gate": "new"}
    assert {"name": "LIMIT", "value": "5"} in ecs._find(ecs.services[GATE]["taskDefinition"])["containerDefinitions"][0]["environment"]


def test_two_releases_do_not_run_into_each_other(ecs):
    ecs.update_service("kit", GATE, ecs.services[GATE]["taskDefinition"])
    with pytest.raises(ReleaseFailed, match="another release"):
        releaser(ecs, "new").release_all([GATE, WEB], lambda: None)
    assert ecs.running(GATE) == {"gate": "old"}


def test_a_release_without_an_end_is_reported(ecs):
    ecs.describe_services = lambda cluster, services: {"services": [copy.deepcopy(ecs.services[services[0]])]}
    with pytest.raises(ReleaseFailed, match="no result after 600 s"):
        releaser(ecs, "new").release_all([GATE, WEB], lambda: None)
