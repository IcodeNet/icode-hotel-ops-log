"""The service's own tests, as the customer's team keeps them: the API of Modules 5 and 6, end to end, in memory.

Every test migrates its own database file in pytest's tmp_path and calls the service through httpx.ASGITransport,
with the settings, the session factory, the clock and the rota system replaced by app.dependency_overrides. The
rota system is a fake behind httpx.MockTransport (step 3.2). No test reaches the network. The CI workflow runs these
tests with a coverage floor.
"""

import asyncio
import io
import json
from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr

from main import (
    DATABASE_DOWN,
    KEY_FOR_REPEATS,
    KEY_HEADER,
    KEY_REUSED,
    NO_KEY,
    NO_SUCH_JOB,
    ONLY_THE_MANAGER,
    STALE,
    RateLimit,
    RotaService,
    Settings,
    configure_logging,
    create_app,
    current_revision,
    drift,
    get_now,
    get_rota,
    get_sessions,
    get_settings,
    load_settings,
    make_engine,
    make_sessions,
    migrate,
    newest_revision,
    rota_client,
)
from web import BROKEN, MAX_BODY, REQUEST_ID_HEADER

STAFF = "staff-key-0123456789"
MANAGER = "manager-key-0123456789"
SETTINGS = Settings(
    staff_api_key=SecretStr(STAFF), manager_api_key=SecretStr(MANAGER), rota_api_key=SecretStr("rota-test-key")
)
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
GOOD = {"room": "214", "issue": "leaking tap in the bathroom", "urgency": "urgent"}
# Words that stand for a guest's name: they must never come back in an answer or a log line.
SECRET = "Ms A. Example"


class FakeRota:
    """A fake rota system: each status in `answers` in turn, then 200 OK with Robin, an engineer, on shift."""

    def __init__(self):
        self.answers = []

    def __call__(self, request):
        if self.answers:
            return httpx.Response(self.answers.pop(0))
        on_shift = [{"name": "Robin Example", "role": "engineer"}, {"name": "Sam Example", "role": "housekeeping"}]
        return httpx.Response(200, json={"day": request.url.params["day"], "on_shift": on_shift})


async def no_wait(seconds):
    """A sleep that does not wait, for the rate limit and the retries."""


@pytest.fixture
def lines():
    stream = io.StringIO()
    configure_logging(stream)
    return lambda: [json.loads(line) for line in stream.getvalue().splitlines()]


@pytest.fixture
def url(tmp_path):
    address = f"sqlite+aiosqlite:///{tmp_path / 'maintenance.db'}"
    migrate(address)
    return address


@pytest.fixture
def rota():
    return FakeRota()


@pytest.fixture
def send(url, rota):
    """send(*requests): each (method, path, key, keyword arguments for httpx) to one new service, in order."""

    def run_all(*requests, database=url):
        async def run():
            engine = make_engine(database)
            client = rota_client(SETTINGS.rota_api_key, transport=httpx.MockTransport(rota))
            app = create_app()
            app.dependency_overrides[get_settings] = lambda: SETTINGS
            app.dependency_overrides[get_sessions] = lambda: make_sessions(engine)
            app.dependency_overrides[get_now] = lambda: NOW
            app.dependency_overrides[get_rota] = lambda: RotaService(
                client, RateLimit(5.0, sleep=no_wait), sleep=no_wait
            )
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            try:
                async with httpx.AsyncClient(transport=transport, base_url="http://test.acme-hotels.test") as service:
                    answers = []
                    for method, path, key, options in requests:
                        headers = {KEY_HEADER: key} if key is not None else {}
                        headers.update(options.pop("headers", {}))
                        answers.append(await service.request(method, path, headers=headers, **options))
                    return answers
            finally:
                await client.aclose()
                await engine.dispose()

        return asyncio.run(run())

    return run_all


def report(key=STAFF, **changes):
    return ("POST", "/reports", key, {"json": {**GOOD, **changes}})


def move(body, key=MANAGER, job="job-0001"):
    return ("PATCH", f"/jobs/{job}", key, {"json": body})


ASSIGN = {"status": "assigned", "engineer": "Robin Example", "version": 1}


# Reports and jobs.


def test_a_report_becomes_a_job(send):
    made, found = send(report(guest_in_room=True), ("GET", "/jobs/job-0001", STAFF, {}))
    assert (made.status_code, made.headers["Location"]) == (201, "/jobs/job-0001")
    assert found.json() == {
        "id": "job-0001",
        "status": "reported",
        "room": "214",
        "issue": "leaking tap in the bathroom",
        "urgency": "urgent",
        "guest_in_room": True,
        "assigned_to": None,
        "version": 1,
    }


def test_a_job_that_does_not_exist_is_404(send):
    [response] = send(("GET", "/jobs/job-0042", STAFF, {}))
    assert (response.status_code, response.json()) == (404, {"detail": NO_SUCH_JOB})


def test_a_bad_report_is_422_and_never_repeats_the_input(send):
    [response] = send(report(room=SECRET))
    assert response.status_code == 422
    assert SECRET not in response.text


def test_a_request_without_a_valid_key_is_401(send):
    missing, wrong = send(("GET", "/jobs", None, {}), ("GET", "/jobs", "a-wrong-key-0123456789", {}))
    assert [(answer.status_code, answer.json()) for answer in (missing, wrong)] == [(401, {"detail": NO_KEY})] * 2


def test_a_body_over_the_limit_is_413(send):
    body = b"{" + b" " * MAX_BODY + b"}"
    [response] = send(("POST", "/reports", STAFF, {"content": body, "headers": {"Content-Type": "application/json"}}))
    assert response.status_code == 413


def test_a_repeated_report_makes_one_job_and_a_reused_key_is_422(send):
    once = {"headers": {KEY_FOR_REPEATS: "f68aba57-e8b0-422a-8e5a-f227ea49df54"}}
    first, again, other, queue = send(
        ("POST", "/reports", STAFF, {"json": GOOD, **once}),
        ("POST", "/reports", STAFF, {"json": GOOD, **once}),
        ("POST", "/reports", STAFF, {"json": {**GOOD, "room": "215"}, **once}),
        ("GET", "/jobs", STAFF, {}),
    )
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.json() == first.json()
    assert other.json() == {"errors": [{"field": KEY_FOR_REPEATS, "problem": KEY_REUSED}]}
    assert len(queue.json()["jobs"]) == 1


def test_the_queue_is_in_the_duty_managers_order(send):
    *_, queue = send(
        report(urgency="low"), report(urgency="urgent"), report(guest_in_room=True), ("GET", "/jobs", STAFF, {})
    )
    assert [job["id"] for job in queue.json()["jobs"]] == ["job-0003", "job-0002", "job-0001"]


# Moves, permissions and versions.


def test_the_life_of_a_job(send):
    *answers, history = send(
        report(),
        move(ASSIGN),
        move({"status": "in_progress", "version": 2}, key=STAFF),
        move({"status": "done", "version": 3}, key=STAFF),
        ("GET", "/jobs/job-0001/history", STAFF, {}),
    )
    assert [answer.status_code for answer in answers] == [201, 200, 200, 200]
    assert [event["to_status"] for event in history.json()["events"]] == ["reported", "assigned", "in_progress", "done"]


def test_staff_cannot_assign_a_wrong_move_conflicts_and_an_old_version_is_stale(send):
    _, forbidden, wrong, assigned, stale = send(
        report(),
        move(ASSIGN, key=STAFF),
        move({"status": "done", "version": 1}),
        move(ASSIGN),
        move({**ASSIGN, "engineer": "Kit Example"}),
    )
    assert (forbidden.status_code, forbidden.json()) == (403, {"detail": ONLY_THE_MANAGER})
    assert (wrong.status_code, wrong.json()) == (409, {"detail": "a job that is reported cannot become done"})
    assert assigned.status_code == 200
    assert (stale.status_code, stale.json()) == (409, {"detail": STALE})


def test_moves_and_history_of_a_job_that_does_not_exist_are_404(send):
    moved, history = send(move(ASSIGN, job="job-0042"), ("GET", "/jobs/job-0042/history", STAFF, {}))
    assert (moved.status_code, history.status_code) == (404, 404)


# The summary and the rota system.


def test_the_daily_summary_shows_what_is_still_open(send):
    _, summary = send(report(), ("GET", "/summary/2026-12-28", MANAGER, {}))
    reply = summary.json()
    assert (reply["hours"], [job["id"] for job in reply["still_open"]]) == (24, ["job-0001"])


def test_on_shift_asks_the_rota_system_for_engineers(send):
    [response] = send(("GET", "/on-shift/2026-12-28", STAFF, {}))
    assert response.json() == {"day": "2026-12-28", "engineers": ["Robin Example"]}


def test_a_rota_system_that_refuses_us_is_503_with_the_reason(send, rota):
    rota.answers = [401]
    [response] = send(("GET", "/on-shift/2026-12-28", STAFF, {}))
    assert (response.status_code, response.json()) == (503, {"detail": "the rota system refused our key"})


# Failures, logs and health.


def test_a_database_that_cannot_be_used_is_503(send, tmp_path):
    [response] = send(report(), database=f"sqlite+aiosqlite:///{tmp_path / 'nowhere' / 'maintenance.db'}")
    assert (response.status_code, response.json()) == (503, {"detail": DATABASE_DOWN})


def test_an_unexpected_error_is_500_with_the_same_few_words(send, url, monkeypatch, lines):
    import main

    async def broken(*args, **kwargs):
        raise RuntimeError(f"guest {SECRET}")

    monkeypatch.setattr(main, "find_job", broken)
    [response] = send(("GET", "/jobs/job-0001", STAFF, {}))
    assert (response.status_code, response.json()) == (500, {"detail": BROKEN})
    assert response.headers[REQUEST_ID_HEADER]
    assert SECRET not in json.dumps(lines())


def test_every_request_is_one_log_line_with_its_id(send, lines):
    [response] = send(report())
    [line] = [line for line in lines() if line["event"] == "request"]
    assert (line["path"], line["status"], line["request_id"]) == ("/reports", 201, response.headers[REQUEST_ID_HEADER])


def test_health_and_ready_follow_the_lifespan(url, tmp_path, monkeypatch, lines):
    monkeypatch.chdir(tmp_path)
    for name, value in (("STAFF_API_KEY", STAFF), ("MANAGER_API_KEY", MANAGER), ("ROTA_API_KEY", "rota-test-key")):
        monkeypatch.setenv(f"ACME_{name}", value)
    monkeypatch.setenv("ACME_DATABASE_URL", url)
    app = create_app()

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test.acme-hotels.test") as client:
            before = (await client.get("/ready")).status_code
            async with app.router.lifespan_context(app):
                during = (await client.get("/ready")).status_code
                alive = (await client.get("/health")).status_code
            after = (await client.get("/ready")).status_code
            return before, during, alive, after

    assert asyncio.run(run()) == (503, 200, 200, 503)


# Start-up and the schema.


def test_start_up_stops_with_the_names_of_the_missing_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("STAFF_API_KEY", "MANAGER_API_KEY", "ROTA_API_KEY"):
        monkeypatch.delenv(f"ACME_{name}", raising=False)
    with pytest.raises(SystemExit) as stopped:
        load_settings()
    assert str(stopped.value) == (
        "The service cannot start: set ACME_MANAGER_API_KEY, ACME_ROTA_API_KEY, ACME_STAFF_API_KEY (step 2.3)"
    )


def test_start_up_stops_when_the_two_keys_are_the_same(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name, value in (("STAFF_API_KEY", STAFF), ("MANAGER_API_KEY", STAFF), ("ROTA_API_KEY", "rota-test-key")):
        monkeypatch.setenv(f"ACME_{name}", value)
    with pytest.raises(SystemExit, match="two different keys"):
        load_settings()


def test_ready_is_503_while_the_database_has_no_tables(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name, value in (("STAFF_API_KEY", STAFF), ("MANAGER_API_KEY", MANAGER), ("ROTA_API_KEY", "rota-test-key")):
        monkeypatch.setenv(f"ACME_{name}", value)
    monkeypatch.setenv("ACME_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'empty.db'}")
    app = create_app()

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test.acme-hotels.test") as client:
            async with app.router.lifespan_context(app):
                return (await client.get("/ready")).json()

    assert asyncio.run(run()) == {"status": "not ready"}


def test_a_migrated_database_is_at_the_newest_revision_and_matches_the_models(url):
    assert asyncio.run(current_revision(url)) == newest_revision()
    assert asyncio.run(drift(url)) == []
