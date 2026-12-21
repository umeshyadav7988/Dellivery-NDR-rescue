"""Pytest fixtures. The harness itself lives in app/testing/harness.py (the eval runner uses it too)."""
from __future__ import annotations

import pytest

from app.testing.harness import (  # noqa: F401  (re-exported for the test modules)
    MONDAY_1130_IST,
    Clock,
    Harness,
    build_harness,
    make_db,
    make_settings,
    no_sleep,
)
from app.tms import reset_shared_state


@pytest.fixture
def h():
    hh = build_harness()
    yield hh
    hh.client.__exit__(None, None, None)


@pytest.fixture
def flaky():
    """30% random 500s and 30% lost write responses."""
    hh = build_harness(fail_rate=0.3, lost_write_rate=0.3)
    yield hh
    hh.client.__exit__(None, None, None)


@pytest.fixture(autouse=True)
def _fresh_tms_globals():
    """Rate limiters and request stats are process-wide (shared per API key); isolate tests."""
    reset_shared_state()
    yield
