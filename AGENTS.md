# AGENTS.md

The acme-hotels maintenance log (Python, FastAPI, SQLAlchemy 2 on SQLite, Alembic), carried on from the capstone of
course 1, [icode-course-fde-python](https://github.com/IcodeNet/icode-course-fde-python). Read README.md for what it
does and HANDOVER.md for how to run it.

## Commands

```bash
uv sync --locked                                     # install exactly what uv.lock pins
uv run ruff check . && uv run ruff format --check .  # lint and layout
uv run mypy main.py                                  # types, strict
uv run pytest --cov=main --cov=web --cov-fail-under=85   # offline tests with the coverage floor
uv run python main.py check                          # the pre-flight check
```

## Rules

- The layout is the one course 1's step 6.8 gives the service in its own repository. README.md's "Changes since the
  course" lists every way the code differs from the course's solution; tests of those changes go in test_upgrade.py.
- HANDOVER.md is checked by `test_main.py` against the code: a new endpoint, status, setting or command goes into
  HANDOVER.md in the same change.
- Never change a table by hand or edit a migration a database has run: add a new migration, and keep
  `alembic check` clean.
- Only the duty manager assigns; every change to a job is kept in its history; error answers never repeat the input.
- No secrets anywhere in the repository: keys come from the environment or a `.env` file that git ignores.
- Invented data only. acme-hotels, its rooms, reports, engineers and rota system are made up.
- Tests and CI run offline; the rota system is always a fake in tests.
- Pin dependencies to the versions course 1 pins, and commit `uv.lock`.
- British English, present tense, plain words; explain any technical term.
- Keep it small and readable. Licence: free to use, not to copy or resell (see LICENSE).
