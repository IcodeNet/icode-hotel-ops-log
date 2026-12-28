"""Tests for step 6.8: the delivery. A pre-flight check for the team that runs the service, a CI workflow that runs
every check on every change, and a handover note that the customer's team can work from.

The workflow is read as YAML, as GitHub reads it; the handover is read as Markdown headings and checked against the
service itself, so it cannot fall behind the code. ruff and mypy run on this folder as the workflow runs them, with
the course's own tools. No test reaches the network.
"""

import asyncio
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from main import (
    BEHIND,
    CANNOT_OPEN,
    DRIFTED,
    Settings,
    check,
    create_app,
    migrate,
    newest_revision,
    preflight,
)

HERE = Path(__file__).resolve().parent
# The workflow, where you write it in this step, or where it goes in the service's own repository (step 6.8's "Take it
# with you"): the tests read whichever exists, so they pass in both places.
WORKFLOW = next(
    (path for path in (HERE / "ci.yml", HERE / ".github" / "workflows" / "ci.yml") if path.exists()), HERE / "ci.yml"
)
HANDOVER = HERE / "HANDOVER.md"


@pytest.fixture
def path(tmp_path):
    return tmp_path / "maintenance.db"


@pytest.fixture
def url(path):
    return f"sqlite+aiosqlite:///{path}"


# The pre-flight check.


def test_a_migrated_database_has_no_problems(url):
    migrate(url)
    assert asyncio.run(preflight(url)) == []


def test_a_database_that_cannot_be_opened_says_so_and_nothing_more(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'no-such-folder' / 'maintenance.db'}"
    assert asyncio.run(preflight(url)) == [CANNOT_OPEN]


def test_a_database_nobody_has_migrated_is_behind(url):
    assert asyncio.run(preflight(url)) == [BEHIND.format(current="none", newest=newest_revision())]


def test_a_database_one_migration_behind_names_both_revisions(url):
    migrate(url, to="0003")
    assert asyncio.run(preflight(url)) == [BEHIND.format(current="0003", newest=newest_revision())]


def test_a_table_changed_by_hand_is_drift(url, path):
    migrate(url)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("ALTER TABLE jobs ADD COLUMN notes TEXT")
    assert asyncio.run(preflight(url)) == [DRIFTED.format(count=1)]


def test_the_check_command_gives_the_exit_code_and_the_words(url, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for name, value in (("STAFF", "staff-key-0123456789"), ("MANAGER", "manager-key-0123456789")):
        monkeypatch.setenv(f"ACME_{name}_API_KEY", value)
    monkeypatch.setenv("ACME_ROTA_API_KEY", "rota-test-key")
    monkeypatch.setenv("ACME_DATABASE_URL", url)
    assert check() == 1
    assert "problem: the database is at revision none" in capsys.readouterr().out
    migrate(url)
    assert check() == 0
    assert capsys.readouterr().out.startswith("ready to start")


# The CI workflow.


def workflow():
    assert WORKFLOW.exists(), "write the workflow in ci.yml, in this folder"
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "ci.yml must be a YAML mapping, with name, on and jobs"
    return data


def runs():
    """Every `run:` command of every step of every job, one line each."""
    commands = []
    for job in workflow().get("jobs", {}).values():
        for step in job.get("steps", []):
            commands += [line.strip() for line in str(step.get("run", "")).splitlines() if line.strip()]
    return commands


def uses():
    return [step.get("uses", "") for job in workflow().get("jobs", {}).values() for step in job.get("steps", [])]


def test_the_workflow_runs_on_every_push_and_pull_request():
    # YAML 1.1, which PyYAML follows as GitHub does, reads a bare `on` as the value true.
    triggers = workflow().get("on", workflow().get(True))
    assert triggers is not None, "say when the workflow runs, with on:"
    names = [triggers] if isinstance(triggers, str) else list(triggers)
    assert {"push", "pull_request"} <= set(names)


def test_the_workflow_only_reads_the_repository_and_has_a_time_limit():
    data = workflow()
    assert data.get("permissions") == {"contents": "read"}, "give the workflow's token read access only"
    for name, job in data["jobs"].items():
        assert isinstance(job.get("timeout-minutes"), int), f"give job {name} a timeout-minutes"
        assert job["timeout-minutes"] <= 15, f"job {name}: a check that takes longer than 15 minutes is stuck"


def test_the_workflow_checks_out_the_code_and_installs_uv_from_pinned_actions():
    steps = uses()
    for action in ("actions/checkout", "astral-sh/setup-uv"):
        found = [step for step in steps if step.startswith(f"{action}@")]
        assert len(found) == 1, f"use {action} once"
        pin = found[0].split("@", 1)[1]
        assert re.fullmatch(r"v\d+(\.\d+)*|[0-9a-f]{40}", pin), f"pin {action} to a release (@v7) or a commit"


@pytest.mark.parametrize(
    "command",
    [
        "uv sync --locked",
        "uv run ruff check",
        "uv run ruff format --check",
        "uv run mypy main.py",
        "uv run alembic upgrade head",
        "uv run alembic check",
    ],
)
def test_the_workflow_runs_each_check(command):
    assert any(line.startswith(command) for line in runs()), f"run `{command}` in a step"


def test_the_workflow_runs_the_tests_with_a_coverage_floor():
    [tests] = [line for line in runs() if line.startswith("uv run pytest")]
    floor = re.search(r"--cov-fail-under[= ](\d+)", tests)
    assert "--cov=main" in tests and floor, "measure main.py with --cov=main, and fail below a floor"
    assert 80 <= int(floor.group(1)) <= 100


def test_the_migrations_run_before_the_tests_need_them():
    lines = runs()
    upgrade = next(i for i, line in enumerate(lines) if line.startswith("uv run alembic upgrade head"))
    drift = next(i for i, line in enumerate(lines) if line.startswith("uv run alembic check"))
    assert upgrade < drift


def test_the_workflow_holds_no_secret():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(r"ACME_\w*KEY\s*[:=]\s*['\"]?[A-Za-z0-9-]{8,}", text), "a key in the workflow is public"


# The handover note.

SECTIONS = [
    "What the service does",
    "Run it",
    "Configure it",
    "Operate it",
    "Change the schema",
    "Known limits",
]
# Every status the service answers, with the name a reader looks up.
STATUSES = [
    "200 OK",
    "201 Created",
    "401 Unauthorized",
    "403 Forbidden",
    "404 Not Found",
    "409 Conflict",
    "413 Content Too Large",
    "422 Unprocessable Content",
    "500 Internal Server Error",
    "503 Service Unavailable",
]


def handover():
    assert HANDOVER.exists(), "write the handover in HANDOVER.md, in this folder"
    return HANDOVER.read_text(encoding="utf-8")


def section(name):
    text = handover()
    match = re.search(rf"^## {re.escape(name)}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    assert match, f"HANDOVER.md needs a section headed '## {name}'"
    return match.group(1)


def test_the_handover_has_its_sections_in_order():
    headings = re.findall(r"^## (.+)$", handover(), re.MULTILINE)
    assert [heading for heading in headings if heading in SECTIONS] == SECTIONS


@pytest.mark.parametrize("name", SECTIONS)
def test_every_section_is_written(name):
    words = section(name)
    assert len(words.split()) >= 30, f"'{name}' needs at least 30 words"
    assert not re.search(r"not written yet|\bTODO\b|\bTBD\b", words, re.IGNORECASE), f"finish '{name}'"


def test_what_it_does_names_every_endpoint():
    words = section("What the service does")
    for path in create_app().openapi()["paths"]:
        assert path in words, f"name the endpoint {path}"


@pytest.mark.parametrize("status", STATUSES)
def test_the_handover_names_every_status_with_its_name(status):
    assert status in handover(), f"say what {status} means for a caller"


def test_run_it_gives_the_commands_in_order():
    words = section("Run it")
    order = ["uv sync", "alembic upgrade head", "python main.py check", "uvicorn main:create_app --factory"]
    places = [words.find(command) for command in order]
    assert -1 not in places, f"give each command: {', '.join(order)}"
    assert places == sorted(places), "give them in the order they are run"


def test_configure_it_names_every_setting():
    words = section("Configure it")
    for name in Settings.model_fields:
        assert f"ACME_{name.upper()}" in words, f"name ACME_{name.upper()}"


def test_operate_it_covers_the_checks_the_logs_and_the_request_id():
    words = section("Operate it")
    for needed in ("/health", "/ready", "X-Request-ID", "JSON", "python main.py check"):
        assert needed in words, f"'Operate it' should cover {needed}"


def test_change_the_schema_covers_making_checking_and_undoing_a_migration():
    words = section("Change the schema")
    for needed in ("alembic revision --autogenerate", "alembic upgrade head", "alembic check", "alembic downgrade"):
        assert needed in words, f"'Change the schema' should cover {needed}"


def test_the_known_limits_are_a_list():
    items = re.findall(r"^[-*] \S", section("Known limits"), re.MULTILINE)
    assert len(items) >= 3, "list at least three known limits, one per line"


def test_the_handover_holds_no_secret():
    assert not re.search(r"ACME_\w*KEY\s*=\s*[A-Za-z0-9-]{8,}", handover()), "show a placeholder, never a key"


# What the workflow runs, run here on this folder with the course's tools.


def tool(*args):
    return subprocess.run([sys.executable, "-m", *args], cwd=HERE, capture_output=True, text=True, timeout=300)


def test_ruff_finds_nothing_to_fix():
    result = tool("ruff", "check", "--no-cache", ".")
    assert result.returncode == 0, result.stdout


def test_ruff_format_would_change_nothing():
    result = tool("ruff", "format", "--check", "--no-cache", ".")
    assert result.returncode == 0, result.stdout


def test_mypy_in_strict_mode_finds_nothing(tmp_path):
    result = tool("mypy", "--cache-dir", str(tmp_path / "cache"), "main.py")
    assert result.returncode == 0, result.stdout
