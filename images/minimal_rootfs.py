"""Build a root file system that holds Python, its packages and the system libraries they load.

Run inside the build stage. The result has no shell, no package manager, no perl and no mount
tools: things that every Debian image carries, that this service never starts, and that an
attacker would like to find.

A smaller image must not hide anything from the vulnerability scanner. So for every library that
is copied, the record of the Debian package it came from is copied too, in the layout that
scanners read for images like this one (/var/lib/dpkg/status.d).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path("/rootfs")
PREFIX = Path("/usr/local")
LIB = PREFIX / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"
# Parts of the standard library that nothing here imports, and the only users of some libraries.
# (Without _uuid, the uuid module uses its own code and behaves the same.)
UNUSED = ["test", "idlelib", "tkinter", "turtledemo", "ensurepip", "sqlite3", "curses", "lib2to3", "site-packages/pip"]
UNUSED_EXTENSIONS = ["_sqlite3", "_curses", "_curses_panel", "_tkinter", "readline", "_dbm", "_gdbm", "_uuid", "_testcapi", "_testinternalcapi", "_ctypes_test"]


def run(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def copy(path: Path) -> None:
    """Copy one file to the same place, with every link on the way to it."""
    target = ROOT / path.relative_to("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        if not target.is_symlink():
            target.symlink_to(os.readlink(path))
        copy((path.parent / os.readlink(path)).absolute())
    elif not target.exists():
        shutil.copy2(path, target)


def is_elf(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with open(path, "rb") as handle:
        return handle.read(4) == b"\x7fELF"


def main(trees: list[Path]) -> None:
    for name in UNUSED:
        shutil.rmtree(LIB / name, ignore_errors=True)
    for name in UNUSED_EXTENSIONS:
        for file in (LIB / "lib-dynload").glob(f"{name}.*.so"):
            file.unlink()

    # Debian keeps /lib and /lib64 as links into /usr.
    for link in ("lib", "lib64", "bin"):
        (ROOT / "usr" / link).mkdir(parents=True, exist_ok=True)
        (ROOT / link).symlink_to(f"usr/{link}")

    shutil.copytree(LIB, ROOT / LIB.relative_to("/"), symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    for name in (f"bin/python{version}", "bin/python3", "bin/python", f"lib/libpython{version}.so.1.0"):
        copy(PREFIX / name)

    system: set[Path] = set()
    for tree in [LIB, PREFIX / "bin", PREFIX / "lib", *trees]:
        folders = {str(p.parent) for p in tree.rglob("*.so*")}
        for file in tree.rglob("*"):
            if not is_elf(file):
                continue
            found = subprocess.run(["ldd", str(file)], capture_output=True, text=True, env={**os.environ, "LD_LIBRARY_PATH": ":".join(sorted(folders))}).stdout
            for name in re.findall(r"(?:=> )?(/\S+) \(0x", found):
                path = Path(name)
                if not any(path.is_relative_to(t) for t in [PREFIX, *trees]):
                    system.add(path)
    for path in sorted(system):
        # Ask for the library where the package put it: /lib is a link to /usr/lib.
        copy(Path("/usr") / path.relative_to("/") if not path.is_relative_to("/usr") else path)

    packages = {"ca-certificates"}
    for path in (ROOT / "usr" / "lib").rglob("*.so*"):
        name = "/" + str(path.relative_to(ROOT))
        for spelling in (name, name.removeprefix("/usr")):
            owner = subprocess.run(["dpkg", "-S", spelling], capture_output=True, text=True).stdout
            if owner:
                packages.add(owner.split(":")[0])
                break
        else:
            raise SystemExit(f"no package owns {name}, so a scanner could not judge it")
    status = ROOT / "var/lib/dpkg/status.d"
    status.mkdir(parents=True)
    for package in sorted(packages):
        (status / package).write_text(run("dpkg-query", "-s", package))
        terms = Path("/usr/share/doc") / package / "copyright"
        if terms.exists():
            copy(terms)

    copy(Path("/etc/ssl/certs/ca-certificates.crt"))
    copy(Path("/etc/os-release"))
    (ROOT / "etc/passwd").write_text("root:x:0:0:root:/:/none\napp:x:10001:10001:app:/tmp:/none\n")
    (ROOT / "etc/group").write_text("root:x:0:\napp:x:10001:\n")
    (ROOT / "etc/nsswitch.conf").write_text("hosts: files dns\n")
    (ROOT / "tmp").mkdir()
    (ROOT / "tmp").chmod(0o1777)
    (ROOT / "etc/ld.so.conf").write_text("/usr/local/lib\n/usr/lib/x86_64-linux-gnu\n/usr/lib/aarch64-linux-gnu\n")
    run("ldconfig", "-r", str(ROOT))
    print("system packages:", " ".join(sorted(packages)))


if __name__ == "__main__":
    main([Path(tree) for tree in sys.argv[1:]])
