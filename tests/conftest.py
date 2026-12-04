"""Fixtures shared by all tests."""

from __future__ import annotations

import pytest

from helpers import Clock
from litquery.keys import KEYS
from litquery.store import Store


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Keep every test away from the user's own keys, state folder and review folder."""
    monkeypatch.setenv("LITQUERY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("LITQUERY_REVIEW_DIR", raising=False)
    monkeypatch.delenv("LITQUERY_WOS_DAILY_LIMIT", raising=False)
    for info in KEYS.values():
        for var in info.env:
            monkeypatch.delenv(var, raising=False)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def review_dir(tmp_path):
    return tmp_path / "review"


@pytest.fixture
def store(review_dir):
    store = Store.create(review_dir, "Test review")
    yield store
    store.close()
