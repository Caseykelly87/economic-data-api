"""A busy database is not a missing one.

Only a failed connection switches the grocery endpoints to the bundled
files. A pool that has no free connection in time, or a statement the
server cancelled for running too long, answers 503 with Retry-After and
leaves database mode on, so load cannot flip the public API to the
frozen data.
"""
from unittest.mock import patch

import pytest
from sqlalchemy.exc import InterfaceError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.services import grocery_source
from tests.refusing_server import STARTING_UP, TOO_MANY_CLIENTS, refusing_server


class _Orig(Exception):
    def __init__(self, pgcode):
        super().__init__("driver message naming db.example.internal")
        self.pgcode = pgcode


def _op(pgcode, invalidated=False, cls=OperationalError):
    return cls("SELECT 1", {}, _Orig(pgcode), connection_invalidated=invalidated)


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (PoolTimeout("QueuePool limit reached"), "busy"),
        (_op("57014"), "busy"),  # statement_timeout
        (_op("55P03"), "busy"),  # lock_not_available
        (_op(None), "connection"),  # could not connect
        (_op("57P01", invalidated=True), "connection"),  # server closed it
        (_op(None, cls=InterfaceError), "connection"),
        (_op("42501", cls=ProgrammingError), "other"),  # permission denied
    ],
)
def test_errors_are_classified(exc, kind):
    assert grocery_source.classify(exc) == kind


def test_a_busy_database_answers_503_with_retry_after_and_stays_on(client, monkeypatch):
    from pydantic import SecretStr

    from app.core.config import settings

    monkeypatch.setattr(settings, "DATABASE_URL", SecretStr("postgresql://u@db.example/econ"))
    grocery_source.reset()
    with patch.object(grocery_source, "_database_state", side_effect=PoolTimeout("full")):
        resp = client.get("/summary/stores")
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "5"
    assert "db.example" not in resp.text
    with grocery_source._lock:
        assert grocery_source._retry_after == 0.0
    grocery_source.reset()


@pytest.mark.parametrize("refusal", [STARTING_UP, TOO_MANY_CLIENTS], ids=["starting", "full"])
def test_a_connect_time_refusal_is_busy_not_down(client, monkeypatch, refusal):
    """A real server that refuses the connection while it starts up or
    when it has no slot free. The driver gives no SQLSTATE at connect
    time, only the server's message. The server answered, so it is
    there: 503 with Retry-After, and the next request asks it again
    instead of serving the files for DB_RETRY_AFTER_SECONDS."""
    from pydantic import SecretStr

    from app.core.config import settings
    from app.db import session as session_module

    with refusing_server(refusal) as port:
        url = f"postgresql://reader:hunter2@127.0.0.1:{port}/econ_test"
        monkeypatch.setattr(settings, "DATABASE_URL", SecretStr(url))
        monkeypatch.setattr(settings, "DB_CONNECT_TIMEOUT", 2)
        session_module.get_engine.cache_clear()
        grocery_source.reset()
        try:
            resp = client.get("/store-metrics", params={"end_date": "2025-12-31"})
            with grocery_source._lock:
                retry_after = grocery_source._retry_after
        finally:
            if session_module.get_engine.cache_info().currsize:
                session_module.get_engine().dispose()
            session_module.get_engine.cache_clear()
            grocery_source.reset()
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "5"
    assert resp.json()["reason"] == "busy"
    assert "hunter2" not in resp.text and "127.0.0.1" not in resp.text
    assert retry_after == 0.0
