"""The ledger: money is set aside before a call is made and corrected after it.

``reserve`` is one atomic step. Either the whole worst-case amount fits under both the daily and
the monthly limit and is booked, or nothing is. Calls in flight therefore already count, and no
number of them at the same moment can go over a limit together.

``settle`` replaces the reservation with what the call really cost. If it never happens (a crash,
a lost reply), the reservation simply stays booked: the mistake is always on the side of having
counted too much.

A call belongs to the UTC day and month in which it was reserved, also when it ends after midnight.
"""

from __future__ import annotations

import contextlib
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Protocol


class Verdict(Enum):
    OK = "ok"
    DAY = "daily_budget"
    MONTH = "monthly_budget"


class LedgerUnavailable(RuntimeError):
    """The ledger could not answer. The caller must not spend."""


@dataclass(frozen=True)
class Spent:
    day: int
    month: int


class Ledger(Protocol):
    def reserve(self, call_id: str, amount: int, now: datetime) -> Verdict: ...
    def settle(self, call_id: str, actual: int) -> bool: ...
    def spent(self, now: datetime) -> Spent: ...


def periods(now: datetime) -> tuple[str, str]:
    if now.utcoffset() is None or now.utcoffset().total_seconds() != 0:
        raise ValueError("the ledger works in UTC")
    return now.strftime("day#%Y-%m-%d"), now.strftime("month#%Y-%m")


def _check_amount(amount: int) -> None:
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise ValueError("an amount is a whole number of nano-dollars, zero or more")


class MemoryLedger:
    """For tests and for trying the gate alone. It forgets everything on a restart, so it is never deployed."""

    def __init__(self, daily_limit: int, monthly_limit: int) -> None:
        self._daily, self._monthly = daily_limit, monthly_limit
        self._totals: dict[str, int] = {}
        self._open: dict[str, tuple[int, str, str]] = {}
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def reserve(self, call_id: str, amount: int, now: datetime) -> Verdict:
        _check_amount(amount)
        day, month = periods(now)
        with self._lock:
            if call_id in self._seen:
                raise ValueError("this call was already reserved")
            if self._totals.get(day, 0) + amount > self._daily:
                return Verdict.DAY
            if self._totals.get(month, 0) + amount > self._monthly:
                return Verdict.MONTH
            self._seen.add(call_id)
            self._open[call_id] = (amount, day, month)
            for period in (day, month):
                self._totals[period] = self._totals.get(period, 0) + amount
        return Verdict.OK

    def settle(self, call_id: str, actual: int) -> bool:
        _check_amount(actual)
        with self._lock:
            entry = self._open.pop(call_id, None)
            if entry is None:
                return False  # unknown, or settled before: a repeat must not give money back twice
            amount, day, month = entry
            for period in (day, month):
                self._totals[period] += actual - amount
        return True

    def spent(self, now: datetime) -> Spent:
        day, month = periods(now)
        with self._lock:
            return Spent(self._totals.get(day, 0), self._totals.get(month, 0))


class DynamoLedger:
    """The deployed ledger. Shared by every running copy of the gate, and it survives all of them."""

    KEEP_CALLS_S = 3 * 24 * 3600  # single calls expire after three days; the period totals stay
    ATTEMPTS = 12

    def __init__(
        self,
        client: Any,
        table: str,
        daily_limit: int,
        monthly_limit: int,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._db, self._table, self._sleep = client, table, sleep
        self._daily, self._monthly = daily_limit, monthly_limit

    def reserve(self, call_id: str, amount: int, now: datetime) -> Verdict:
        _check_amount(amount)
        # Checked here too: with no row for the period yet, the condition below has nothing to compare.
        if amount > self._daily:
            return Verdict.DAY
        if amount > self._monthly:
            return Verdict.MONTH
        day, month = periods(now)
        items = [
            self._add(day, amount, self._daily - amount),
            self._add(month, amount, self._monthly - amount),
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "pk": {"S": f"call#{call_id}"},
                        "amount": {"N": str(amount)},
                        "day": {"S": day},
                        "month": {"S": month},
                        "expires": {"N": str(int(now.timestamp()) + self.KEEP_CALLS_S)},
                    },
                    "ConditionExpression": "attribute_not_exists(pk)",
                }
            },
        ]
        refused = self._transact(items)
        if refused is None:
            return Verdict.OK
        if refused[0]:
            return Verdict.DAY
        if refused[1]:
            return Verdict.MONTH
        raise ValueError("this call was already reserved")

    def settle(self, call_id: str, actual: int) -> bool:
        _check_amount(actual)
        key = {"pk": {"S": f"call#{call_id}"}}
        try:
            call = self._db.get_item(TableName=self._table, Key=key, ConsistentRead=True).get("Item")
        except Exception as err:
            raise LedgerUnavailable(type(err).__name__) from err
        if call is None:
            return False
        change = actual - int(call["amount"]["N"])
        # The condition on the last item is what makes a repeat, or two at once, count only once.
        refused = self._transact(
            [
                self._add(call["day"]["S"], change, None),
                self._add(call["month"]["S"], change, None),
                {
                    "Update": {
                        "TableName": self._table,
                        "Key": key,
                        "UpdateExpression": "SET settled = :actual",
                        "ConditionExpression": "attribute_exists(pk) AND attribute_not_exists(settled)",
                        "ExpressionAttributeValues": {":actual": {"N": str(actual)}},
                    }
                },
            ]
        )
        return refused is None

    def spent(self, now: datetime) -> Spent:
        totals = []
        for period in periods(now):
            try:
                row = self._db.get_item(TableName=self._table, Key={"pk": {"S": period}}, ConsistentRead=True)
            except Exception as err:
                raise LedgerUnavailable(type(err).__name__) from err
            totals.append(int(row.get("Item", {}).get("spent", {}).get("N", "0")))
        return Spent(*totals)

    def _add(self, period: str, amount: int, at_most: int | None) -> dict[str, Any]:
        update: dict[str, Any] = {
            "TableName": self._table,
            "Key": {"pk": {"S": period}},
            "UpdateExpression": "ADD spent :amount",
            "ExpressionAttributeValues": {":amount": {"N": str(amount)}},
        }
        if at_most is not None:
            update["ConditionExpression"] = "attribute_not_exists(spent) OR spent <= :at_most"
            update["ExpressionAttributeValues"][":at_most"] = {"N": str(at_most)}
        return {"Update": update}

    def _transact(self, items: list[dict[str, Any]]) -> list[bool] | None:
        """None when all of it was written; otherwise which conditions failed, and nothing was written."""
        for attempt in range(self.ATTEMPTS):
            try:
                self._db.transact_write_items(TransactItems=items)
                return None
            except self._db.exceptions.TransactionCanceledException as err:
                codes = [reason.get("Code") for reason in err.response.get("CancellationReasons", [])]
                if "ConditionalCheckFailed" in codes:
                    return [code == "ConditionalCheckFailed" for code in codes]
                if not codes or any(code not in (None, "None", "TransactionConflict") for code in codes):
                    raise LedgerUnavailable(f"transaction cancelled: {codes}") from err
            except Exception as err:
                raise LedgerUnavailable(type(err).__name__) from err
            self._sleep(random.uniform(0, min(0.5, 0.01 * 2**attempt)))  # noqa: S311 - spreads retries, guards nothing
        raise LedgerUnavailable("too much contention")


def create_table(client: Any, table: str) -> None:
    """For the local stack and the tests. In the cloud the table is part of the infrastructure code."""
    with contextlib.suppress(client.exceptions.ResourceInUseException):
        client.create_table(
            TableName=table,
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            BillingMode="PAY_PER_REQUEST",
        )


def dynamo_client(endpoint: str | None, region: str) -> Any:
    import boto3
    from botocore.config import Config as BotoConfig

    # Short timeouts: a question waits for this, and a ledger that does not answer means "do not spend".
    settings = BotoConfig(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2, "mode": "standard"})
    # Passed on explicitly: containers on AWS are given AWS_REGION, which boto3 itself does not read.
    return boto3.client("dynamodb", region_name=region, endpoint_url=endpoint, config=settings)
