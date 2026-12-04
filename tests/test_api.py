from fastapi.testclient import TestClient

import app as app_module

client = TestClient(app_module.app)


def test_health_and_page():
    assert client.get("/api/health").json() == {"ok": True}
    page = client.get("/")
    assert page.status_code == 200
    assert "Paper bets only" in page.text


def test_user_from_iap_header_and_local_fallback():
    assert client.get("/api/me").json() == {"user": "local-dev"}
    r = client.get("/api/me", headers={"x-goog-authenticated-user-email": "accounts.google.com:Someone@Columbia.edu"})
    assert r.json() == {"user": "someone@columbia.edu"}


def test_status_reads_collector_state(monkeypatch):
    state = {"last_run": "2026-12-04T06:32:03Z", "credits": {"remaining": 497, "used": 3},
             "events": {"basketball_nba": {"starts": ["2026-12-05T00:10:00Z", "2026-12-05T02:40:00Z"]}}}
    monkeypatch.setattr(app_module.snapshots, "load_state", lambda: state)
    d = client.get("/api/status").json()
    assert d["last_run"] == "2026-12-04T06:32:03Z"
    assert d["credits_left"] == 497
    assert d["upcoming_games"] == {"basketball_nba": 2}


def test_status_survives_unreadable_state(monkeypatch):
    def boom():
        raise RuntimeError("no bucket access")
    monkeypatch.setattr(app_module.snapshots, "load_state", boom)
    r = client.get("/api/status")
    assert r.status_code == 200 and r.json()["last_run"] is None
