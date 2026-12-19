# Contributing

## Branches

Branch from `main` and name the branch for the work, with a prefix that says what kind of change
it is: `feat/`, `fix/`, `refactor/`, `test/`, `docs/` or `build/`, for example
`fix/series-pagination-order`. Open a pull request into `main`. Do not commit to `main` directly.

## Commits

One logical change per commit, in the imperative mood, with a conventional prefix:

```
fix: order the series listing so consecutive pages do not overlap

The query had no ORDER BY, so Postgres could return rows in any order.
```

The first line says what changed. The body, when needed, says why. Do not mix a refactor and a
behaviour change in one commit.

## Running the checks

Use Python 3.12.

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt

ruff check app scripts tests
mypy
python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=90
```

The tests under `tests/integration/` need a PostgreSQL database and are skipped without one. To
run them, point `TEST_DATABASE_URL` at a throwaway database whose name ends in `_test` or starts with `test_`:

```bash
export TEST_DATABASE_URL=postgresql+psycopg2://postgres:postgres@localhost:5432/economic_test
python -m pytest -q tests/integration
```

The tests empty the tables they use, so never point this at a database you want to keep.

## Tests

Write the test that states the behaviour first, then the change. A test should fail when the
behaviour it names breaks. The conventions are in [__TESTING_NOTES.md](__TESTING_NOTES.md).

If you change a dependency pin, run `pip-audit -r requirements.txt -r requirements-dev.txt` and say in the pull request what it reported. CI fails on any advisory that `.github/audit-allowlist.txt` does not list with a reason.
If you change the bundled fixtures, follow "Refreshing the bundled fixtures" in the README.

## Pull requests

Fill in the pull request template. CI must pass before a pull request is merged: it runs `ruff`,
`mypy`, the test suite with the PostgreSQL tests enabled, and `pip-audit`.

Every pull request runs the Tests workflow. Its `changes` job lists the files the pull request
changes, and the suite is skipped when all of them are documentation or repository templates (the
list is in `.github/workflows/test.yml`). The `gate` job always runs and fails when a job it waits
on failed or was cancelled; it is the one check to require on `main`.
