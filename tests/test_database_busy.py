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
