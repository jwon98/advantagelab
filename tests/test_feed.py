"""Feed cards, user settings (memory across sessions), swipes and the Saved tab."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import feed, quotes, users
from advantagelab.ledger import Ledger
from advantagelab.risk import review
from advantagelab.scouts import price
from tests.oddsrows import AWAY, HOME, h2h, spread, total

NOW = datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)
START = NOW + timedelta(hours=8)
SETTINGS = {**users.DEFAULT_SETTINGS}


def market_rows(fanduel_away=2.40, ts=NOW, start=START, event="evt-1"):
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += h2h(b, 1.80, 2.10, ts=ts, start=start, event=event)
        rows += spread(b, -5.5, 1.91, 1.91, ts=ts, start=start, event=event)
        rows += total(b, 221.5, 1.91, 1.91, ts=ts, start=start, event=event)
    rows += h2h("fanduel", 1.62, fanduel_away, ts=ts, start=start, event=event)
    rows += spread("fanduel", -6.5, 1.91, 1.91, ts=ts, start=start, event=event)       # off the main line
    return rows


def a_pick_entry(rows):
    (p,) = review(price.scout(rows), NOW).picks
    led = Ledger()
    return led, led.append_pick(p, NOW - timedelta(minutes=1))


def test_edge_card_first_then_one_best_card_per_market():
    rows = market_rows()
    led, entry = a_pick_entry(rows)
    cards = feed.build(quotes.QuoteBook(rows, NOW), led.picks(), SETTINGS, NOW, set())
    assert [(c["kind"], c["market"]) for c in cards][0] == ("edge", "h2h")
    edge = cards[0]
    assert edge["id"] == f"pick-{entry['seq']}" and edge["tag"] == "Outlier price"
    assert edge["venue"] == "fanduel" and edge["price_american"] == 140 and not edge["edge_gone"]
    assert edge["stake"] > 0 and edge["pick"]["hash"] == entry["hash"][:12]
    assert [b["venue"] for b in edge["books"]][0] == "fanduel"           # best price first
    best = [c for c in cards if c["kind"] == "best"]
    assert sorted(c["market"] for c in best) == ["spreads", "totals"]   # h2h already has the edge card
    sp = next(c for c in best if c["market"] == "spreads")
    assert abs(sp["point"]) == 5.5                                       # the line most books offer
    assert sp["ev_per_100"] < 0 and sp["prob_lose"] == pytest.approx(1 - sp["fair_prob"])
    assert sp["other_side"]["bet_key"] != sp["bet_key"]


def test_edge_is_gone_when_the_users_books_dont_clear_the_minimum():
    rows = market_rows()
    led, _ = a_pick_entry(rows)
    no_fanduel = {**SETTINGS, "books": ["draftkings", "betmgm"]}
    (edge,) = [c for c in feed.build(quotes.QuoteBook(rows, NOW), led.picks(), no_fanduel, NOW, set()) if c["kind"] == "edge"]
    assert edge["edge_gone"] and edge["venue"] in ("draftkings", "betmgm") and edge["stake"] is None
    assert "Edge gone" in edge["edge_note"]

    moved = market_rows(fanduel_away=2.20)                                # FanDuel cut its price
    (edge2,) = [c for c in feed.build(quotes.QuoteBook(moved, NOW), led.picks(), SETTINGS, NOW, set()) if c["kind"] == "edge"]
    assert edge2["edge_gone"] and "moved from +140 to +120" in edge2["edge_note"]
    # still worth something, just under the user's minimum: say that, not "gone"
    want = "Edge gone" if edge2["ev_per_100"] <= 0 else "Edge now under your minimum"
    assert edge2["edge_note"].startswith(want)
    strict = {**SETTINGS, "min_edge": 0.5}
    (edge3,) = [c for c in feed.build(quotes.QuoteBook(rows, NOW), led.picks(), strict, NOW, set()) if c["kind"] == "edge"]
    assert edge3["ev_per_100"] > 0 and edge3["edge_note"].startswith("Edge now under your minimum")


def test_filters_started_games_and_swiped_cards():
    rows = market_rows() + market_rows(event="evt-started", start=NOW - timedelta(minutes=5))
    book = quotes.QuoteBook(rows, NOW)
    cards = feed.build(book, [], SETTINGS, NOW, set())
    assert {c["event_id"] for c in cards} == {"evt-1"}
    only_totals = {**SETTINGS, "markets": ["totals"]}
    assert [c["market"] for c in feed.build(book, [], only_totals, NOW, set())] == ["totals"]
    swiped = {cards[0]["id"]}
    assert cards[0]["id"] not in {c["id"] for c in feed.build(book, [], SETTINGS, NOW, swiped)}
    assert feed.build(book, [], {**SETTINGS, "show_best": False}, NOW, set()) == []


def test_a_passed_pick_does_not_come_back_as_a_best_card():
    rows = market_rows()
    led, entry = a_pick_entry(rows)
    book = quotes.QuoteBook(rows, NOW)
    after = feed.build(book, led.picks(), SETTINGS, NOW, {f"pick-{entry['seq']}"})
    assert sorted(c["market"] for c in after) == ["spreads", "totals"]          # no moneyline card in its place


def test_history_for_the_line_chart():
    earlier = market_rows(fanduel_away=2.30, ts=NOW - timedelta(hours=4))
    hist = {}
    from advantagelab import snapshots
    snapshots.save("odds_api", "basketball_nba", "odds_pick", NOW - timedelta(hours=4), [], earlier)
    snapshots.save("odds_api", "basketball_nba", "odds_pick", NOW, [], market_rows())
    hist = feed.load_history(NOW)
    key = f"evt-1|h2h|{AWAY}|"
    pts = feed.history_for(hist, key, ["fanduel", "draftkings"])
    assert [p["best_american"] for p in pts] == [130, 140]
    assert pts[0]["at"] < pts[1]["at"]


def _card(cid, bet, market, side, point=None, kind="edge", player=None, event="evt-1"):
    return {"id": cid, "bet": bet, "bet_key": f"{event}|{market}|{side}|{point}", "event_id": event, "market": market,
            "side": side, "point": point, "player": player, "kind": kind, "scout": "market" if kind == "edge" else None,
            "venue_name": "Kalshi", "price_american": -150, "edge_gone": False}


def test_similar_cards_fold_into_the_first_one():
    cards = [_card("p1", "Heat +6.5", "spreads", "Miami Heat", 6.5), _card("p2", "Cavaliers -3.5", "spreads", "Cleveland Cavaliers", -3.5),
             _card("p3", "Heat +2.5", "spreads", "Miami Heat", 2.5), _card("b1", "Heat win", "h2h", "Miami Heat", kind="best"),
             _card("p4", "Over 221.5", "totals", "Over", 221.5), _card("p5", "Over 222.5", "totals", "Over", 222.5),
             _card("p6", "Under 225.5", "totals", "Under", 225.5),
             _card("p7", "Tatum over 24.5", "player_points", "Over", 24.5, player="Jayson Tatum"),
             _card("p8", "Tatum 26+", "player_points", "Over", 25.5, player="Jayson Tatum"),
             _card("p9", "Tatum under 8.5 rebounds", "player_rebounds", "Under", 8.5, player="Jayson Tatum"),
             _card("p10", "Heat +6.5", "spreads", "Miami Heat", 6.5, event="evt-2")]          # another game: kept
    out = feed.collapse_similar(cards)
    assert [c["id"] for c in out] == ["p1", "p2", "p4", "p6", "p7", "p9", "p10"]
    assert [s["bet"] for s in out[0]["similar"]] == ["Heat +2.5", "Heat win"]
    assert [s["bet"] for s in out[2]["similar"]] == ["Over 222.5"] and out[1]["similar"] == []
    # one of the group swiped or bet on: the whole group leaves the feed
    assert [c["id"] for c in feed.collapse_similar(cards, {"p3"})] == ["p2", "p4", "p6", "p7", "p9", "p10"]


def test_a_forecaster_card_shows_the_sportsbooks_edge():
    rows = market_rows()
    book = quotes.QuoteBook(rows, NOW)
    q = book.best(f"evt-1|h2h|{HOME}|", ["draftkings"], NOW)
    entry = {"seq": 7, "logged_at": NOW.isoformat(), "hash": "f" * 64, "kind": "pick",
             "body": {**q, "scout": "forecaster", "fair_prob": 0.75, "stake": 20.0, "method": "its own chance",
                      "ev_per_100": 100 * (0.75 * q["price_decimal"] - 1)}}
    (card,) = [c for c in feed.build(book, [entry], SETTINGS, NOW, set()) if c["kind"] == "edge"]
    assert card["fair_source"] == "forecaster" and card["fair_prob"] == 0.75
    assert card["ev_per_100"] > 20                                     # by the Forecaster's own chance
    assert card["market_ev_per_100"] == pytest.approx(q["ev_per_100"]) and card["market_ev_per_100"] < 5


# --- settings and swipes ----------------------------------------------------------------------------------

def test_settings_defaults_validation_and_memory():
    assert users.get_settings("new@columbia.edu") == users.DEFAULT_SETTINGS
    s = users.update_settings("a@columbia.edu", {"books": ["fanduel", "pinnacle", "fanduel"], "min_edge": 0.03, "junk": 1})
    assert s["books"] == ["fanduel"] and s["min_edge"] == 0.03 and "junk" not in s    # Pinnacle isn't bettable
    assert users.get_settings("a@columbia.edu")["books"] == ["fanduel"]                 # remembered
    for bad in ({"books": []}, {"sports": ["cricket"]}, {"markets": []}, {"min_edge": 0.5}, {"min_edge": "x"}):
        with pytest.raises(users.SettingsError):
            users.update_settings("a@columbia.edu", bad)


def test_swipe_and_undo():
    card = {"id": "best-evt-1-h2h", "bet_key": "k", "commence_time": "2026-12-06T00:00:00Z", "extra": "dropped"}
    doc = users.record_swipe("a@columbia.edu", card, "save", NOW)
    assert doc["card"]["bet_key"] == "k" and "extra" not in doc["card"]
    assert [s["card_id"] for s in users.swipes("a@columbia.edu")] == ["best-evt-1-h2h"]
    assert users.swipes("b@columbia.edu") == []
    assert users.undo_swipe("a@columbia.edu", "best-evt-1-h2h") and users.swipes("a@columbia.edu") == []
    assert not users.undo_swipe("a@columbia.edu", "best-evt-1-h2h")
    with pytest.raises(users.SettingsError):
        users.record_swipe("a@columbia.edu", card, "love", NOW)


# --- API ----------------------------------------------------------------------------------------------------

HDR = {"x-goog-authenticated-user-email": "accounts.google.com:feed@columbia.edu"}


@pytest.fixture
def client(monkeypatch):
    book = quotes.QuoteBook(market_rows(), NOW)
    monkeypatch.setattr(quotes, "current", lambda now: book)
    monkeypatch.setattr(app_module, "now_utc", lambda: NOW)
    return TestClient(app_module.app)


def test_api_feed_settings_swipe_saved(client):
    data = client.get("/api/feed", headers=HDR).json()
    assert data["user"] == "feed@columbia.edu" and len(data["cards"]) == 3
    assert {b["key"] for b in data["book_options"]} >= {"fanduel", "kalshi"}
    assert data["sportsbook_prices_at"]["basketball_nba"] == "2026-12-05T16:00:00Z"

    assert client.put("/api/settings", json={"markets": ["totals"]}, headers=HDR).json()["markets"] == ["totals"]
    assert [c["market"] for c in client.get("/api/feed", headers=HDR).json()["cards"]] == ["totals"]
    assert client.put("/api/settings", json={"books": []}, headers=HDR).status_code == 400

    card = client.get("/api/feed", headers=HDR).json()["cards"][0]
    assert client.post("/api/swipes", json={"card": card, "action": "save"}, headers=HDR).status_code == 201
    assert client.get("/api/feed", headers=HDR).json()["cards"] == []          # saved cards leave the feed
    (item,) = client.get("/api/saved", headers=HDR).json()["items"]
    assert item["state"] == "upcoming" and item["card"]["bet_key"] == card["bet_key"] and item["now"]
    assert client.delete(f"/api/swipes/{card['id']}", headers=HDR).status_code == 200      # undo
    assert len(client.get("/api/feed", headers=HDR).json()["cards"]) == 1
    assert client.delete(f"/api/swipes/{card['id']}", headers=HDR).status_code == 404


def test_saved_card_shows_the_result_after_the_game(monkeypatch, client):
    card = client.get("/api/feed", headers=HDR).json()["cards"][0]
    client.post("/api/swipes", json={"card": card, "action": "save"}, headers=HDR)
    final = {"event_id": "evt-1", "home_team": HOME, "away_team": AWAY, "home_score": 110, "away_score": 100,
             "completed": True}
    monkeypatch.setattr(app_module, "now_utc", lambda: START + timedelta(hours=4))
    monkeypatch.setattr(app_module.referee, "load_results", lambda sport, starts, now: {"evt-1": final})
    (item,) = client.get("/api/saved", headers=HDR).json()["items"]
    assert item["state"] == "final" and item["result"] in ("win", "loss", "push")
