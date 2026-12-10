"""Tests for app.core.config: how settings are loaded from .env."""
from __future__ import annotations

from app.core.config import Settings


def test_env_file_with_variables_the_api_does_not_read_still_loads(tmp_path):
    """A .env shared with other tools (or one written for an older
    version of this service) must not stop the app from starting."""
    env_file = tmp_path / ".env"
    env_file.write_text("API_ENV=production\nLOG_FORMAT=json\nAPI_TITLE=Test API\n")
    built = Settings(_env_file=env_file)
    assert built.API_TITLE == "Test API"

