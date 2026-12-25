"""scripts/cloud.sh with pretend aws and tofu commands that only write down how they were called."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE_AWS = """#!/bin/sh
printf '%s\\n' "aws $*" >> "$CALLS"
case "$*" in
  *"--query Account"*) echo 111122223333 ;;
  *"--query Arn"*) echo arn:aws:iam::111122223333:user/operator ;;
  *put-secret-value*) cat > "$CALLS.secret" ;;
esac
"""
FAKE_TOFU = """#!/bin/sh
printf '%s\\n' "tofu $(basename "$PWD") $*" >> "$CALLS"
case "$*" in "output -raw "*) echo "the-$3" ;; esac
"""
SETTINGS = "AWS_REGION=eu-central-1\nEXPECTED_ACCOUNT=111122223333\nALERT_EMAIL=a@demo.example\nGITHUB_OWNER_ID=1\nGITHUB_REPOSITORY_ID=2\n"


@pytest.fixture
def run(tmp_path):
    for folder in ("scripts", "infra/aws/bootstrap", "infra/aws/site", "deploy", "bin"):
        (tmp_path / folder).mkdir(parents=True)
    shutil.copy(ROOT / "scripts/cloud.sh", tmp_path / "scripts")
    (tmp_path / "deploy/cloud.env").write_text(SETTINGS)
    (tmp_path / "infra/aws/site/.first-image").write_text("abc")
    for name, text in {"aws": FAKE_AWS, "tofu": FAKE_TOFU}.items():
        (tmp_path / "bin" / name).write_text(text)
        (tmp_path / "bin" / name).chmod(0o755)
    calls = tmp_path / "calls"

    def go(*words: str, answer: str = "", settings: str | None = None) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        if settings is not None:
            (tmp_path / "deploy/cloud.env").write_text(settings)
        calls.write_text("")
        env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "CALLS": str(calls), "TF_VAR_state_passphrase": "x" * 20, "HOME": str(tmp_path)}
        result = subprocess.run(["sh", str(tmp_path / "scripts/cloud.sh"), *words], input=answer, capture_output=True, text=True, env=env, timeout=20)
        return result, calls.read_text().splitlines()

    go.folder = tmp_path
    return go


def changes(calls: list[str]) -> list[str]:
    return [c for c in calls if any(word in c for word in (" apply", " destroy", "put-item", "delete-item", "put-secret", "docker"))]


@pytest.mark.parametrize("step", ["bootstrap", "site", "destroy", "pause", "resume", "key"])
def test_the_wrong_account_stops_every_step(run, step):
    result, calls = run(step, answer="yes\n", settings=SETTINGS.replace("111122223333", "999999999999"))
    assert result.returncode != 0 and "expects 999999999999" in result.stderr
    assert changes(calls) == []


@pytest.mark.parametrize("missing", ["EXPECTED_ACCOUNT", "ALERT_EMAIL", "GITHUB_REPOSITORY_ID"])
def test_missing_settings_stop_it_before_the_first_call(run, missing):
    result, calls = run("site", settings="\n".join(line for line in SETTINGS.splitlines() if not line.startswith(missing)))
    assert result.returncode != 0 and missing in result.stderr and calls == []


@pytest.mark.parametrize("answer", ["", "\n", "y\n", "YES\n", "no\n"])
@pytest.mark.parametrize("step", ["bootstrap", "site", "destroy"])
def test_only_the_word_yes_goes_on(run, step, answer):
    result, calls = run(step, answer=answer)
    assert result.returncode != 0 and changes(calls) == []
    assert any(" plan " in c for c in calls)  # it did show what it would do


def test_the_plan_that_was_shown_is_the_one_that_is_applied(run):
    _, calls = run("site", answer="yes\n")
    assert "tofu site plan -input=false -out=.plan" in calls and "tofu site apply -input=false .plan" in calls


def test_pausing_writes_the_row_the_gate_looks_for(run):
    result, calls = run("pause", 'someone "floods" it\\')
    assert result.returncode == 0
    (put,) = changes(calls)
    item = json.loads(put.split("--item ")[1])
    assert item == {"pk": {"S": "control#site"}, "paused": {"BOOL": True}, "note": {"S": "someone floods it"}}
    _, calls = run("resume")
    (delete,) = changes(calls)
    assert json.loads(delete.split("--key ")[1]) == {"pk": {"S": "control#site"}}


def test_the_model_key_is_on_no_command_line_and_on_no_screen(run):
    result, calls = run("key", answer="sk-made-up\n")
    assert (run.folder / "calls.secret").read_text() == "sk-made-up"
    assert "sk-made-up" not in result.stdout + result.stderr + "".join(calls)


def test_help_needs_no_account(run):
    result, calls = run("help")
    assert result.returncode == 0 and "destroy" in result.stdout and "set -eu" not in result.stdout and calls == []
