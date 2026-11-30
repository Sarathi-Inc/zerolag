"""Fixtures for the task template's tests."""

import pytest
from dbos import DBOS


@pytest.fixture(autouse=True)
def no_dbos_left_over():
    """DBOS is one per process. Each test starts and ends with none, and with an empty
    registry (each test imports its own rendered package under a new module name)."""
    DBOS.destroy(destroy_registry=True)
    yield
    DBOS.destroy(destroy_registry=True)
