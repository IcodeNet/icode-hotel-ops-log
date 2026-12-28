"""Tests from course 1's step 6.7 (course/exercises/66), carried in after review: the daily summary of one hotel day,
from 06:00 to 06:00, with times stored in UTC and shown in the hotel's time zone, Europe/London, on ordinary days and
on the two days a year the clocks change.

Every test migrates its own database file in pytest's tmp_path and calls the service in memory through
httpx.ASGITransport, with a clock that the test sets before each call. No test reaches the network.
"""

import asyncio
from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import SecretStr

from main import (
    KEY_HEADER,
    NO_KEY,
    Settings,
    create_app,
    get_now,
    get_rota,
    get_sessions,
    get_settings,
    hotel_day,
    in_hotel_time,
    make_engine,
    make_sessions,
    migrate,
)

STAFF = "staff-key-0123456789"
MANAGER = "manager-key-0123456789"
SETTINGS = Settings(
    staff_api_key=SecretStr(STAFF), manager_api_key=SecretStr(MANAGER), rota_api_key=SecretStr("rota-spec-key")
)


def utc(*parts):
    return datetime(*parts, tzinfo=UTC)


@pytest.fixture
def url(tmp_path):
    address = f"sqlite+aiosqlite:///{tmp_path / 'maintenance.db'}"
    migrate(address)
    return address


# The hotel day.


@pytest.mark.parametrize(
    ("day", "starts", "ends"),
    [
        (date(2026, 12, 28), utc(2026, 12, 28, 6), utc(2026, 12, 29, 6)),
        (date(2026, 7, 14), utc(2026, 7, 14, 5), utc(2026, 7, 15, 5)),
        (date(2026, 3, 28), utc(2026, 3, 28, 6), utc(2026, 3, 29, 5)),
        (date(2026, 3, 29), utc(2026, 3, 29, 5), utc(2026, 3, 30, 5)),
        (date(2026, 10, 24), utc(2026, 10, 24, 5), utc(2026, 10, 25, 6)),
    ],
    ids=["winter", "summer", "clocks-go-forward-overnight", "first-summer-day", "clocks-go-back-overnight"],
)
def test_a_hotel_day_runs_from_six_to_six_in_the_hotels_time(day, starts, ends):
    assert hotel_day(day) == (starts, ends)
    assert all(moment.tzinfo is UTC for moment in hotel_day(day))


def test_one_clock_reading_can_be_two_moments_when_the_clocks_go_back():
    # On 25 October 2026 the clocks go back at 02:00 BST, so 01:30 comes twice. UTC tells the two apart.
    first, second = in_hotel_time(utc(2026, 10, 25, 0, 30)), in_hotel_time(utc(2026, 10, 25, 1, 30))
    assert (first.hour, first.minute) == (second.hour, second.minute) == (1, 30)
    assert first.isoformat() == "2026-10-25T01:30:00+01:00"
    assert second.isoformat() == "2026-10-25T01:30:00+00:00"


# The summary through the service.


class Hotel:
    """The service on one database, with a clock the test sets: `at` is the time every next call sees as now."""

    def __init__(self, url):
        self.url = url
        self.at = utc(2026, 12, 28, 9)

    def run(self, *steps):
        """Each step is (time, method, path, key, JSON body or None); return the answers."""

        async def go():
            engine = make_engine(self.url)
            app = create_app()
            app.dependency_overrides[get_settings] = lambda: SETTINGS
            app.dependency_overrides[get_sessions] = lambda: make_sessions(engine)
            app.dependency_overrides[get_now] = lambda: self.at
            app.dependency_overrides[get_rota] = lambda: None
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            try:
                async with httpx.AsyncClient(transport=transport, base_url="http://spec.test") as client:
                    answers = []
                    for at, method, path, key, body in steps:
                        self.at = at
                        options = {"json": body} if body is not None else {}
                        answers.append(await client.request(method, path, headers={KEY_HEADER: key}, **options))
                    return answers
            finally:
                await engine.dispose()

        return asyncio.run(go())

    def report(self, at, room="214", urgency="urgent", guest=False):
        body = {"room": room, "issue": "leaking tap in the bathroom", "urgency": urgency, "guest_in_room": guest}
        [answer] = self.run((at, "POST", "/reports", STAFF, body))
        assert answer.status_code == 201
        return answer.json()["id"]

    def finish(self, job, at):
        steps = [
            (at, "PATCH", f"/jobs/{job}", MANAGER, {"status": "assigned", "engineer": "Robin Example", "version": 1}),
            (at, "PATCH", f"/jobs/{job}", STAFF, {"status": "in_progress", "version": 2}),
            (at, "PATCH", f"/jobs/{job}", STAFF, {"status": "done", "version": 3}),
        ]
        assert [answer.status_code for answer in self.run(*steps)] == [200, 200, 200]

    def summary(self, day, key=STAFF):
        [answer] = self.run((self.at, "GET", f"/summary/{day}", key, None))
        return answer


def ids(jobs):
    return [job["id"] for job in jobs]


def test_a_report_in_the_night_belongs_to_the_day_the_night_shift_started(url):
    hotel = Hotel(url)
    evening = hotel.report(utc(2026, 12, 28, 23, 30))
    night = hotel.report(utc(2026, 12, 29, 2, 0))
    morning = hotel.report(utc(2026, 12, 29, 6, 0))
    assert ids(hotel.summary("2026-12-28").json()["reported"]) == [evening, night]
    assert ids(hotel.summary("2026-12-29").json()["reported"]) == [morning]


def test_a_report_after_six_on_the_morning_the_clocks_go_forward_is_that_days(url):
    # 05:30 UTC is 06:30 BST on 29 March 2026. Adding 24 hours to the start of 28 March would end that day at
    # 06:00 UTC, and put this report on the wrong day.
    hotel = Hotel(url)
    job = hotel.report(utc(2026, 3, 29, 5, 30))
    assert ids(hotel.summary("2026-03-28").json()["reported"]) == []
    assert ids(hotel.summary("2026-03-29").json()["reported"]) == [job]


def test_the_summary_gives_the_day_its_length_and_its_ends_in_the_hotels_time(url):
    hotel = Hotel(url)
    reply = hotel.summary("2026-10-24").json()
    assert {key: reply[key] for key in ("day", "starts", "ends", "hours")} == {
        "day": "2026-10-24",
        "starts": "2026-10-24T06:00:00+01:00",
        "ends": "2026-10-25T06:00:00Z",
        "hours": 25,
    }
    assert hotel.summary("2026-03-28").json()["hours"] == 23
    assert hotel.summary("2026-12-28").json()["hours"] == 24


def test_times_are_shown_in_the_hotels_time(url):
    hotel = Hotel(url)
    hotel.report(utc(2026, 7, 14, 8, 15))
    [job] = hotel.summary("2026-07-14").json()["reported"]
    assert job["reported_at"] == "2026-07-14T09:15:00+01:00"


def test_done_and_still_open_follow_the_audit_trail(url):
    hotel = Hotel(url)
    finished = hotel.report(utc(2026, 12, 28, 7, 0))
    waiting = hotel.report(utc(2026, 12, 28, 8, 0))
    tomorrow = hotel.report(utc(2026, 12, 28, 9, 0))
    hotel.finish(finished, utc(2026, 12, 28, 11, 0))
    hotel.finish(tomorrow, utc(2026, 12, 29, 7, 0))
    reply = hotel.summary("2026-12-28").json()
    assert ids(reply["reported"]) == [finished, waiting, tomorrow]
    assert ids(reply["done"]) == [finished]
    assert reply["done"][0]["done_at"] == "2026-12-28T11:00:00Z"
    assert ids(reply["still_open"]) == [waiting, tomorrow]
    later = hotel.summary("2026-12-29").json()
    assert (ids(later["reported"]), ids(later["done"]), ids(later["still_open"])) == ([], [tomorrow], [waiting])


def test_still_open_comes_in_the_duty_managers_order(url):
    hotel = Hotel(url)
    low = hotel.report(utc(2026, 12, 28, 7, 0), urgency="low")
    urgent = hotel.report(utc(2026, 12, 28, 8, 0), urgency="urgent")
    guest = hotel.report(utc(2026, 12, 28, 9, 0), urgency="urgent", guest=True)
    normal = hotel.report(utc(2026, 12, 28, 10, 0), urgency="normal")
    assert ids(hotel.summary("2026-12-28").json()["still_open"]) == [guest, urgent, normal, low]


def test_jobs_from_after_the_day_are_left_out(url):
    hotel = Hotel(url)
    hotel.report(utc(2026, 12, 30, 9, 0))
    reply = hotel.summary("2026-12-28").json()
    assert (reply["reported"], reply["done"], reply["still_open"]) == ([], [], [])


def test_the_summary_needs_a_key_and_a_date(url):
    hotel = Hotel(url)
    assert hotel.summary("2026-12-28", key=MANAGER).status_code == 200
    refused = hotel.summary("2026-12-28", key="a-wrong-key-0123456789")
    assert (refused.status_code, refused.json()) == (401, {"detail": NO_KEY})
    assert hotel.summary("28-12-2026").status_code == 422
