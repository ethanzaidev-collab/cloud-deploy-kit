from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest

from gate.ledger import DynamoLedger, MemoryLedger, create_table, dynamo_client

ENDPOINT = os.environ.get("KIT_TEST_LEDGER")  # such as http://127.0.0.1:8291
NOON = datetime(2026, 12, 25, 12, tzinfo=UTC)


@pytest.fixture(scope="session")
def dynamo():
    if not ENDPOINT:
        pytest.skip("KIT_TEST_LEDGER is not set (make test sets it)")
    os.environ.update(AWS_ACCESS_KEY_ID="local", AWS_SECRET_ACCESS_KEY="local")
    return dynamo_client(ENDPOINT, "eu-central-1")


@pytest.fixture(params=["memory", "dynamodb"])
def make_ledger(request):
    """Every ledger test runs against both ledgers, so the simple one stays an honest stand-in."""
    if request.param == "memory":
        return MemoryLedger
    client = request.getfixturevalue("dynamo")

    def make(daily: int, monthly: int, each: int | None = None) -> DynamoLedger:
        table = f"test-{uuid.uuid4().hex}"
        create_table(client, table)
        return DynamoLedger(client, table, daily, monthly, each)

    return make
