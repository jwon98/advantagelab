"""Shared test setup. Tests never touch the network, real keys, Firestore or Cloud Storage."""

from __future__ import annotations

import os

os.environ["USE_FIRESTORE"] = "false"

import pytest  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    from advantagelab import config

    monkeypatch.setattr(config, "ODDS_API_KEY", "test-key")
    monkeypatch.setattr(config, "SNAPSHOT_BUCKET", "")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


@pytest.fixture(autouse=True)
def _fresh_ledger():
    """Each test gets its own in-memory ledger."""
    from advantagelab import ledger

    ledger.reset_default_backend()
    yield
    ledger.reset_default_backend()
