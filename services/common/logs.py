"""One JSON object per line on stdout, which is what both Docker and CloudWatch expect.

Callers pass fields, never request bodies: a question is something a visitor typed, and it has
no business in an operations log.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

from . import trace


def log(event: str, *, service: str, level: str = "info", **fields: Any) -> None:
    line = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z",
        "level": level,
        "service": service,
        "event": event,
    }
    span = trace.current()
    if span is not None:
        line["trace"] = span.trace
    line.update(fields)
    sys.stdout.write(json.dumps(line, ensure_ascii=True, default=str) + "\n")
    sys.stdout.flush()
