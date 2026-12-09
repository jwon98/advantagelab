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

    # Safety net: no test may reach Gemini or download results data. Tests that need an LLM install a fake.
    from advantagelab import llm
    from advantagelab.sources import nflverse

    def no_llm(*_a, **_k):
        raise llm.LLMError("no real Gemini in tests")

    def no_download(*_a, **_k):
        raise RuntimeError("no network in tests")

    monkeypatch.setattr(llm, "generate_json", no_llm)
    monkeypatch.setattr(llm, "grounded_text", no_llm)
    monkeypatch.setattr(nflverse, "fetch_csv", no_download)
    monkeypatch.setattr(config, "BALLDONTLIE_API_KEY", "")
    monkeypatch.setattr(config, "CARD_BUILDER", "off")
    monkeypatch.setattr(config, "PLAYER_LOGS", "off")       # the hourly Kalshi/nflverse top-up (tests/test_snapshot.py fakes it)


@pytest.fixture(autouse=True)
def _fresh_ledger():
    """Each test gets its own in-memory ledger."""
    from advantagelab import ask, cardbuilder, feed, ledger, mockbets, playerlogs, quotes, snapshot, stats, users

    resets = (ledger.reset_default_backend, mockbets.reset_default_backend, users.reset_default_backend,
              quotes.clear_cache, feed.clear_cache, cardbuilder.reset_default_store, stats.clear_cache,
              ask.clear_cache, snapshot.clear_cache, playerlogs.clear_cache)
    for reset in resets:
        reset()
    yield
    for reset in resets:
        reset()
