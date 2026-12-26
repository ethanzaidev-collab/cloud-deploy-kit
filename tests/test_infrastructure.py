"""The settings that the infrastructure code hands to the containers are ones the containers know."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import edge.config
import gate.config

ROOT = Path(__file__).resolve().parent.parent
SITE = (ROOT / "infra/aws/site/main.tf").read_text()
CODE = {
    "app": (ROOT / "images/app/Dockerfile").read_text() + "".join(p.read_text() for p in (ROOT / ".app/askdb").glob("*.py")),
    "edge": "".join(p.read_text() for p in (ROOT / "services/edge").glob("*.py")),
    "archive": (ROOT / "services/archive/run.py").read_text(),
    "gate": "".join(p.read_text() for p in (ROOT / "services/gate").glob("*.py")),
}


def settings(container: str) -> set[str]:
    block = SITE[re.search(rf'name\s+= "{container}"\n\s+image', SITE).start() :]
    block = block[block.index("environment = {") :]
    return set(re.findall(r"^\s+([A-Z_]+)\s+=", block[: re.search(r"^\s+}$", block, re.M).start()], re.M))


@pytest.mark.parametrize("container", CODE)
def test_every_setting_is_read_by_the_container_that_gets_it(container):
    names = settings(container)
    assert names
    assert {name for name in names if name not in CODE[container]} == set()


def test_the_services_accept_the_settings_the_cloud_gives_them():
    values = {
        "EDGE_PUBLIC_ORIGIN": "https://d111111abcdef8.cloudfront.net",
        "EDGE_APP_HOST": "127.0.0.1",
        "EDGE_GATE_URL": "http://internal-kit.eu-central-1.elb.amazonaws.com:8080",
        "EDGE_CLIENT_HEADER": "X-Forwarded-For",
        "EDGE_CLIENT_HOPS": "2",
        "EDGE_TRUSTED_PROXIES": "10.20.0.128/26,10.20.0.192/26",
    }
    assert set(values) == settings("edge")
    assert edge.config.from_env(values).public_host == "d111111abcdef8.cloudfront.net"
    limits = {"GATE_DAILY_LIMIT_USD": "1", "GATE_MONTHLY_LIMIT_USD": "10"}
    values = limits | {"GATE_VISITOR_PERCENT": "20", "GATE_MODE": "auto", "GATE_MODELS": "claude-sonnet-5-6", "GATE_LEDGER_TABLE": "t", "AWS_REGION": "eu-central-1"}
    assert set(values) == settings("gate")
    assert gate.config.from_env(values).ledger == "dynamodb"


def test_log_lines_that_alarms_look_for_are_lines_the_services_write():
    monitoring = (ROOT / "infra/aws/modules/monitoring/main.tf").read_text()
    written = set(re.findall(r'log\(\s*"(\w+)"', "".join(CODE.values()) + (ROOT / "images/app/observe.py").read_text()))
    watched = set(re.findall(r'event = \\"(\w+)\\"', monitoring))
    assert len(watched) >= 7 and watched <= written, watched - written


def test_a_slow_task_is_given_two_minutes_before_it_is_replaced():
    """In the load test health checks took over three seconds. With one task, being replaced for that is the outage."""
    entrance = (ROOT / "infra/aws/modules/entrance/main.tf").read_text()
    service = (ROOT / "infra/aws/modules/service/main.tf").read_text()
    checks = re.findall(r"interval\s+= (\d+)\s+timeout\s+= (\d+).*?(?:unhealthy_threshold|retries)\s+= (\d+)", entrance + service, re.S)
    assert len(checks) == 3
    for interval, timeout, times in checks:
        assert int(interval) * int(times) >= 120 and int(timeout) >= 10
