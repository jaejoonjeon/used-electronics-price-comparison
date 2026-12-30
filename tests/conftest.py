"""Shared test setup."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sources  # noqa: E402


@pytest.fixture(autouse=True)
def no_woot_wait(monkeypatch):
    """Tests use fake responses, so they skip the 1.1 s gap between Woot requests
    (test_woot_throttle checks the gap itself)."""
    monkeypatch.setattr(sources, "WOOT_MIN_INTERVAL", 0)
