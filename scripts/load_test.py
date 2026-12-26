"""Load the running stack and print what visitors would have seen:

    make load                      brings the stack up at the size it has on AWS, then runs this
    python scripts/load_test.py --visitors 5 10 20 --seconds 60

k6 takes the place of the load balancer: it runs on the same private network and gives each
visitor an address. So TLS and the internet are not in these times, and neither is the model: the
stand-in provider answers at once.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
K6 = "grafana/k6@sha256:3d8e5c7f1d53ec59408c2ffbd9943602a0985ffcbd4a2430ec00f3ffca89796e"
WATCHED = ("app", "edge", "gate")
QUIET, DISTURBED = 3.0, 8.0  # processors at work on the whole machine, before a run and at its busiest moment


def docker(*words: str, **options: object) -> str:
    return subprocess.run(["docker", *words], capture_output=True, text=True, check=True, **options).stdout  # noqa: S603, S607


def busy_ticks() -> int:
    user, nice, system, _idle, _wait, irq, softirq, steal = map(int, Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9])
    return user + nice + system + irq + softirq + steal


def busy_processors(seconds: float = 2.0) -> float:
    """How many processors of this machine are working, whoever for."""
    before = busy_ticks()
    time.sleep(seconds)
    return (busy_ticks() - before) / os.sysconf("SC_CLK_TCK") / seconds


class Usage(threading.Thread):
    """The most memory and the average processor use of each container while the test runs, and how busy the machine was."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.stop, self.cpu, self.memory = threading.Event(), {n: [] for n in WATCHED}, {n: 0.0 for n in WATCHED}
        self.machine = 0.0

    def run(self) -> None:
        while not self.stop.is_set():
            self.machine = max(self.machine, busy_processors())
            lines = docker("stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}} {{.MemUsage}}", *(f"cloud-deploy-kit-{n}" for n in WATCHED))
            for line in lines.splitlines():
                name, cpu, memory = line.split(" ")[:3]
                name = name.removeprefix("cloud-deploy-kit-")
                number, unit = re.fullmatch(r"([\d.]+)(\w+)", memory).groups()  # type: ignore[union-attr]
                self.cpu[name].append(float(cpu.rstrip("%")))
                self.memory[name] = max(self.memory[name], float(number) * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024}[unit])


def run(visitors: int, seconds: int, flood: bool) -> dict[str, object]:
    usage = Usage()
    usage.start()
    settings = {"SITE": "http://edge:8000", "ORIGIN": "https://localhost:8290", "VISITORS": visitors, "SECONDS": seconds, "FLOOD": int(flood)}
    out = docker(
        "run", "--rm", "--name", "cloud-deploy-kit-k6", "--network", "cloud-deploy-kit-front", "--read-only", "--cap-drop", "ALL", "--user", str(os.getuid()),
        "-v", f"{ROOT}/tests/load/visitors.js:/load/visitors.js:ro", "-v", f"{ROOT}/build/load/visit.json:/load/visit.json:ro",
        *(word for name, value in settings.items() for word in ("-e", f"{name}={value}")),
        K6, "run", "--quiet", "--no-usage-report", "/load/visitors.js",
    )  # fmt: skip
    usage.stop.set()
    usage.join()
    found = json.loads(out[out.index("{") :])
    trend = lambda name: {"median": round(found[name]["med"]), "p95": round(found[name]["p(95)"])} if name in found else None  # noqa: E731
    count = lambda name: int(found.get(name, {}).get("count", 0))  # noqa: E731
    return {
        "visitors": visitors, "seconds": seconds, "flood": flood, "busiest_moment": round(usage.machine, 1),
        "page_ms": trend("page_ms"), "ready_ms": trend("ready_ms"), "answer_ms": trend("answer_ms"),
        "answered": count("answered"), "failed": count("failed"), "turned_away": count("turned_away"), "visitor_refused": count("visitor_refused"),
        "flood_requests": count("flood_requests"), "flood_refused": count("flood_refused"), "flood_messages": count("flood_messages"),
        "cpu_percent": {n: round(sum(v) / max(len(v), 1)) for n, v in usage.cpu.items()}, "memory_mib": {n: round(v) for n, v in usage.memory.items()},
    }  # fmt: skip


def main() -> None:
    options = argparse.ArgumentParser()
    options.add_argument("--visitors", type=int, nargs="*", default=[2, 5, 10, 20, 60])
    options.add_argument("--seconds", type=int, default=60)
    options.add_argument("--flood", type=int, default=10, help="ordinary visitors during the flood; 0 leaves it out")
    options.add_argument("--now", action="store_true", help="for a demonstration: do not wait until nothing else runs on this machine")
    chosen = options.parse_args()
    processor = re.search(r"model name\s*: (.*)", Path("/proc/cpuinfo").read_text())
    limits = json.loads(docker("inspect", *(f"cloud-deploy-kit-{n}" for n in WATCHED)))
    size = {n: {"cpus": c["HostConfig"]["NanoCpus"] / 1e9 or None, "memory_mib": c["HostConfig"]["Memory"] // 2**20} for n, c in zip(WATCHED, limits, strict=True)}
    report = {"at": time.strftime("%Y-%m-%d"), "machine": processor[1] if processor else platform.processor(), "limits": size, "runs": []}
    print(f"{report['machine']}; processors: " + (", ".join(f"{n} {v['cpus']}" for n, v in size.items() if v["cpus"]) or "not limited"))
    print("median / 95%         page (ms)     ready (s)    answer (s)   answered  failed  turned away", flush=True)
    for visitors, flood in [*((n, False) for n in chosen.visitors), *([(chosen.flood, True)] if chosen.flood else [])]:
        for _ in range(20):
            # Other work on the same machine makes the application wait, and would be measured with it.
            while not chosen.now and busy_processors(5) > QUIET:
                time.sleep(20)
            one = run(visitors, chosen.seconds, flood)
            if chosen.now or one["busiest_moment"] <= DISTURBED:  # type: ignore[operator]
                break
            print(f"(disturbed: {one['busiest_moment']} of {os.cpu_count()} processors were busy; again)", flush=True)
        else:
            raise SystemExit("this machine is too busy to measure anything")
        report["runs"].append(one)  # type: ignore[attr-defined]
        cells = [f"{one['page_ms']['median']} / {one['page_ms']['p95']}"]  # type: ignore[index]
        cells += [f"{t['median'] / 1000:.1f} / {t['p95'] / 1000:.1f}" if (t := one[name]) else "-" for name in ("ready_ms", "answer_ms")]  # type: ignore[index]
        label = f"{visitors} visitors" + (" + flood" if flood else "")
        print(f"{label:<20} {cells[0]:<13} {cells[1]:<12} {cells[2]:<12} {one['answered']:>8} {one['failed']:>7} {one['turned_away']:>12}", flush=True)
        if flood:
            print(f"the flood: {one['flood_requests']:,} page requests, {one['flood_refused']:,} refused; {one['flood_messages']:,} messages on 6 connections")
            print(f"visitors refused because of it: {one['visitor_refused']}")
    (ROOT / "build/load/results.json").write_text(json.dumps(report, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
