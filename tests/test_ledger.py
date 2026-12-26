"""The limit is hard: whatever happens at the same moment, and however calls end."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone

import pytest
from conftest import NOON
from hypothesis import given, settings
from hypothesis import strategies as st

from gate.ledger import DynamoLedger, LedgerUnavailable, MemoryLedger, Spent, Verdict


def test_a_call_fits_exactly_and_one_nano_dollar_more_does_not(make_ledger):
    book = make_ledger(100, 1_000)
    assert book.reserve("a", 60, NOON) is Verdict.OK
    assert book.reserve("b", 41, NOON) is Verdict.DAY
    assert book.reserve("c", 40, NOON) is Verdict.OK
    assert book.spent(NOON) == Spent(100, 100)


def test_the_first_call_of_a_day_is_also_checked(make_ledger):
    book = make_ledger(100, 1_000)
    assert book.reserve("a", 101, NOON) is Verdict.DAY
    assert make_ledger(100, 50).reserve("a", 51, NOON) is Verdict.MONTH


def test_a_limit_of_zero_means_no_paid_calls(make_ledger):
    assert make_ledger(0, 0).reserve("a", 1, NOON) is Verdict.DAY


def test_a_refusal_books_nothing(make_ledger):
    book = make_ledger(1_000, 100)
    assert book.reserve("a", 80, NOON) is Verdict.OK
    assert book.reserve("b", 30, NOON) is Verdict.MONTH
    assert book.spent(NOON) == Spent(80, 80)


def test_settling_gives_back_the_difference_once(make_ledger):
    book = make_ledger(100, 1_000)
    book.reserve("a", 100, NOON)
    assert book.settle("a", 30) is True
    assert book.settle("a", 30) is False
    assert book.settle("never-reserved", 0) is False
    assert book.spent(NOON) == Spent(30, 30)


def test_a_call_that_never_reports_back_stays_booked(make_ledger):
    book = make_ledger(100, 1_000)
    book.reserve("a", 100, NOON)
    assert book.reserve("b", 1, NOON) is Verdict.DAY


def test_a_call_id_is_reserved_only_once(make_ledger):
    book = make_ledger(100, 1_000)
    book.reserve("a", 10, NOON)
    with pytest.raises(ValueError):
        book.reserve("a", 10, NOON)
    assert book.spent(NOON) == Spent(10, 10)


def test_the_day_and_the_month_start_again_at_midnight_utc(make_ledger):
    book = make_ledger(100, 150)
    before = datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)
    after = before + timedelta(seconds=1)
    assert book.reserve("a", 100, before) is Verdict.OK
    assert book.reserve("b", 1, before) is Verdict.DAY
    assert book.spent(after) == Spent(0, 0)
    assert book.reserve("c", 100, after) is Verdict.OK
    assert book.reserve("d", 51, after + timedelta(days=1)) is Verdict.MONTH


def test_a_call_that_ends_after_midnight_belongs_to_the_day_it_began(make_ledger):
    book = make_ledger(100, 1_000)
    before = datetime(2026, 12, 24, 23, 59, 59, tzinfo=UTC)
    after = before + timedelta(minutes=1)
    book.reserve("a", 100, before)
    book.settle("a", 20)
    assert book.spent(before) == Spent(20, 20)
    assert book.spent(after) == Spent(0, 20)


@pytest.mark.parametrize("amount", [-1, 1.5, True, "1"])
def test_only_whole_amounts_are_booked(make_ledger, amount):
    with pytest.raises(ValueError):
        make_ledger(100, 100).reserve("a", amount, NOON)


@pytest.mark.parametrize("now", [datetime(2026, 12, 25), datetime(2026, 12, 25, tzinfo=timezone(timedelta(hours=8)))])
def test_other_time_zones_are_refused(make_ledger, now):
    with pytest.raises(ValueError):
        make_ledger(100, 100).reserve("a", 1, now)


def test_many_at_once_cannot_go_over_together(make_ledger):
    book = make_ledger(1_000, 100_000)
    start = threading.Barrier(24)

    def call(number: int) -> Verdict | None:
        start.wait()
        try:
            return book.reserve(f"call-{number}", 90, NOON)
        except LedgerUnavailable:
            return None  # gave up under contention, which spends nothing

    with ThreadPoolExecutor(24) as pool:
        verdicts = list(pool.map(call, range(24)))
    accepted = verdicts.count(Verdict.OK)
    assert 1 <= accepted <= 11
    assert book.spent(NOON).day == accepted * 90 <= 1_000


def test_settling_from_many_sides_at_once_counts_once(make_ledger):
    book = make_ledger(1_000, 1_000)
    book.reserve("a", 100, NOON)
    start = threading.Barrier(12)

    def settle(_: int) -> bool:
        start.wait()
        return book.settle("a", 30)

    with ThreadPoolExecutor(12) as pool:
        assert list(pool.map(settle, range(12))).count(True) == 1
    assert book.spent(NOON) == Spent(30, 30)


def test_the_switch_stops_reservations_and_nothing_else(make_ledger):
    book = make_ledger(100, 100)
    book.reserve("a", 40, NOON)
    assert book.paused() is False
    book.pause("somebody is flooding it")
    assert book.paused() is True
    assert book.reserve("b", 1, NOON) is Verdict.PAUSED
    assert book.reserve("c", 101, NOON) is Verdict.PAUSED
    assert book.settle("a", 10) is True  # a call that was already under way still reports its cost
    assert book.spent(NOON) == Spent(10, 10)
    book.pause(None)
    assert book.reserve("b", 1, NOON) is Verdict.OK


def test_one_visitor_gets_a_share_and_the_others_keep_theirs(make_ledger):
    book = make_ledger(100, 1_000, 30)
    assert book.reserve("a", 20, NOON, "ann") is Verdict.OK
    assert book.reserve("b", 11, NOON, "ann") is Verdict.VISITOR
    assert book.reserve("c", 31, NOON, "bob") is Verdict.VISITOR
    assert book.spent(NOON) == Spent(20, 20)  # a refusal books nothing anywhere
    assert book.settle("a", 5) is True
    assert book.reserve("d", 25, NOON, "ann") is Verdict.OK  # what the first call did not use is his again
    assert book.reserve("e", 1, NOON, "ann") is Verdict.VISITOR
    assert book.reserve("f", 30, NOON, "bob") is Verdict.OK
    assert book.reserve("g", 25, NOON + timedelta(days=1), "ann") is Verdict.OK
    assert book.spent(NOON).day == 60


def test_the_shares_together_still_stop_at_the_day(make_ledger):
    book = make_ledger(100, 1_000, 40)
    verdicts = [book.reserve(str(n), 40, NOON, f"visitor-{n}") for n in range(4)]
    assert verdicts == [Verdict.OK, Verdict.OK, Verdict.DAY, Verdict.DAY]
    assert book.reserve("x", 41, NOON, "new") is Verdict.DAY  # the reason that also holds tomorrow's visitor back


def test_a_backup_restores_every_total_and_refuses_to_mix(dynamo):
    import uuid

    from gate.ledger import create_table
    from gate.tool import export, restore

    tables = [f"test-{uuid.uuid4().hex}" for _ in range(2)]
    for table in tables:
        create_table(dynamo, table)
    old, new = (DynamoLedger(dynamo, table, 1_000, 10_000) for table in tables)
    for number in range(9):
        old.reserve(str(number), 100, NOON)
    old.settle("0", 1)
    lines = list(export(dynamo, tables[0]))
    assert restore(dynamo, tables[1], lines) == len(lines)
    assert new.spent(NOON) == old.spent(NOON) == Spent(801, 801)
    assert new.settle("1", 1) is True  # open calls came along
    assert new.reserve("x", 300, NOON) is Verdict.DAY or new.spent(NOON).day <= 1_000
    with pytest.raises(ValueError, match="not empty"):
        restore(dynamo, tables[1], lines)
    with pytest.raises(ValueError, match="not an export"):
        restore(dynamo, tables[1], ['{"a": 1}'])


steps = st.lists(st.tuples(st.integers(0, 60), st.integers(0, 60), st.booleans(), st.integers(0, 40)), max_size=60)


@settings(max_examples=400, deadline=None)
@given(steps, st.integers(0, 150), st.integers(0, 400), st.integers(0, 150))
def test_no_order_of_events_goes_over_a_limit(events, daily, monthly, each):
    """Any mix of reserving, settling late or never, and days passing."""
    book, now, open_calls = MemoryLedger(daily, monthly, each), NOON, []
    real: dict[tuple[str, str], int] = {}
    shares: dict[tuple[str, str], int] = {}
    for number, (amount, cost, finish, hours) in enumerate(events):
        now += timedelta(hours=hours)
        who = f"visitor-{number % 3}"
        if book.reserve(str(number), amount, now, who) is Verdict.OK:
            open_calls.append((str(number), min(cost, amount), now, who))
        if finish and open_calls:
            call_id, actual, began, who = open_calls.pop(cost % len(open_calls))
            assert book.settle(call_id, actual)
            for period in (("day", f"{began:%Y%m%d}"), ("month", f"{began:%Y%m}")):
                real[period] = real.get(period, 0) + actual
            shares[who, f"{began:%Y%m%d}"] = shares.get((who, f"{began:%Y%m%d}"), 0) + actual
        spent = book.spent(now)
        assert 0 <= spent.day <= daily
        assert 0 <= spent.month <= monthly
    assert all(total <= (daily if kind == "day" else monthly) for (kind, _), total in real.items())
    assert all(total <= each for total in shares.values())


@settings(max_examples=25, deadline=None)
@given(events=steps)
def test_both_ledgers_agree(dynamo, events):
    import uuid

    from gate.ledger import create_table

    table = f"test-{uuid.uuid4().hex}"
    create_table(dynamo, table)
    books = (MemoryLedger(100, 260, 70), DynamoLedger(dynamo, table, 100, 260, 70))
    now, open_calls = NOON, []
    for number, (amount, cost, finish, hours) in enumerate(events[:15]):
        now += timedelta(hours=hours)
        verdicts = [book.reserve(str(number), amount, now, f"visitor-{number % 2}") for book in books]
        assert verdicts[0] is verdicts[1]
        if verdicts[0] is Verdict.OK:
            open_calls.append((str(number), min(cost, amount)))
        if finish and open_calls:
            call_id, actual = open_calls.pop(cost % len(open_calls))
            assert [book.settle(call_id, actual) for book in books] == [True, True]
        assert books[0].spent(now) == books[1].spent(now)
    dynamo.delete_table(TableName=table)


def test_a_ledger_that_does_not_answer_is_an_error_not_a_yes():
    from gate.ledger import dynamo_client

    client = dynamo_client("http://127.0.0.1:9", "eu-central-1")
    book = DynamoLedger(client, "nowhere", 100, 100)
    for action in (lambda: book.reserve("a", 1, NOON), lambda: book.settle("a", 1), lambda: book.spent(NOON)):
        with pytest.raises(LedgerUnavailable):
            action()


def test_endless_contention_is_an_error_not_a_yes():
    class Cancelled(Exception):
        response = {"CancellationReasons": [{"Code": "TransactionConflict"}, {"Code": "None"}, {"Code": "None"}]}

    class Busy:
        tries = 0

        class exceptions:
            TransactionCanceledException = Cancelled

        def transact_write_items(self, **_):
            self.tries += 1
            raise Cancelled

    busy = Busy()
    with pytest.raises(LedgerUnavailable):
        DynamoLedger(busy, "t", 100, 100, sleep=lambda _: None).reserve("a", 1, NOON)
    assert busy.tries == DynamoLedger.ATTEMPTS
