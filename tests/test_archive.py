from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime

from archive.run import Archiver, BucketStore, FolderStore

NOW = datetime(2026, 12, 25, 12, 30, 5, tzinfo=UTC)


def events(capsys) -> list[str]:
    return [json.loads(line)["event"] for line in capsys.readouterr().out.splitlines()]


def test_whole_lines_are_stored_and_only_when_something_is_new(tmp_path):
    source = tmp_path / "audit.jsonl"
    archiver = Archiver(source, FolderStore(tmp_path / "bucket"), "task", NOW)
    assert archiver.ship() is False  # no file yet
    source.write_bytes(b'{"a":1}\n{"b":2')
    assert archiver.ship() is True
    stored = tmp_path / "bucket/audit/2026/12/25/123005-task-0.jsonl"
    assert stored.read_bytes() == b'{"a":1}\n'
    assert archiver.ship() is False
    source.write_bytes(b'{"a":1}\n{"b":2}\n')
    assert archiver.ship() is True
    assert stored.read_bytes() == b'{"a":1}\n{"b":2}\n'


def test_a_rewritten_log_does_not_replace_what_was_stored(tmp_path, capsys):
    source = tmp_path / "audit.jsonl"
    archiver = Archiver(source, FolderStore(tmp_path / "bucket"), "task", NOW)
    folder = tmp_path / "bucket/audit/2026/12/25"
    for number, content in enumerate([b"one\ntwo\n", b"one\n", b"ONE\n", b""]):
        source.write_bytes(content)
        archiver.ship()
        assert (folder / "123005-task-0.jsonl").read_bytes() == b"one\ntwo\n"
        assert events(capsys).count("audit_log_rewritten") == (number > 0)
    assert (folder / "123005-task-1.jsonl").read_bytes() == b"one\n"
    assert (folder / "123005-task-2.jsonl").read_bytes() == b"ONE\n"


def test_a_failed_upload_is_tried_again():
    class Flaky:
        calls: list[dict] = []

        def put_object(self, **call):
            self.calls.append(call)
            if len(self.calls) == 1:
                raise OSError("no")

    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "log"
        source.write_bytes(b"x\n")
        archiver = Archiver(source, BucketStore("bucket", "eu-central-1", Flaky()), "task", NOW)
        with contextlib.suppress(OSError):
            archiver.ship()
        assert archiver.ship() is True
    assert Flaky.calls[0] == Flaky.calls[1]
    assert Flaky.calls[1]["Bucket"] == "bucket" and Flaky.calls[1]["Body"] == b"x\n"
