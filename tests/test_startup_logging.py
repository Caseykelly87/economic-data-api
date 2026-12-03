"""The startup log says where the grocery data will come from.

With DATABASE_URL set to a usable URL the service reads Postgres, so the
boot line is informational. The fixture warning belongs to a service that
will really serve the bundled files.
"""
from typing import Any

import pytest

import app.main as main
from app.core.config import GROCERY_FILES, Settings

GOOD_URL = "postgresql://reader:s3cret-pw@db.example.invalid:5432/econ?sslmode=require"


class _Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def info(self, event: str, **fields: Any) -> None:
        self.events.append(("info", event, fields))

    def warning(self, event: str, **fields: Any) -> None:
        self.events.append(("warning", event, fields))

    def rendered(self) -> str:
        return repr(self.events)


@pytest.fixture
def log(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(main, "logger", rec)
    return rec


def _source_events(rec: _Recorder) -> list[tuple[str, dict[str, Any]]]:
    return [(lvl, f) for lvl, ev, f in rec.events if ev == "grocery_data_source"]


def test_database_mode_logs_info_and_no_fixture_warning(log):
    cfg = Settings(_env_file=None, DATABASE_URL=GOOD_URL)

    main.log_grocery_data_source(cfg)

    events = _source_events(log)
    assert [lvl for lvl, _ in events] == ["info"]
    assert events[0][1]["mode"] == "database"
    assert not [e for e in log.events if e[0] == "warning"]


def test_database_mode_log_never_carries_the_url(log):
    cfg = Settings(_env_file=None, DATABASE_URL=GOOD_URL)

    main.log_grocery_data_source(cfg)

    assert "s3cret-pw" not in log.rendered()
    assert "db.example.invalid" not in log.rendered()


def test_fixture_mode_without_database_url_still_warns(log):
    cfg = Settings(_env_file=None)

    main.log_grocery_data_source(cfg)

    events = _source_events(log)
    assert [lvl for lvl, _ in events] == ["warning"]
    assert events[0][1]["mode"] == "fixture"


def test_unparseable_database_url_warns_with_the_reason_and_not_the_value(log):
    cfg = Settings(_env_file=None, DATABASE_URL="mysql://user:s3cret-pw@private-host/db")

    main.log_grocery_data_source(cfg)

    events = _source_events(log)
    assert [lvl for lvl, _ in events] == ["warning"]
    assert events[0][1]["mode"] == "fixture"
    assert "DATABASE_URL" in events[0][1]["reason"]
    assert "s3cret-pw" not in log.rendered()
    assert "private-host" not in log.rendered()


def test_live_files_without_database_url_log_info(log, tmp_path):
    paths = {}
    for name, spec in GROCERY_FILES.items():
        f = tmp_path / spec.filename
        f.write_bytes(b"x")
        paths[spec.setting] = str(f)
    cfg = Settings(_env_file=None, **paths)

    main.log_grocery_data_source(cfg)

    events = _source_events(log)
    assert [lvl for lvl, _ in events] == ["info"]
    assert events[0][1]["mode"] == "live"
