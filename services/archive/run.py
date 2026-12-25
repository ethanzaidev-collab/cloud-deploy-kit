"""Ship the audit log to storage that outlives the container.

The application keeps its audit log in one file and refuses to answer when it cannot write there.
On Fargate that file dies with the task. This process sits beside the application, reads the file
and stores a copy under a name of its own every minute, and once more when the task is stopped.

The log is append-only. If the file ever turns out shorter than, or different from, what was
stored before, somebody has rewritten it: the stored copy is kept, the new content goes to a new
name, and an error is logged for the alarm.
"""

from __future__ import annotations

import hashlib
import os
import signal
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from common.logs import log


class Store(Protocol):
    def put(self, name: str, content: bytes) -> None: ...


class FolderStore:
    """For the local stack, where a second volume plays the bucket."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def put(self, name: str, content: bytes) -> None:
        target = self._folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        partial.write_bytes(content)
        partial.replace(target)


class BucketStore:
    def __init__(self, bucket: str, region: str, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("s3", region_name=region)
        self._client, self._bucket = client, bucket

    def put(self, name: str, content: bytes) -> None:
        # The bucket encrypts by default and keeps versions. This process may write objects, not read or delete them.
        self._client.put_object(Bucket=self._bucket, Key=name, Body=content, ContentType="application/x-ndjson")


class Archiver:
    def __init__(self, source: Path, store: Store, task: str, now: datetime) -> None:
        self._source, self._store, self._task, self._began = source, store, task, now
        self._part = 0
        self._length, self._digest = 0, hashlib.sha256(b"").hexdigest()

    @property
    def name(self) -> str:
        return f"audit/{self._began:%Y/%m/%d}/{self._began:%H%M%S}-{self._task}-{self._part}.jsonl"

    def ship(self) -> bool:
        """Store what is new. True when something was stored."""
        try:
            content = self._source.read_bytes()
        except FileNotFoundError:
            content = b""
        content = content[: content.rfind(b"\n") + 1]  # a line being written now is for the next round
        if hashlib.sha256(content[: self._length]).hexdigest() != self._digest or len(content) < self._length:
            log("audit_log_rewritten", service="archive", level="error", kept=self.name)
            self._part += 1
            self._length, self._digest = 0, hashlib.sha256(b"").hexdigest()
        if len(content) == self._length:
            return False
        self._store.put(self.name, content)
        self._length, self._digest = len(content), hashlib.sha256(content).hexdigest()
        log("audit_log_stored", service="archive", object=self.name, entries=content.count(b"\n"))
        return True


def make_store() -> Store:
    bucket, folder = os.environ.get("ARCHIVE_BUCKET"), os.environ.get("ARCHIVE_FOLDER")
    if bool(bucket) == bool(folder):
        raise SystemExit("set either ARCHIVE_BUCKET or ARCHIVE_FOLDER")
    return BucketStore(bucket, os.environ["AWS_REGION"]) if bucket else FolderStore(Path(folder or ""))


def main() -> None:
    archiver = Archiver(Path(os.environ.get("AUDIT_LOG", "/var/audit/audit.jsonl")), make_store(), uuid.uuid4().hex[:12], datetime.now(UTC))
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    every = float(os.environ.get("ARCHIVE_EVERY_S", "60"))
    log("started", service="archive", every_s=every)

    def attempt() -> None:
        try:
            archiver.ship()
        except Exception as err:  # try again next round; the alarm watches this line
            log("audit_log_not_stored", service="archive", level="error", error=type(err).__name__)

    while not stop.wait(every):
        attempt()
    attempt()
    # The application is stopping at the same moment and may still finish an answer.
    threading.Event().wait(float(os.environ.get("ARCHIVE_LINGER_S", "8")))
    attempt()


if __name__ == "__main__":
    main()
