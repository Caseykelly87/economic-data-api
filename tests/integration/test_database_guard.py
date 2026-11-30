"""The name check that stops the integration tests wiping a real database.

These tests need no database server.
"""
import pytest

from tests.integration.conftest import is_disposable_database_name


@pytest.mark.parametrize("name", ["economic_test", "test_economic", "test_x", "a_test"])
def test_names_that_mark_a_throwaway_database_are_accepted(name):
    assert is_disposable_database_name(name)


@pytest.mark.parametrize(
    "name",
    ["latest", "contest", "attestation", "economic", "economic_testing", "test", "testing", ""],
)
def test_other_names_are_refused(name):
    assert not is_disposable_database_name(name)
