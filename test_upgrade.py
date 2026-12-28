"""Edge cases found in review after the service left the course, each with the fix this repository makes.

The tests of the course's step 6.8 are in test_main.py and test_service.py; these cover cases the course never meets.
"""

import asyncio
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime

import httpx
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
