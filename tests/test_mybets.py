"""My bets (Dec 7): removing saved cards and mock bets, one at a time or a whole list. Removing hides an item from
the user's lists but keeps it on record, and only an open bet whose game hasn't started is actually cancelled."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import mockbets, quotes, users
from tests.test_feed import HDR, NOW, market_rows

USER = HDR["x-goog-authenticated-user-email"].split(":")[-1]
LATER = "2026-12-06T00:10:00Z"           # after NOW
EARLIER = "2026-12-05T12:00:00Z"         # before NOW


def card(i, start=LATER):
    return {"id": f"c{i}", "bet_key": f"k{i}", "commence_time": start, "kind": "best"}


def test_removing_a_save_hides_it_but_keeps_the_record():
    b = users.MemoryBackend()
    users.record_swipe("u", card(1), "save", NOW, backend=b)
    users.record_swipe("u", card(2), "save", NOW, backend=b)
    users.record_swipe("u", card(3), "pass", NOW, backend=b)
    assert users.remove_saves("u", ["c1"], NOW + timedelta(minutes=1), b) == 1
    sw = users.swipes("u", b)
    assert len(sw) == 3 and sum(1 for s in sw if s["action"] == "save") == 2       # still on record as a save
    assert users.hidden_cards(sw, None) == {"c1", "c2", "c3"}                        # and still out of the feed
    # "Bring back passed cards" also brings back a card removed from Saved
    at = users.reset_passes("u", NOW + timedelta(minutes=2), b)
    assert users.hidden_cards(sw, at) == {"c2"}
    # clear all: only the saves left in the list
    assert users.remove_saves("u", None, NOW + timedelta(minutes=3), b) == 1
    assert users.remove_saves("u", None, NOW + timedelta(minutes=4), b) == 0


def _bet(i, status, start, result=None, profit=0.0):
    return {"id": f"b{i}", "user": "u", "status": status, "placed_at": f"2026-12-05T1{i}:00:00Z", "commence_time": start,
            "stake": 10.0, "result": result, "profit": profit, "expected_profit": -0.4}


@pytest.fixture
def bets():
    b = mockbets.MemoryBackend()
    for doc in (_bet(1, "open", LATER), _bet(2, "open", EARLIER), _bet(3, "settled", EARLIER, "win", 9.0),
                _bet(4, "settled", EARLIER, "loss", -10.0)):
        b.add(doc)
    return b


def test_remove_one_open_bet_before_the_start_cancels_it(bets):
    assert mockbets.remove("u", NOW, bet_ids=["b1"], backend=bets) == {"removed": 1, "cancelled": 1}
    assert bets.get("b1")["status"] == "cancelled" and bets.get("b1")["hidden"]
    # a started bet stands: hidden, still open, still graded later
    assert mockbets.remove("u", NOW, bet_ids=["b2"], backend=bets) == {"removed": 1, "cancelled": 0}
    assert bets.get("b2")["status"] == "open" and bets.get("b2")["hidden"]
    assert "b2" in {d["id"] for d in bets.open_bets()}
    # someone else's bet, or one already removed: nothing happens
    assert mockbets.remove("v", NOW, bet_ids=["b3"], backend=bets)["removed"] == 0
    assert mockbets.remove("u", NOW, bet_ids=["b2"], backend=bets)["removed"] == 0


def test_clear_a_whole_list(bets):
    assert mockbets.remove("u", NOW, status="settled", backend=bets) == {"removed": 2, "cancelled": 0}
    assert all(bets.get(i)["hidden"] for i in ("b3", "b4")) and not bets.get("b1").get("hidden")
    assert mockbets.remove("u", NOW, status="open", backend=bets) == {"removed": 2, "cancelled": 1}
    with pytest.raises(mockbets.MockBetError):
        mockbets.remove("u", NOW, backend=bets)


@pytest.fixture
def client(monkeypatch):
    book = quotes.QuoteBook(market_rows(), NOW)
    monkeypatch.setattr(quotes, "current", lambda now: book)
    monkeypatch.setattr(app_module, "now_utc", lambda: NOW)
    return TestClient(app_module.app)


def test_api_my_bets_record_matches_the_list(client):
    backend = mockbets.default_backend()
    for doc in (_bet(1, "open", LATER), _bet(3, "settled", EARLIER, "win", 9.0), _bet(4, "settled", EARLIER, "loss", -10.0)):
        backend.add({**doc, "user": USER})
    r = client.post("/api/mock-bets/remove", json={"ids": ["b4"]}, headers=HDR).json()
    assert r == {"removed": 1, "cancelled": 0}
    d = client.get("/api/mock-bets", headers=HDR).json()
    assert {b["id"] for b in d["bets"]} == {"b1", "b3"}
    # the removed loss is out of the record too: the record counts the bets listed
    assert (d["summary"]["wins"], d["summary"]["losses"], d["summary"]["profit"]) == (1, 0, 9.0)
    # the Scoreboard's "You" section agrees
    sb = client.get("/api/scoreboard", headers=HDR).json()
    assert sb["you"]["mock_bets"]["losses"] == 0 and sb["you"]["mock_bets"]["wins"] == 1
    # cancelling before the start takes it off the list and out of the record
    client.post("/api/mock-bets/remove", json={"status": "open"}, headers=HDR)
    d = client.get("/api/mock-bets", headers=HDR).json()
    assert {b["id"] for b in d["bets"]} == {"b3"} and d["summary"]["open"] == 0
    assert client.post("/api/mock-bets/remove", json={}, headers=HDR).status_code == 400


def test_api_remove_saved(client):
    cards = client.get("/api/feed", headers=HDR).json()["cards"]
    for c in cards[:2]:
        client.post("/api/swipes", json={"card": c, "action": "save"}, headers=HDR)
    assert len(client.get("/api/saved", headers=HDR).json()["items"]) == 2
    assert client.post("/api/saved/remove", json={"card_ids": [cards[0]["id"]]}, headers=HDR).json() == {"removed": 1}
    assert [it["card"]["id"] for it in client.get("/api/saved", headers=HDR).json()["items"]] == [cards[1]["id"]]
    assert client.post("/api/saved/remove", json={"all": True}, headers=HDR).json() == {"removed": 1}
    assert client.get("/api/saved", headers=HDR).json()["items"] == []
    assert client.post("/api/saved/remove", json={}, headers=HDR).status_code == 400
    # removed cards stay out of the feed until "Bring back passed cards"
    ids = {c["id"] for c in client.get("/api/feed", headers=HDR).json()["cards"]}
    assert not ids & {cards[0]["id"], cards[1]["id"]}


# --- Dec 8: a card with a mock bet moves to My bets > Open; Saved opens a card's details -----------------------

def _place(client, card, stake=10):
    q = client.get("/api/quote", params={"bet_key": card["bet_key"], "venue": card["venue"]}, headers=HDR).json()
    r = client.post("/api/mock-bets", json={"bet_key": card["bet_key"], "venue": card["venue"], "stake": stake,
                                           "price_decimal": q["price_decimal"], "card_id": card["id"]}, headers=HDR)
    assert r.status_code == 201, r.text
    return r.json()


def test_a_mock_bet_takes_its_card_out_of_the_feed_and_saved(client):
    cards = client.get("/api/feed", headers=HDR).json()["cards"]
    first, second = cards[0], cards[1]
    client.post("/api/swipes", json={"card": second, "action": "save"}, headers=HDR)
    bet = _place(client, first)
    assert bet["card"]["card_id"] == first["id"]
    ids = {c["id"] for c in client.get("/api/feed", headers=HDR).json()["cards"]}
    assert first["id"] not in ids
    # betting a saved card moves it from Saved to Open
    _place(client, second)
    assert client.get("/api/saved", headers=HDR).json()["items"] == []
    assert len(client.get("/api/mock-bets", headers=HDR).json()["bets"]) == 2
    # cancelled before the start: the card comes back
    client.post("/api/mock-bets/remove", json={"status": "open"}, headers=HDR)
    ids = {c["id"] for c in client.get("/api/feed", headers=HDR).json()["cards"]}
    assert first["id"] in ids


def test_card_details_for_a_saved_bet(client):
    card = client.get("/api/feed", headers=HDR).json()["cards"][0]
    client.post("/api/swipes", json={"card": card, "action": "save"}, headers=HDR)
    d = client.get("/api/card", params={"id": card["id"], "bet_key": card["bet_key"]}, headers=HDR).json()
    assert d["same_bet"] and d["card"]["id"] == card["id"] and d["card"]["books"]          # even though it was swiped
    assert client.get("/api/card", params={"id": "nope", "bet_key": "nope"}, headers=HDR).status_code == 404


def test_json_is_compressed():
    c = TestClient(app_module.app)
    r = c.get("/api/health", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    big = c.get("/static/js/feed.js", headers={"Accept-Encoding": "gzip"})
    assert big.headers.get("content-encoding") == "gzip"
