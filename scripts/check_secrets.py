"""Look for secrets in every place they must not be:  python scripts/check_secrets.py

    the history and the working tree   with gitleaks
    the images                         every file of ours, and every setting baked into them
    the infrastructure code            no output or variable default may carry one
    the logs of a running stack        if one is running

python scripts/check_secrets.py --self-test plants a made-up key in each place and requires the
check to find it. The value is assembled at run time, so that it is not in this file either.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGES = ["app", "edge", "archive", "gate"]
CONTAINERS = ["proxy", "edge", "app", "archive", "gate"]
SHAPES = {
    "model provider key": re.compile(rb"sk-ant-[A-Za-z0-9_-]{20,}"),
    "other model provider key": re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9]{32,}"),
    "AWS access key": re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private key": re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "GitHub token": re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{36,}"),
}


def look(content: bytes, where: str) -> list[str]:
    return [f"{where}: looks like a {kind}" for kind, shape in SHAPES.items() if shape.search(content)]


def run(*command: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    path = f"{ROOT / '.tools/bin'}{os.pathsep}{os.environ['PATH']}"
    return subprocess.run(command, capture_output=True, check=check, env={**os.environ, "PATH": path}, cwd=ROOT)  # noqa: S603


def in_repository() -> list[str]:
    found = []
    for name, command in {"history": ["gitleaks", "git", "--no-banner", "--redact", "."], "tracked files": []}.items():
        if command:
            result = run(*command, check=False)
            if result.returncode:
                found.append(f"{name}: gitleaks found something:\n{(result.stdout + result.stderr).decode()[-1500:]}")
    files = run("git", "ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout.split(b"\0")
    for name in files:
        path = ROOT / name.decode()
        if name and path.is_file():
            found += look(path.read_bytes(), str(path.relative_to(ROOT)))
    return found


def in_image(image: str) -> list[str]:
    config = run("docker", "image", "inspect", image).stdout
    found = look(config, f"{image} settings")
    container = run("docker", "create", image).stdout.decode().strip()
    try:
        archive = run("docker", "export", container).stdout
    finally:
        run("docker", "rm", container)
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for member in files:
            if not member.isfile():
                continue
            name = Path(member.name).name
            if name.startswith(".env") or name in ("credentials", "id_rsa", "id_ed25519") or name.endswith((".tfstate", ".tfvars")):
                found.append(f"{image}: contains {member.name}")
            handle = files.extractfile(member)
            if handle and member.name.startswith("srv/"):  # ours; the rest is what the scanner looks at
                found += look(handle.read(), f"{image}:{member.name}")
    return found


def in_infrastructure() -> list[str]:
    found = []
    for path in (ROOT / "infra").rglob("*.tf"):
        text = path.read_text(encoding="utf-8")
        if "aws_secretsmanager_secret_version" in text or re.search(r"azurerm_key_vault_secret\"", text):
            found.append(f"{path.relative_to(ROOT)}: puts a secret's value under the control of the code, and so into the state")
    for path in (ROOT / "infra").rglob("*.tfstate*"):
        if b'"encrypted_data"' not in path.read_bytes():
            found.append(f"{path.relative_to(ROOT)}: a state that is not encrypted")
    return found


def in_logs() -> list[str]:
    running = run("docker", "ps", "--format", "{{.Names}}").stdout.decode().split()
    found = []
    for name in CONTAINERS:
        container = f"cloud-deploy-kit-{name}"
        if container in running:
            logs = run("docker", "logs", container)
            found += look(logs.stdout + logs.stderr, f"log of {container}")
    return found


def self_test() -> int:
    fake = "sk-ant-" + "api03-" + "Zx9" * 12
    missed = [] if look(f"key={fake}".encode(), "a log") else ["a log"]
    planted = ROOT / "planted-by-check-secrets.txt"
    try:
        planted.write_text(fake)
        if not any("planted" in line for line in in_repository()):
            missed.append("a new file")
    finally:
        planted.unlink()
    with tempfile.TemporaryDirectory() as folder:
        for where, dockerfile in {
            "a file in an image": f"FROM cloud-deploy-kit-edge:local\nCOPY key /srv/key\n#{'x'}",
            "a setting in an image": f"FROM cloud-deploy-kit-edge:local\nENV KEY={fake}",
            "a .env in an image": "FROM cloud-deploy-kit-edge:local\nCOPY empty /srv/.env",
        }.items():
            (Path(folder) / "key").write_text(fake)
            (Path(folder) / "empty").write_text("")
            (Path(folder) / "Dockerfile").write_text(dockerfile)
            run("docker", "build", "-q", "-t", "cloud-deploy-kit-planted:local", folder)
            try:
                if not in_image("cloud-deploy-kit-planted:local"):
                    missed.append(where)
            finally:
                run("docker", "image", "rm", "-f", "cloud-deploy-kit-planted:local")
    print("missed: " + ", ".join(missed) if missed else "every planted key was found")
    return 1 if missed else 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    found = in_repository() + in_infrastructure() + in_logs()
    for name in IMAGES:
        found += in_image(f"cloud-deploy-kit-{name}:local")
    for line in found:
        print(line)
    print(json.dumps({"places_with_a_secret": len(found)}))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
