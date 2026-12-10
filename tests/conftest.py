from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.db.session import get_db, get_optional_db
from app.main import app


@pytest.fixture
def mock_db():
    """A macro database session that answers every query. Scalar lookups
    answer False and row lookups find nothing, so /health sees a database
    with no macro refresh in its run log."""
    db = MagicMock()
    db.execute.return_value.scalar_one.return_value = False
    db.execute.return_value.first.return_value = None
    return db


@pytest.fixture
def client(mock_db):
    """TestClient with both DB dependencies overridden by a controllable
    MagicMock session, so macro routes and /health never open a connection."""
    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_optional_db] = lambda: mock_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
