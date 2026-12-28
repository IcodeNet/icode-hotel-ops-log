"""Edge cases found in review after the service left the course, each with the fix this repository makes.

The tests of the course's step 6.8 are in test_main.py and test_service.py; these cover cases the course never meets.
"""

import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import SecretStr

from main import JobRecord, daily_summary, job_number, make_engine, make_sessions, migrate
from rota import RateLimit, retry_after_seconds, rota_client


def test_a_job_finished_before_migration_0004_is_not_left_open_for_ever(tmp_path):
    path = tmp_path / "maintenance.db"
    url = f"sqlite+aiosqlite:///{path}"
    migrate(url, to="0003")
    with closing(sqlite3.connect(path)) as connection, connection:
        insert = "INSERT INTO jobs (room, issue, urgency, guest_in_room, status, reported_at) VALUES (?, ?, ?, ?, ?, ?)"
        connection.execute(insert, ("214", "leaking tap", "urgent", False, "done", "2026-03-27 20:00:00.000000"))
        connection.execute(insert, ("305", "broken lamp", "low", False, "reported", "2026-03-27 21:00:00.000000"))
    migrate(url)

    async def summary():
        engine = make_engine(url)
        async with make_sessions(engine)() as session:
            found = await daily_summary(session, date(2026, 3, 28))
            records = list(await session.scalars(JobRecord.__table__.select()))
        await engine.dispose()
        return found, records

    found, records = asyncio.run(summary())
    assert len(records) == 2
    assert [job.room for job in found.still_open] == ["305"]
    assert found.done == []


def test_a_job_number_too_large_for_sqlite_names_no_job():
    assert job_number("job-0001") == 1
    assert job_number(f"job-{2**63 - 1}") == 2**63 - 1
    assert job_number(f"job-{2**63}") == 0
    assert job_number("job-" + "9" * 4301) == 0  # int() alone refuses more than 4,300 digits


def test_a_retry_after_date_with_a_huge_year_is_no_usable_header():
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert retry_after_seconds("Fri, 01 Jan 99999999999999999999999 00:00:00 GMT", now) is None


def test_a_sleep_that_ends_after_the_deadline_does_not_start_the_call():
    clock = [10.0]

    async def late_sleep(seconds):
        clock[0] += seconds + 0.001

    limit = RateLimit(5, clock=lambda: clock[0], sleep=late_sleep)
    limit.next_start = 10.2
    assert asyncio.run(limit.wait(latest=10.2)) is False


def test_the_rota_key_goes_only_over_https():
    client = rota_client(SecretStr("rota-test-key"), transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert client.base_url.scheme == "https"


def test_the_same_engineer_assigned_again_loses_to_a_change_made_after_the_read(tmp_path, monkeypatch):
    # The race: this request reads version 1, another request changes the job before this one writes. Without the
    # forced write of the row, assigning the same engineer again changes nothing, skips the version check and wins.
    import main

    path = tmp_path / "maintenance.db"
    url = f"sqlite+aiosqlite:///{path}"
    migrate(url)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO jobs (room, issue, urgency, guest_in_room, status, reported_at, assigned_to, version)"
            " VALUES ('214', 'leaking tap', 'urgent', 0, 'assigned', '2026-03-27 20:00:00.000000', 'Robin Example', 1)"
        )
    real_check = main.check_move

    def competing_change_first(current, target, role):
        real_check(current, target, role)
        with closing(sqlite3.connect(path)) as other, other:
            other.execute("UPDATE jobs SET assigned_to = 'Kit Example', version = version + 1 WHERE number = 1")

    monkeypatch.setattr(main, "check_move", competing_change_first)
    move = main.Move(status="assigned", engineer="Robin Example", version=1)

    async def assign():
        engine = make_engine(url)
        try:
            async with make_sessions(engine)() as session:
                await main.move_job(session, "job-0001", move, "manager", datetime(2026, 3, 28, 9, tzinfo=UTC))
        finally:
            await engine.dispose()

    with pytest.raises(main.StaleJob):
        asyncio.run(assign())
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT assigned_to, version FROM jobs").fetchone() == ("Kit Example", 2)


def test_the_rate_limit_spaces_starts_one_interval_apart():
    clock = [100.0]

    async def sleep(seconds):
        clock[0] += seconds

    limit = RateLimit(5, clock=lambda: clock[0], sleep=sleep)

    async def four_calls():
        starts = []
        for _ in range(4):
            assert await limit.wait()
            starts.append(round(clock[0], 6))
        return starts

    assert asyncio.run(four_calls()) == [100.0, 100.2, 100.4, 100.6]


def test_a_retry_after_date_in_the_past_waits_nothing_and_one_with_no_time_zone_is_unusable():
    now = datetime(2027, 1, 1, 0, 0, 30, tzinfo=UTC)
    assert retry_after_seconds("Fri, 01 Jan 2027 00:00:00 GMT", now) == 0.0
    assert retry_after_seconds("Fri, 01 Jan 2027 00:01:00 GMT", now) == 30.0
    assert retry_after_seconds("Fri, 01 Jan 2027 00:01:00 -0000", now) is None  # "-0000": the zone is not known


def test_the_back_off_never_waits_longer_than_its_cap():
    import random

    from rota import MOST_WAIT, backoff

    class Highest(random.Random):
        def uniform(self, a, b):
            return b

    assert [backoff(attempt, Highest()) for attempt in range(1, 7)] == [0.5, 1, 2, MOST_WAIT, MOST_WAIT, MOST_WAIT]


def test_a_start_already_after_the_deadline_claims_nothing_and_does_not_wait():
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    limit = RateLimit(5, clock=lambda: 10.0, sleep=sleep)
    limit.next_start = 10.5
    assert asyncio.run(limit.wait(latest=10.2)) is False
    assert (slept, limit.next_start) == ([], 10.5)


def test_a_job_finished_at_the_very_start_of_the_day_counts_as_done_that_day(tmp_path):
    path = tmp_path / "maintenance.db"
    url = f"sqlite+aiosqlite:///{path}"
    migrate(url)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO jobs (room, issue, urgency, guest_in_room, status, reported_at, version)"
            " VALUES ('214', 'leaking tap', 'urgent', 0, 'done', '2026-12-27 20:00:00.000000', 1)"
        )
        connection.execute(  # 06:00 UTC on 28 December is 06:00 in London: the hotel day's first moment
            "INSERT INTO job_events (job_number, at, role, from_status, to_status)"
            " VALUES (1, '2026-12-28 06:00:00.000000', 'staff', 'in_progress', 'done')"
        )

    async def summary():
        engine = make_engine(url)
        async with make_sessions(engine)() as session:
            found = await daily_summary(session, date(2026, 12, 28))
        await engine.dispose()
        return found

    found = asyncio.run(summary())
    assert ([job.room for job in found.done], found.still_open) == (["214"], [])
