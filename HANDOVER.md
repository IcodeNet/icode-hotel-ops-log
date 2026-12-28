# Handover: the Acme Riverside Hotel maintenance service

For the acme-hotels team that runs and changes this service from today. It says what the service does, how to run it, how to set it up, how to keep it working, how to change its tables, and what it does not do yet.

## What the service does

Staff report a maintenance problem from the tablet app, and the service records it as a **job**: the room, the issue, the urgency, and whether a guest is in the room. The duty manager gives each job to an engineer, the engineer starts and finishes it, and every change is kept in the job's history. Each morning a summary shows what the last hotel day brought.

Every endpoint except the two health checks needs a key in the `X-API-Key` header. There are two keys: one for staff and one for the duty manager.

| Endpoint | What it does |
|---|---|
| `POST /reports` | Records a report as a new job, and answers **201 Created** with the job. With an `Idempotency-Key` header, sending the same report again gives the same job, never a second one. |
| `GET /jobs` | The open jobs, in the duty manager's order: urgent first, a guest in the room first within each urgency, then oldest first. |
| `GET /jobs/{job_id}` | One job, such as `job-0001`. |
| `PATCH /jobs/{job_id}` | Moves a job to its next status: reported, assigned, in progress, done. Only the duty manager assigns. The body carries the `version` of the job the caller read. |
| `GET /jobs/{job_id}/history` | Every change to a job, with its time and the role that made it. |
| `GET /summary/{day}` | The hotel day `day`, such as `2026-12-28`, from 06:00 to 06:00 the next morning, in UK time: what was reported, what was finished and what is still open. |
| `GET /on-shift/{day}` | The engineers on shift that day, from the staff rota system. |
| `GET /health` | Liveness: whether the process answers at all. No key needed. |
| `GET /ready` | Readiness: whether the service has started and can use its database. No key needed. |

What each answer means for a caller:

- **200 OK** and **201 Created**: it worked. 201 answers every accepted report, including a repeat sent with the same `Idempotency-Key`, which gets the job already made and makes no new one: compare the job's id, not the status, to tell a repeat.
- **401 Unauthorized**: the key is missing or wrong. The words are the same for both, on purpose.
- **403 Forbidden**: the key is right, and its role may not do this, such as staff assigning a job.
- **404 Not Found**: no job has this id.
- **409 Conflict**: the job cannot make this move (a finished job stays finished), or someone changed it after the caller read it. Read the job again, then decide again.
- **413 Content Too Large**: the body is over 16 KiB (16,384 bytes). A report is a few hundred bytes.
- **422 Unprocessable Content**: the request breaks a rule; the answer names each field and the rule, never the value sent.
- **500 Internal Server Error**: a bug. The answer gives no details; the server's own error log has them.
- **503 Service Unavailable**: the database or the rota system cannot be used right now. Try again later.

## Run it

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/). From the service's folder:

1. `uv sync` installs exactly the packages that `uv.lock` pins, into a private environment in `.venv`.
2. Set the keys (see "Configure it"), then `uv run alembic upgrade head` creates the database tables, or brings an older database up to date. Run it before every start after a new release: it does nothing when there is nothing to do.
3. `uv run python main.py check` reads the settings and checks the database. It prints `ready to start`, or each problem and how to fix it, and exits with 1.
4. `uv run uvicorn main:create_app --factory --no-access-log` starts the service on port 8000. `--no-access-log` turns off uvicorn's own line per request, because the service writes a better one.

Stop it with Ctrl+C, or the stop signal a platform sends: it finishes the requests in flight, then closes its connections.

## Configure it

The service reads environment variables, or a `.env` file in the folder it starts in. git ignores `.env`; never commit it. The service stops at start-up, naming each missing setting and never its value, when a key is missing or too short.

| Setting | What it is |
|---|---|
| `ACME_STAFF_API_KEY` | Secret. The key staff send in `X-API-Key`, at least 16 characters. |
| `ACME_MANAGER_API_KEY` | Secret. The duty manager's key, at least 16 characters, and different from the staff key. |
| `ACME_ROTA_API_KEY` | Secret. The key the staff rota system gave this service. |
| `ACME_DATABASE_URL` | Where the jobs live, such as `sqlite+aiosqlite:///maintenance.db`, a SQLite file in the folder the service starts in. Alembic reads the same variable, so the two always use the same file. Alembic does not read `.env`: set this one in the environment. |

A `.env` file looks like this, with your own values in place of the placeholders:

```text
ACME_STAFF_API_KEY=<a key of 16 characters or more>
ACME_MANAGER_API_KEY=<another key of 16 characters or more>
ACME_ROTA_API_KEY=<the rota system's key for this service>
```

To change a key, set the new value and restart the service; callers with the old key get 401 Unauthorized from then on.

## Operate it

- **Health checks.** Point the platform's liveness probe at `/health` and its readiness probe at `/ready`. `/health` answers 200 OK while the process runs. `/ready` answers 503 Service Unavailable before start-up is done and whenever the database cannot be read within one second (see Known limits: a lock held by another program can make it slower): when the file cannot be opened, a table is missing, or another program holds a lock on it. A `/ready` that stays at 503 while `/health` is fine points at the database. `/ready` reads the `jobs` table only: a missing `job_events` table, for example, still answers 200 while history requests and changes to jobs fail, so `python main.py check` is the full check of the tables.
- **Before a start.** `python main.py check` says what is wrong with the database before the service starts, in words: it cannot be opened, it is behind the code's newest migration, or its tables differ from the models.
- **Logs.** The service writes one JSON object per line on standard output: one `request` line per request, with the method, the route, the status and the time taken in milliseconds, and lines such as `job_reported`, `job_moved`, `report_repeated`, `database_failed` and `rota_failed`. The lines never hold an issue's text, an engineer's name, a key or a query string. uvicorn's own error lines for a 500 can hold an error's message, so keep them in a store with tight access.
- **Finding one request.** Every answer carries `X-Request-ID`. When someone reports a problem, ask for that id: every log line of that request has it. A caller may send its own plain id, and the service keeps it.
- **Backups.** The database is one file. Copy it with SQLite's own backup, `sqlite3 maintenance.db ".backup backup.db"`, which is safe while the service runs; copying the file with `cp` while it is written can give a broken copy.

## Change the schema

The tables come from the migrations in `migrations/versions/`, applied in order by Alembic. Never change a table by hand, and never edit a migration that a database has already run: add a new one.

1. Change the models in `main.py`, such as a new column on `JobRecord`.
2. `uv run alembic revision --autogenerate -m "what changes"` writes a new migration by comparing the models with the database. Read it before you keep it: Alembic cannot see every change, such as a renamed column, which it writes as a drop and an add, losing the data.
3. A new column on a table that has rows must be allowed to be empty, or have a server default, as migration 0004 gives `version`.
4. `uv run alembic upgrade head` applies it; `uv run alembic check` then says whether the database matches the models, and the CI workflow runs both on every change.
5. `uv run alembic downgrade -1` undoes the newest migration, for a release you take back. Downgrading can drop data, such as a column's values, so take a backup first.

## Known limits

- One copy of the service, on one machine: SQLite lets one writer in at a time and lives in one file. More copies, or a busier hotel, need a database server such as PostgreSQL. SQLAlchemy and the migrations carry over, with a new `ACME_DATABASE_URL` and a driver, and one code change: `make_engine` runs SQLite's `PRAGMA foreign_keys=ON` on every connection, which PostgreSQL does not understand and does not need, so it must run only for SQLite.
- A key says which role a caller has, not which person: anyone with the staff key can finish any job. Signing in each person, with OAuth 2.0 tokens, is the next step.
- Idempotency keys are kept with their jobs for ever; a busier service would forget them after a day or so.
- A report repeated with its key gets the job as it is now, not the first answer itself: a repeat after the duty manager has assigned the job shows it assigned. The IETF draft on the header keeps the first answer.
- A report's fingerprint covers every field of the report. A release that adds a field with a default changes every fingerprint, so a retry sent across that release is refused with 422 Unprocessable Content as a reused key.
- The summary reads every job reported before the day's end, which is fine for a few thousand jobs and slow for millions.
- A database upgraded to [migration 0004](migrations/versions/0004_versions_and_history.py) (the one that gives each job a version number and a history of its changes) from an older one has no history for the jobs it already held: their history is empty, and a job finished before the upgrade has no finishing time. The daily summary leaves such a job out of both "done" and "still open", rather than guess when it finished; a job still open at the upgrade stays in "still open" as before.
- `/ready` promises an answer within one second, but when another program holds a lock on the database file, closing the readiness check's connection can wait for SQLite's busy timeout, about five seconds. Give the platform's readiness probe a timeout of at least six seconds, or keep other programs off the file.
- The rota client spaces calls by the start times it reserves, at most 5 a second. When the service is so busy that several waiting calls wake late together, they can start at once, a few more than 5 in that second.
- Downgrading past migration 0004 (versions and history) drops every job's version and history, and upgrading again starts every version at 1. A caller still holding a version it read before the downgrade can then make a change that should have been refused as out of date. After a downgrade and upgrade, tell callers to read every job again before changing it.
- Reports come from the tablet app's form. A free-text or voice report turned into a job by a language model is the work of the next course, [Calling frontier models in production](https://github.com/IcodeNet/icode-course-fde-models).
