from __future__ import annotations

import pytest

from tests.auth_support import AccountDirectory


@pytest.fixture
def accounts(monkeypatch) -> AccountDirectory:
    """Synthetic current accounts for unit tests with a mocked database
    (LC-01B.1). Requested explicitly; integration tests use real rows."""
    return AccountDirectory(monkeypatch)
