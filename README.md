# Hotel housekeeping and maintenance log

An [iCode.net](https://icode.net) portfolio project for **hotels**.

**The goal:** a small, tested service that a hotel's own team can run, change and trust, so that no maintenance job is lost or done twice.

**What it does:** staff report a problem from a tablet, and the service records it as a job: the room, the issue, the urgency, and whether a guest is in the room. The duty manager gives each job to an engineer, the engineer starts and finishes it, and every change is kept in the job's history. Each morning a summary shows what the last hotel day brought, in the hotel's own time zone. A report that breaks a rule, such as a room that does not exist, is refused with an answer that names each field and the rule, never the value sent.

**Why:** hotel staff report broken things on paper and in chat, and jobs get lost or done twice. A service with validation, permissions, an audit trail, tests, CI and a written handover is what a customer's team can take over and keep running after the engineer leaves.

The hotel is the Acme Riverside Hotel, part of acme-hotels, an invented hotel group. Every room, report, engineer and key in this repository is made up, and the staff rota system it calls does not exist.

## The course that builds it

This is the capstone of [course 1, Production Python for AI engineers](https://github.com/IcodeNet/icode-course-fde-python), the first course of the forward deployed AI engineer track. The service is built step by step in [Module 6, the acme-hotels maintenance log](https://github.com/IcodeNet/icode-course-fde-python/blob/main/course/exercises/60/README.md), on the API of Module 5. The code here is the reviewed solution of the module's last step, [6.8, Delivery: a pre-flight check, a CI workflow and a handover note](https://github.com/IcodeNet/icode-course-fde-python/blob/main/course/exercises/67/README.md), laid out as that step says the service lives in its own repository. This repository carries it on as a standalone project that a business can run.

## What is in it

| File | What it holds |
|---|---|
| [`main.py`](main.py) | The service: the job tables (SQLAlchemy 2 on SQLite), the endpoints (FastAPI), statuses and permissions, idempotency keys kept in the database, optimistic locking (a version number on each job, so two managers never overwrite each other's change), the audit trail, the daily summary, and the pre-flight check |
| [`web.py`](web.py) | The parts every request shares: the report model and its rules, safe error replies, the body size limit, the request id and one JSON log line per request |
| [`rota.py`](rota.py) | The client for the staff rota system: timeouts, a rate limit, retries with back-off and a deadline |
| [`migrations/`](migrations) | The four Alembic migrations that build the tables, in order |
| [`HANDOVER.md`](HANDOVER.md) | The handover note for the team that runs the service: every endpoint and status, how to run, configure and operate it, how to change its tables, and its known limits |
| [`test_main.py`](test_main.py), [`test_service.py`](test_service.py) | The tests of step 6.8 (the pre-flight check, the CI workflow, and the handover note checked against the code), and the service's own tests of the API of Modules 5 and 6, end to end, in memory |
| [`test_upgrade.py`](test_upgrade.py) | Tests of the changes since the course, below, and of a few rules an independent review found untested |
| [`test_summary.py`](test_summary.py) | Course step 6.7's tests of the daily summary, carried in after review |
| [`.github/workflows/ci.yml`](.github/workflows/ci.yml) | Every check on every push and pull request |

## Run it

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/IcodeNet/icode-hotel-ops-log.git
cd icode-hotel-ops-log
uv sync --locked             # installs exactly what uv.lock pins, into .venv
uv run python main.py        # a demonstration in memory: a report sent twice, an assignment, and a second assignment on an old version
```

To run the service itself, set its keys (in the environment, or a `.env` file that git ignores), create the tables, check, and start:

```sh
export ACME_STAFF_API_KEY=<a key of 16 characters or more>
export ACME_MANAGER_API_KEY=<another key of 16 characters or more>
export ACME_ROTA_API_KEY=<the rota system's key for this service>
export ACME_DATABASE_URL=sqlite+aiosqlite:///maintenance.db

uv run alembic upgrade head                                  # creates the tables, or brings them up to date
uv run python main.py check                                  # "ready to start", or each problem and how to fix it
uv run uvicorn main:create_app --factory --no-access-log     # the service on http://127.0.0.1:8000, with its own /docs page
```

[HANDOVER.md](HANDOVER.md) says what each setting, endpoint and answer means, and how to operate the service.

## Test it

The same checks the CI runs, offline:

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy main.py                                          # types, in strict mode
ACME_DATABASE_URL=sqlite+aiosqlite:///ci.db uv run alembic upgrade head
ACME_DATABASE_URL=sqlite+aiosqlite:///ci.db uv run alembic check       # the migrations build the tables the models describe
uv run pytest --cov=main --cov=web --cov-fail-under=85       # every test, with a coverage floor
```

No test reaches the network. The rota system is played by a fake behind the real client (`httpx.MockTransport`), and every test database is a file in pytest's temporary folder. Some tests read [HANDOVER.md](HANDOVER.md) and the CI workflow and check them against the code, so the handover cannot fall behind it.

## Changes since the course

A review of this repository found cases that the course's data never reaches. This repository fixes them, with a test for each in [`test_upgrade.py`](test_upgrade.py). [Course 1](https://github.com/IcodeNet/icode-course-fde-python) has the same fixes, each tested in the step it belongs to, so this list says what the review added, not where the code and the course differ:

- A job finished before [migration 0004](migrations/versions/0004_versions_and_history.py) (the one that gives each job a version number and a history of its changes) has no finishing event. The daily summary counts it in neither "done" nor "still open", rather than as still open for ever.
- A job id whose number is too large for SQLite (above 2^63 - 1), or too long for Python to read as a number, names no job, so the answer is 404 Not Found, not a 500.
- Every accepted move writes the job's row, even when nothing in it changes (the same engineer assigned again), so the version check always runs. A test makes the race happen offline: another change is committed between this request's read and its write, and the request gets 409 Conflict (`test_the_same_engineer_assigned_again_loses_to_a_change_made_after_the_read`).
- The rota system's address is `https://`, so its key never travels in clear text.
- A `Retry-After` date with a year too large for Python is no usable header, instead of an error.
- A rate-limit wait that wakes after the retries' deadline does not start the call.
- CI pins uv 0.14.0, the release the course installs, so `uv sync --locked` reads uv.lock as it was written.
- HANDOVER.md says that a repeated report also answers 201 Created, that `/ready` reads only the `jobs` table, what moving to PostgreSQL needs in code, how jobs from before migration 0004 show in the summary and history, and three limits found in review and not fixed: the readiness check under a held lock, the rota spacing when calls wake late, and versions after a downgrade and upgrade.

## Where it fits

It is project 5 in iCode's hotels portfolio, and the engineering under every later project of the track:

- [Course 2, Calling frontier models in production](https://github.com/IcodeNet/icode-course-fde-models) reuses its validation, test fakes, retry and limit code and the shape of the service. Its capstone is [icode-hotel-guest-assistant](https://github.com/IcodeNet/icode-hotel-guest-assistant).
- [Course 5, Eval gates and production monitoring](https://github.com/IcodeNet/icode-course-fde-evals) gates AI systems in CI. Its capstone is [icode-logistics-quality-gate](https://github.com/IcodeNet/icode-logistics-quality-gate).
- [Course 8, The field engagement capstone](https://github.com/IcodeNet/icode-course-fde-capstone) builds a whole engagement from these parts. Its capstone is [icode-travel-supplier-extractor](https://github.com/IcodeNet/icode-travel-supplier-extractor).

## Licence

Free to use and learn from, not to copy or resell: see [LICENSE](LICENSE). The code uses third-party libraries under their own licences.

## About iCode.net

iCode.net Limited is an AI agency that builds and tests AI systems for businesses, from small firms to councils, law firms and hotels. Registered in England, company number 06249773. To have the iCode.net team build a service like this for your hotel, write to byron@icode.net.
