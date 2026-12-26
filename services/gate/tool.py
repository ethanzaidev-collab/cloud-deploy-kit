"""Operate the ledger from a shell:

    python -m gate.tool pause "why"     switch the demo off: no page, no questions, no model calls
    python -m gate.tool resume
    python -m gate.tool show            the switch and what is booked today and this month
    python -m gate.tool export          every row as JSON lines on stdout
    python -m gate.tool restore         read such lines from stdin into an EMPTY table

It uses the same settings as the gate. In the cloud, run it with your own credentials; the
running services have no right to change the switch.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from .config import from_env
from .ledger import DynamoLedger, dynamo_client
from .pricing import NANO


def export(client: Any, table: str) -> Iterator[str]:
    for page in client.get_paginator("scan").paginate(TableName=table, ConsistentRead=True):
        for row in page["Items"]:
            yield json.dumps(row, sort_keys=True)


def restore(client: Any, table: str, lines: Iterable[str]) -> int:
    """All or nothing is not possible here, but overwriting is refused: a mix of two histories could lower a total."""
    rows = [json.loads(line) for line in lines if line.strip()]
    if any(not isinstance(row, dict) or "pk" not in row for row in rows):
        raise ValueError("this is not an export of a ledger")
    if client.scan(TableName=table, Limit=1)["Items"]:
        raise ValueError("the table is not empty")
    for row in rows:
        client.put_item(TableName=table, Item=row, ConditionExpression="attribute_not_exists(pk)")
    return len(rows)


def main(arguments: list[str]) -> int:
    config = from_env()
    client = dynamo_client(config.ledger_endpoint, config.region)
    book = DynamoLedger(client, config.table, config.daily_limit, config.monthly_limit, config.visitor_limit)
    match arguments:
        case ["pause", *note]:
            book.pause(" ".join(note) or "no reason given")
        case ["resume"]:
            book.pause(None)
        case ["show"]:
            pass
        case ["export"]:
            for line in export(client, config.table):
                print(line)
            return 0
        case ["restore"]:
            print(f"restored {restore(client, config.table, sys.stdin)} rows")
        case _:
            print(__doc__)
            return 2
    spent = book.spent(datetime.now(UTC))
    print(f"{'PAUSED' if book.paused() else 'on'}; booked today {spent.day / NANO:.4f} USD, this month {spent.month / NANO:.4f} USD")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
