## What changed

<!-- The behaviour or files that are different after this pull request. -->

## Why

<!-- The problem this solves, or the reason for the change. -->

## How it was verified

<!-- Commands you ran and what they reported. Paste the summary lines. -->

- [ ] `ruff check app scripts tests`
- [ ] `mypy`
- [ ] `python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=90`
- [ ] `tests/integration` against PostgreSQL, if the macro queries or models changed
- [ ] `pip-audit`, if a dependency pin changed

## Notes for the reviewer

<!-- Anything that changes a response shape, a setting or a contract with another repo. -->
