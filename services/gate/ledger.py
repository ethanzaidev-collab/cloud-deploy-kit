"""The ledger: money is set aside before a call is made and corrected after it.

``reserve`` is one atomic step. Either the whole worst-case amount fits under both the daily and
the monthly limit and is booked, or nothing is. Calls in flight therefore already count, and no
number of them at the same moment can go over a limit together.

``settle`` replaces the reservation with what the call really cost. If it never happens (a crash,
a lost reply), the reservation simply stays booked: the mistake is always on the side of having
counted too much.

A single visitor may use only a part of the day's limit, so that one person cannot spend what is meant
for everybody. That share is booked in the same step.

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
    VISITOR = "visitor_budget"
    PAUSED = "paused"


class LedgerUnavailable(RuntimeError):
    """The ledger could not answer. The caller must not spend."""


@dataclass(frozen=True)
class Spent:
    day: int
    month: int


class Ledger(Protocol):
    def reserve(self, call_id: str, amount: int, now: datetime, visitor: str = "unknown") -> Verdict: ...
    def settle(self, call_id: str, actual: int) -> bool: ...
    def spent(self, now: datetime) -> Spent: ...
    def pause(self, note: str | None) -> None: ...
    def paused(self) -> bool: ...


def periods(now: datetime) -> tuple[str, str]:
    if now.utcoffset() is None or now.utcoffset().total_seconds() != 0:
        raise ValueError("the ledger works in UTC")
    return now.strftime("day#%Y-%m-%d"), now.strftime("month#%Y-%m")


def share_of(visitor: str, now: datetime) -> str:
    return now.strftime(f"visitor#%Y-%m-%d#{visitor}")


def _check_amount(amount: int) -> None:
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise ValueError("an amount is a whole number of nano-dollars, zero or more")


class MemoryLedger:
    """For tests and for trying the gate alone. It forgets everything on a restart, so it is never deployed."""

    def __init__(self, daily_limit: int, monthly_limit: int, visitor_limit: int | None = None) -> None:
        self._daily, self._monthly = daily_limit, monthly_limit
        self._each = daily_limit if visitor_limit is None else visitor_limit
        self._totals: dict[str, int] = {}
        self._open: dict[str, tuple[int, str, str, str]] = {}
        self._seen: set[str] = set()
        self._paused = False
        self._lock = threading.Lock()

    def reserve(self, call_id: str, amount: int, now: datetime, visitor: str = "unknown") -> Verdict:
        _check_amount(amount)
        day, month = periods(now)
        share = share_of(visitor, now)
        with self._lock:
            if call_id in self._seen:
                raise ValueError("this call was already reserved")
            if self._paused:
                return Verdict.PAUSED
            if self._totals.get(day, 0) + amount > self._daily:
                return Verdict.DAY
            if self._totals.get(month, 0) + amount > self._monthly:
                return Verdict.MONTH
            if self._totals.get(share, 0) + amount > self._each:
                return Verdict.VISITOR
            self._seen.add(call_id)
            self._open[call_id] = (amount, day, month, share)
            for period in (day, month, share):
                self._totals[period] = self._totals.get(period, 0) + amount
        return Verdict.OK

    def settle(self, call_id: str, actual: int) -> bool:
        _check_amount(actual)
        with self._lock:
            entry = self._open.pop(call_id, None)
            if entry is None:
                return False  # unknown, or settled before: a repeat must not give money back twice
            amount, *booked_in = entry
            for period in booked_in:
                self._totals[period] += actual - amount
        return True

    def spent(self, now: datetime) -> Spent:
        day, month = periods(now)
        with self._lock:
            return Spent(self._totals.get(day, 0), self._totals.get(month, 0))

    def pause(self, note: str | None) -> None:
        self._paused = note is not None

    def paused(self) -> bool:
        return self._paused


class DynamoLedger:
    """The deployed ledger. Shared by every running copy of the gate, and it survives all of them."""

    SWITCH = {"pk": {"S": "control#site"}}  # noqa: RUF012
    KEEP_CALLS_S = 3 * 24 * 3600  # single calls expire after three days; the period totals stay
    ATTEMPTS = 12

    def __init__(
        self,
        client: Any,
        table: str,
        daily_limit: int,
        monthly_limit: int,
        visitor_limit: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._db, self._table, self._sleep = client, table, sleep
        self._daily, self._monthly = daily_limit, monthly_limit
        self._each = daily_limit if visitor_limit is None else visitor_limit

    def reserve(self, call_id: str, amount: int, now: datetime, visitor: str = "unknown") -> Verdict:
        _check_amount(amount)
        # Checked here too: with no row for the period yet, the condition below has nothing to compare.
        if amount > min(self._daily, self._monthly, self._each):
            if self.paused():
                return Verdict.PAUSED
            spent = self.spent(now)
            if spent.day + amount > self._daily:
                return Verdict.DAY
            return Verdict.MONTH if spent.month + amount > self._monthly else Verdict.VISITOR
        day, month = periods(now)
        share, expires = share_of(visitor, now), str(int(now.timestamp()) + self.KEEP_CALLS_S)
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
                        "share": {"S": share},
                        "expires": {"N": expires},
                    },
                    "ConditionExpression": "attribute_not_exists(pk)",
                }
            },
            # Part of the same step, so no call can slip through after the switch is off.
            {"ConditionCheck": {"TableName": self._table, "Key": self.SWITCH, "ConditionExpression": "attribute_not_exists(paused)"}},
            self._add(share, amount, self._each - amount, expires),
        ]
        refused = self._transact(items)
        if refused is None:
            return Verdict.OK
        if refused[3]:
            return Verdict.PAUSED
        if refused[0]:
            return Verdict.DAY
        if refused[1]:
            return Verdict.MONTH
        if refused[4]:
            return Verdict.VISITOR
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
                self._add(call["share"]["S"], change, None),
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

    def pause(self, note: str | None) -> None:
        """Switch the whole demo off, with a note for whoever finds it off, or on again with None."""
        try:
            if note is None:
                self._db.delete_item(TableName=self._table, Key=self.SWITCH)
            else:
                self._db.put_item(TableName=self._table, Item=self.SWITCH | {"paused": {"BOOL": True}, "note": {"S": note or "-"}})
        except Exception as err:
            raise LedgerUnavailable(type(err).__name__) from err

    def paused(self) -> bool:
        try:
            return "Item" in self._db.get_item(TableName=self._table, Key=self.SWITCH, ConsistentRead=True)
        except Exception as err:
            raise LedgerUnavailable(type(err).__name__) from err

    def _add(self, period: str, amount: int, at_most: int | None, expires: str | None = None) -> dict[str, Any]:
        update: dict[str, Any] = {
            "TableName": self._table,
            "Key": {"pk": {"S": period}},
            "UpdateExpression": "ADD spent :amount",
            "ExpressionAttributeValues": {":amount": {"N": str(amount)}},
        }
        if expires is not None:
            update["UpdateExpression"] += " SET expires = :expires"
            update["ExpressionAttributeValues"][":expires"] = {"N": expires}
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
    settings = BotoConfig(connect_timeout=1, read_timeout=1, retries={"max_attempts": 2, "mode": "standard"})
    # Passed on explicitly: containers on AWS are given AWS_REGION, which boto3 itself does not read.
    return boto3.client("dynamodb", region_name=region, endpoint_url=endpoint, config=settings)
