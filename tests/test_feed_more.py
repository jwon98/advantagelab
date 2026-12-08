"""The feed's Dec 7 additions: the $1 default and "Above your minimum", bringing back passed cards, player prop
best cards, the back of a card (team form, a player's lines), and the PrizePicks tab's endpoint."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import cardinfo, config, feed, quotes, users
from tests.test_feed import HDR, NOW, SETTINGS, market_rows
from tests.test_props import EV, T_PICK, TATUM, book_rows


# --- the minimum edge ------------------------------------------------------------------------------------------

def test_default_minimum_is_one_dollar_and_old_defaults_move_to_it():
    assert users.DEFAULT_SETTINGS["min_edge"] == config.FEED_MIN_EDGE == 0.01
    backend = users.MemoryBackend()
    backend.put_settings("old@columbia.edu", {"min_edge": 0.02, "books": ["fanduel"]})       # saved before Dec 7
    assert users.get_settings("old@columbia.edu", backend)["min_edge"] == 0.01
    backend.put_settings("picky@columbia.edu", {"min_edge": 0.035})                           # a real choice
    assert users.get_settings("picky@columbia.edu", backend)["min_edge"] == 0.035
    # choosing $2 now is kept as $2
    assert users.update_settings("new@columbia.edu", {"min_edge": 0.02}, backend)["min_edge"] == 0.02
    assert "defaults_v" not in users.get_settings("new@columbia.edu", backend)


def test_best_cards_above_the_minimum_come_right_after_the_agents_picks():
    book = quotes.QuoteBook(market_rows(), NOW)            # FanDuel's away price beats the consensus by a lot
    cards = feed.build(book, [], SETTINGS, NOW, set())
    top = cards[0]
    assert top["kind"] == "best" and top["above_min"] and top["tag"] == "Above your minimum" and top["market"] == "h2h"
    assert all(not c["above_min"] for c in cards[1:])
    # a higher minimum: no longer above it, and back in EV order with the rest
    strict = feed.build(book, [], {**SETTINGS, "min_edge": 0.12}, NOW, set())
    assert not any(c["above_min"] for c in strict) and strict[0]["tag"] == "Best price"
    # an "edge" over MAX_EDGE is almost surely a stale price: never above the minimum, and flagged
    stale = feed.build(quotes.QuoteBook(market_rows(fanduel_away=3.6), NOW), [], SETTINGS, NOW, set())
    h2h = next(c for c in stale if c["market"] == "h2h")
    assert h2h["too_big"] and not h2h["above_min"]


# --- bringing back passed cards ----------------------------------------------------------------------------------

def test_reset_brings_back_passes_but_not_saves_and_keeps_the_record():
    b = users.MemoryBackend()
    card = lambda i: {"id": f"c{i}", "bet_key": f"k{i}", "commence_time": "2026-12-06T00:00:00Z"}   # noqa: E731
    users.record_swipe("u", card(1), "pass", NOW, backend=b)
    users.record_swipe("u", card(2), "save", NOW, backend=b)
    sw = users.swipes("u", b)
    assert users.hidden_cards(sw, None) == {"c1", "c2"}
    assert users.passes_since_reset(sw, None, "2026-12-05T16:00:00Z") == 1
    assert users.passes_since_reset(sw, None, "2026-12-06T01:00:00Z") == 0        # its game started
    at = users.reset_passes("u", NOW + timedelta(minutes=1), b)
    assert users.get_settings("u", b)["feed_reset_at"] == at
    assert users.hidden_cards(sw, at) == {"c2"} and users.passes_since_reset(sw, at, "2026-12-05T16:00:00Z") == 0
    assert len(users.swipes("u", b)) == 2                                          # nothing deleted
    # passing it again after the reset hides it again
    users.record_swipe("u", card(1), "pass", NOW + timedelta(minutes=2), backend=b)
    assert users.hidden_cards(users.swipes("u", b), at) == {"c1", "c2"}


@pytest.fixture
def client(monkeypatch):
    book = quotes.QuoteBook(market_rows(), NOW)
    monkeypatch.setattr(quotes, "current", lambda now: book)
    monkeypatch.setattr(app_module, "now_utc", lambda: NOW)
    return TestClient(app_module.app)


def test_api_reset_feed(client, monkeypatch):
    first = client.get("/api/feed", headers=HDR).json()
    card = first["cards"][0]
    client.post("/api/swipes", json={"card": card, "action": "pass"}, headers=HDR)
    after = client.get("/api/feed", headers=HDR).json()
    assert card["id"] not in {c["id"] for c in after["cards"]} and after["passed"] == 1
    monkeypatch.setattr(app_module, "now_utc", lambda: NOW + timedelta(minutes=1))
    assert client.post("/api/feed/reset", headers=HDR).status_code == 200
    back = client.get("/api/feed", headers=HDR).json()
    assert card["id"] in {c["id"] for c in back["cards"]} and back["passed"] == 0


# --- player prop best cards --------------------------------------------------------------------------------------

def test_prop_best_card_uses_the_line_most_books_offer():
    book = quotes.QuoteBook(book_rows(), T_PICK)
    settings = {**SETTINGS, "markets": ["props"]}
    (c,) = feed.best_cards(book, settings, T_PICK, set())
    assert c["player"] == TATUM and c["point"] == 25.5 and c["id"] == f"best-{EV}-player_points-{TATUM}"
    assert c["fair_prob"] is not None and c["ev_per_100"] is not None and c["other_side"]
    monkey = {**settings, "sports": ["americanfootball_nfl"]}
    assert feed.best_cards(book, monkey, T_PICK, set()) == []


# --- the back of a card ------------------------------------------------------------------------------------------

def _games():
    """Four finished NBA games this season: the Pistons 3-1 (2-0 at home), the Celtics 1-2."""
    g = lambda d, home, away, hs, as_: {"sport": "basketball_nba", "season": 2026, "game_date": d,   # noqa: E731
                                        "home_team": home, "away_team": away, "home_score": hs, "away_score": as_}
    return [g("2026-11-01", "Detroit Pistons", "Boston Celtics", 110, 100),
            g("2026-11-05", "Miami Heat", "Detroit Pistons", 120, 101),
            g("2026-11-09", "Detroit Pistons", "Miami Heat", 99, 98),
            g("2026-11-12", "Boston Celtics", "Miami Heat", 105, 90),
            g("2026-11-20", "Utah Jazz", "Detroit Pistons", 95, 112),
            g("2026-11-25", "Utah Jazz", "Boston Celtics", 130, 100)]


def test_team_form_from_the_results_table():
    form = cardinfo.team_form("basketball_nba", "Detroit Pistons", "Boston Celtics", "2026-12-01T00:10:00Z", _games())
    away, home = form["teams"]
    assert home["team"] == "Detroit Pistons" and (home["record"]["w"], home["record"]["l"]) == (3, 1)
    assert (home["venue_record"]["w"], home["venue_record"]["l"]) == (2, 0) and home["venue"] == "at home"
    assert (away["record"]["w"], away["record"]["l"]) == (1, 2) and away["venue"] == "on the road"
    assert home["last"][0]["opponent"] == "Utah Jazz" and home["last"][0]["result"] == "W"     # newest first
    assert home["streak"] == "W2" and home["rest_days"] == (date(2026, 11, 30) - date(2026, 11, 20)).days
    assert home["margin_rank"] == 2 and home["teams"] == 4             # the Jazz average +6.5, the Pistons +2.25
    assert form["h2h"] == [{"date": "2026-11-01", "home_team": "Detroit Pistons", "winner": "Detroit Pistons", "score": "110-100"}]
    assert "ats" not in home                                   # NBA: no closing lines in the table
    # games on or after the game's day don't count
    early = cardinfo.team_form("basketball_nba", "Detroit Pistons", "Boston Celtics", "2026-11-06T00:10:00Z", _games())
    assert early["teams"][1]["record"]["n"] == 1                 # 7:10 pm ET Nov 5: only the Nov 1 game counts
    assert cardinfo.team_form("basketball_nba", "Nobody", "No One", "2026-12-01T00:10:00Z", _games()) is None


def test_player_lines_every_book_and_the_model_curve():
    book = quotes.QuoteBook(book_rows(), T_PICK)
    p = cardinfo.player_lines(book.rows, EV, "player_points", TATUM, 25.5, "Over", book.prop_fairs)
    assert p["stat"] == "points" and {b["point"] for b in p["books"]} == {21.5, 23.5, 25.5, 27.5, 29.5}
    assert all(0 < b["over_fair"] < 1 for b in p["books"])
    lows = [b["over_fair"] for b in p["books"] if b["book"] == "bovada"]
    assert lows == sorted(lows, reverse=True)                  # higher lines are harder to clear
    assert p["model"] and p["model"]["points"][0]["over"] > p["model"]["points"][-1]["over"]
    assert p["fair"]["source"] == "consensus" and p["fair"]["n_books"] >= 3
    assert cardinfo.player_lines(book.rows, EV, "player_points", "Nobody", None, None) is None


def test_api_card_info_and_pickem(monkeypatch):
    book = quotes.QuoteBook(book_rows(), T_PICK)
    monkeypatch.setattr(quotes, "current", lambda now: book)
    monkeypatch.setattr(app_module, "now_utc", lambda: T_PICK)
    monkeypatch.setattr(app_module.feed, "ledger_entries", lambda: [])
    monkeypatch.setattr(app_module.stats, "load_doc", lambda sport: {"games": []})
    c = TestClient(app_module.app)
    d = c.get("/api/card-info", params={"event_id": EV, "market": "player_points", "side": "Over", "point": 25.5,
                                        "player": TATUM}, headers=HDR).json()
    assert d["player"]["player"] == TATUM and d["form"] is None and d["forecast"] is None
    assert c.get("/api/card-info", params={"event_id": "nope", "market": "h2h"}, headers=HDR).json()["form"] is None
    monkeypatch.setattr(app_module, "_state", lambda: {})
    b = c.get("/api/pickem", headers=HDR).json()
    assert b["legs"] == [] and b["pairs"] == [] and b["break_even"] == pytest.approx(0.5774, abs=1e-4)
