"""The card builder: fact sheet, number checks, the Trend agent's SQL checks, Advocate/Skeptic/Editor, batching."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import cardbuilder as cb, collector, feed, quotes, stats, users
from tests.fake_llm import FakeLLM
from tests.oddsrows import AWAY, HOME
from tests.test_feed import NOW, a_pick_entry, market_rows


def nba_games():
    """Heat: 12 home games this season, 8 wins. Two back-to-backs. Wizards: 10 road games."""
    games, d = [], date(2026, 10, 25)
    for i in range(12):
        win = i < 8
        games.append({"sport": "basketball_nba", "game_id": f"h{i}", "season": 2026, "game_date": (d + timedelta(days=3 * i)).isoformat(),
                      "week": None, "playoff": False, "neutral": False, "home_team": HOME, "away_team": "Boston Celtics",
                      "home_score": 110 if win else 100, "away_score": 104, "home_line": None, "total_line": None})
    for i in range(10):
        games.append({"sport": "basketball_nba", "game_id": f"w{i}", "season": 2026, "game_date": (d + timedelta(days=3 * i + 1)).isoformat(),
                      "week": None, "playoff": False, "neutral": False, "home_team": "Boston Celtics", "away_team": AWAY,
                      "home_score": 115, "away_score": 101, "home_line": None, "total_line": None})
    return games


@pytest.fixture
def setup(monkeypatch):
    stats.save("basketball_nba", nba_games(), NOW, "test")
    rows = market_rows()
    led, _ = a_pick_entry(rows)
    book = quotes.QuoteBook(rows, NOW)
    cards = feed.build(book, led.picks(), {**users.DEFAULT_SETTINGS}, NOW, set(), {})
    return {"book": book, "cards": cards, "fake": FakeLLM(), "store": cb.MemoryStore(), "rows": rows, "led": led}


def run(s, **kw):
    return cb.build_due(NOW, store=s["store"], gen=s["fake"], cards_and_book=(s["cards"], s["book"]), **kw)


# --- numbers -----------------------------------------------------------------------------------------------

def test_numbers_ignore_team_names_and_keep_precision():
    assert cb.numbers_in("San Francisco 49ers are 9–3, +140, $7.96 per $100, 45%") == [
        (9.0, 0), (3.0, 0), (140.0, 0), (7.96, 2), (100.0, 0), (45.0, 0)]
    assert cb.number_supported(45.0, 0, [45.23]) and not cb.number_supported(45.0, 0, [45.6])
    assert cb.number_supported(7.96, 2, [7.96]) and not cb.number_supported(7.9, 1, [7.96 + 0.1])


def test_check_point_catches_invented_numbers_banned_words_and_missing_facts():
    facts = {"F3": cb.fact("F3", "Fair chance: 45.2%", 45.234), "F6": cb.fact("F6", "Expected value: +$7.96 per $100 bet")}
    assert cb.check_point({"text": "Fair chance is about 45%.", "facts": ["F3"]}, facts) is None
    assert cb.check_point({"text": "Worth +$7.96 per $100.", "facts": ["F6"]}, facts) is None
    assert "61" in cb.check_point({"text": "It wins 61% of the time.", "facts": ["F3"]}, facts)
    assert "isn't in the cited facts" in cb.check_point({"text": "Worth +$7.96.", "facts": ["F3"]}, facts)
    assert "banned" in cb.check_point({"text": "A lock.", "facts": ["F3"]}, facts)
    assert "cites no fact" in cb.check_point({"text": "Good value.", "facts": ["F99"]}, facts)


# --- trends ------------------------------------------------------------------------------------------------

def test_verify_trend_fills_numbers_from_the_query_and_reruns_it():
    db = stats.StatsDB(nba_games())
    good = {"market": "h2h", "team": HOME, "sentence": "The Miami Heat have won {hits} of their {n} home games this season.",
            "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits FROM team_games WHERE team = '{HOME}' AND season = 2026 AND is_home"}
    t, why = cb.verify_trend(good, db, 6)
    assert why is None and t["sentence"] == "The Miami Heat have won 8 of their 12 home games this season."
    assert t["rerun_matched"] and t["n"] == 12 and t["hits"] == 8
    assert t["score"] == pytest.approx(abs(8 / 12 - 0.5) * 12 ** 0.5, rel=1e-3)

    def why_of(**change):
        return cb.verify_trend({**good, **change}, db, 6)[1]
    assert "isn't a placeholder" in why_of(sentence="The Heat won 8 of {n}.")
    assert "predicts" in why_of(sentence="The Heat will win {hits} of {n}.")
    assert "SQL refused" in why_of(sql="SELECT COUNT(*) AS n FROM read_csv_auto('x.csv')")
    assert "rows, not 1" in why_of(sql="SELECT team, COUNT(*) AS n FROM team_games GROUP BY team")
    assert "placeholders the query doesn't return" in why_of(sentence="{wins} of {n}")
    assert "sample too small" in why_of(sql=good["sql"] + " AND game_no <= 3", sentence="{hits} of {n} home games.")


def test_a_trend_against_a_threshold_must_state_it():
    """Found by the trend judge (evals/judge_trends.py): "under the projected line" hid that the query used
    today's 224.5 for every past game. The number has to be in the sentence."""
    db = stats.StatsDB(nba_games())
    base = f"FROM team_games WHERE team = '{HOME}' AND season = 2026"
    vague = {"sentence": "Heat games stayed under the projected line in {hits} of {n} games this season.",
             "sql": f"SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE total_points < 224.5) AS hits {base}"}
    assert "doesn't state the threshold 224.5" in cb.verify_trend(vague, db, 6)[1]
    named = {"sentence": "Heat games stayed under {line} total points in {hits} of {n} games this season.",
             "sql": f"SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE total_points < 224.5) AS hits, 224.5 AS line {base}"}
    t, why = cb.verify_trend(named, db, 6)
    assert why is None and "224.5 total points" in t["sentence"]
    margin = {"sentence": "The Heat lost by {line} or fewer points in {hits} of {n} games this season.",
              "sql": f"SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE margin >= -4) AS hits, 4 AS line {base}"}
    assert cb.verify_trend(margin, db, 6)[1] is None                    # -4 is stated as "4 or fewer"
    assert cb.thresholds("SELECT 1 FROM t WHERE total_points > 230 AND margin <= -3.5 AND season = 2026") == [230, -3.5]


# --- the whole team ----------------------------------------------------------------------------------------

def test_build_due_writes_checked_cards_with_trends(setup):
    rep = run(setup)
    assert rep["cards"] == 3 and rep["due"] == 3 and rep["built"] == 3 and not rep["failed"]
    assert setup["fake"].calls.count("trend") == 1                      # one Trend agent call for the game
    assert rep["tokens"]["input"] == 1000 * (1 + 3 * 3)                  # trend once + 3 agents × 3 cards

    edge = next(c for c in setup["cards"] if c["kind"] == "edge")
    doc = setup["store"].get_card(edge["bet_key"])
    assert doc["trend"]["sentence"] == "The Miami Heat have won 8 of their 12 home games this season."
    assert doc["editor_used"] and doc["summary"].startswith("A small positive value")
    assert [p["facts"] for p in doc["pros"]] == [["F6"], ["T1"]]
    assert "+$" in doc["pros"][0]["text"] and doc["cons"][0]["facts"] == ["F4"]
    reasons = " ".join(d["why"] for d in doc["dropped"])
    assert "isn't in the cited facts" in reasons and "banned wording" in reasons and "cites no fact" in reasons
    trends = setup["store"].get_trends(edge["event_id"])
    assert len(trends["verified"]) == 2 and len(trends["dropped"]) == 3
    totals = next(c for c in setup["cards"] if c["market"] == "totals")
    assert "averaged" in setup["store"].get_card(totals["bet_key"])["trend"]["sentence"]   # its own bet type first


def test_unchanged_facts_are_not_rebuilt_and_new_prices_are(setup):
    run(setup)
    calls = len(setup["fake"].calls)
    assert run(setup)["due"] == 0 and len(setup["fake"].calls) == calls
    def reprice(ts):
        book = quotes.QuoteBook(market_rows(fanduel_away=2.30, ts=ts), NOW)     # FanDuel moves to +130
        setup["book"] = book
        setup["cards"] = feed.build(book, setup["led"].picks(), {**users.DEFAULT_SETTINGS}, NOW, set(), {})
    reprice(NOW)                                                         # same pull time (like a Kalshi-only move)
    assert run(setup)["due"] == 0
    reprice(NOW + timedelta(minutes=1))                                  # a newer sportsbook pull
    rep = run(setup)
    assert rep["due"] == 1 and setup["fake"].calls.count("trend") == 1   # only the moneyline changed. Trends reused


def test_editor_failure_falls_back_to_the_checked_points(setup):
    setup["fake"].break_editor = True
    run(setup)
    doc = setup["store"].get_card(setup["cards"][0]["bet_key"])
    assert not doc["editor_used"] and doc["summary"] is None
    assert [p["facts"] for p in doc["pros"]] == [["F6"], ["T1"]]
    assert any(d["agent"] == "editor" for d in doc["dropped"])


def test_kalshi_only_moves_wait_for_the_next_sportsbook_pull(setup):
    run(setup)
    edge = next(c for c in setup["cards"] if c["kind"] == "edge")
    old = setup["store"].get_card(edge["bet_key"])
    card = {**edge, "_facts_hash": "changed", "_stats_version": old["stats_version"], "_book_pull": old["book_pull"]}
    assert not cb.is_due(card, old, NOW)                                     # same sportsbook pull: wait
    assert cb.is_due({**card, "_book_pull": "9999"}, old, NOW)               # a newer pull: rewrite
    assert cb.is_due({**card, "_stats_version": "new results"}, old, NOW)    # new results data: rewrite
    soon = {**card, "_book_pull": "9999", "commence_time": (NOW + timedelta(minutes=10)).isoformat()}
    assert not cb.is_due(soon, old, NOW) and cb.is_due(soon, None, NOW)      # about to start: keep unless missing


def test_words_hidden_when_the_users_best_price_differs(setup):
    run(setup)
    words = cb.load_upcoming(NOW, setup["store"])
    edge = dict(next(c for c in setup["cards"] if c["kind"] == "edge"))
    moved = {**edge, "venue": "draftkings", "price_american": 110}
    feed.attach_writeups([edge, moved], words)
    assert edge["writeup"]["pros"] and "other_price" not in edge["writeup"]
    w = moved["writeup"]
    assert w["pros"] == [] and w["trend"] and w["other_price"]["price_american"] == edge["price_american"]


def test_time_budget_leaves_work_for_the_next_run(setup):
    rep = run(setup, budget_seconds=0)
    assert rep["built"] == 0 and rep["left"] == 3
    assert run(setup, max_cards=1)["left"] == 2


def test_no_results_data_means_no_trend_but_still_words(setup):
    stats.save("basketball_nba", [], NOW, "test")
    stats.clear_cache()
    snapshot = stats.load_doc("basketball_nba")
    assert snapshot["finals"] == 0
    run(setup)
    doc = setup["store"].get_card(setup["cards"][0]["bet_key"])
    assert doc["trend"] is None and doc["pros"]


# --- what the feed shows -----------------------------------------------------------------------------------

def test_feed_attaches_words_and_falls_back_to_the_games_trend(setup):
    run(setup)
    words = cb.load_upcoming(NOW, setup["store"])
    cards = [dict(c) for c in setup["cards"]]
    over = next(c for c in cards if c["market"] == "totals")
    other = {**over, "bet_key": over["bet_key"].replace("Over", "Under"), "id": "x"}
    assert other["bet_key"] != over["bet_key"]
    feed.attach_writeups(cards + [other], words)
    assert cards[0]["writeup"]["pros"] and cards[0]["writeup"]["trend"]["sql"].startswith("SELECT")
    assert other["writeup"]["pros"] == [] and other["writeup"]["trend"] and other["writeup"]["other_side"]
    assert cards[0]["writeup"]["pros"][0]["facts"][0]["text"].startswith("Expected value")


def test_api_feed_includes_words(monkeypatch, setup):
    run(setup)
    monkeypatch.setattr(cb, "default_store", lambda: setup["store"])
    monkeypatch.setattr(app_module, "now_utc", lambda: NOW)
    monkeypatch.setattr(app_module.quotes, "current", lambda now: setup["book"])
    monkeypatch.setattr(app_module.feed, "ledger_picks", setup["led"].picks)
    monkeypatch.setattr(app_module.feed, "load_history", lambda now: {})
    cards = TestClient(app_module.app).get("/api/feed").json()["cards"]
    assert all(c["writeup"] and c["writeup"]["pros"] for c in cards)


def test_collector_writes_cards_only_when_something_changed(monkeypatch):
    calls = []
    monkeypatch.setattr(cb, "build_safely", lambda now: calls.append(now) or {"built": 1, "left": 0, "failed": []})
    state = {}
    collector.write_cards(state, NOW, changed=False)                     # first run: nothing built yet
    assert len(calls) == 1 and state["cards"]["pending"] is False
    assert collector.write_cards(state, NOW, changed=False) is None      # nothing new, nothing left
    monkeypatch.setattr(cb, "build_safely", lambda now: calls.append(now) or {"built": 1, "left": 4, "failed": []})
    collector.write_cards(state, NOW, changed=True)
    assert state["cards"]["pending"] is True                             # leftovers: the next run continues
    collector.write_cards(state, NOW, changed=False)
    assert len(calls) == 3
    # a new card builder version rewrites once, even with nothing new (the feed hides older words)
    monkeypatch.setattr(cb, "build_safely", lambda now: calls.append(now) or {"built": 1, "left": 0, "failed": []})
    state["cards"] = {"pending": False, "version": cb.CARD_VERSION - 1}
    collector.write_cards(state, NOW, changed=False)
    assert len(calls) == 4 and state["cards"]["version"] == cb.CARD_VERSION
    assert collector.write_cards(state, NOW, changed=False) is None


def test_build_safely_respects_the_switch(monkeypatch):
    assert cb.build_safely(NOW) == {"skipped": "CARD_BUILDER is off"}


def test_only_new_prices_or_results_count_as_changes():
    assert collector.cards_may_change([{"done": True}], None)
    assert collector.cards_may_change([], {"americanfootball_nfl": {"games": 10, "finals": 8}})
    assert not collector.cards_may_change([{"done": False}], {"basketball_nba": {"skipped": "no key"}})
    assert not collector.cards_may_change([], {"americanfootball_nfl": {"error": "HTTPError"}})


# --- trend direction and bet type --------------------------------------------------------------------------------

def _trend(sentence, hits, n, market="totals"):
    return {"market": market, "sentence": sentence, "hits": hits, "n": n, "sql": "SELECT 1", "score": 1}


def test_a_card_only_gets_trends_for_its_own_bet_type():
    trends = [_trend("Totals.", 7, 21), _trend("Wins.", 6, 10, "h2h"), _trend("General.", 5, 9, "any")]
    assert [t["sentence"] for t in cb.trends_for_card(trends, "spreads")] == ["General."]
    assert [t["sentence"] for t in cb.trends_for_card(trends, "totals")] == ["Totals.", "General."]


def test_code_works_out_which_side_of_a_total_a_trend_favors():
    under_33 = _trend("Games involving the Pistons have stayed under 206.5 total points in 7 of their 21 contests.", 7, 21)
    assert cb.trend_favors(under_33, "totals") == "Over"               # mostly went over
    assert cb.trend_favors(_trend("Games went under 220.5 in 9 of 12.", 9, 12), "totals") == "Under"
    assert cb.trend_favors(_trend("Games went over 220.5 in 4 of 12.", 4, 12), "totals") == "Under"
    assert cb.trend_favors(_trend("Games went over 220.5 in 6 of 12.", 6, 12), "totals") is None      # even split
    assert cb.trend_favors(_trend("Games averaged 221 points.", None, 12), "totals") is None          # no rate
    assert cb.trend_favors(_trend("Under in 3, over in 9 of 12.", 3, 12), "totals") is None          # both words
    assert cb.trend_favors(under_33, "spreads") is None                                              # not a totals card
    f = cb.trend_fact("T1", under_33, {"market": "totals"})
    assert f["text"].endswith("That is 33% of the games.") and f["favors"] == "Over" and 33 in f["values"]


def _scripted(pros, cons, ed_pros, ed_cons):
    def gen(prompt, schema, system=None, thinking=None, timeout_ms=None):
        if schema is cb.POINTS_SCHEMA:
            return {"points": pros}, {}
        if schema is cb.SKEPTIC_SCHEMA:
            return {"points": cons, "critiques": []}, {}
        return {"summary": "Balanced.", "pros": ed_pros, "cons": ed_cons}, {}
    return gen


def test_a_pro_resting_on_a_trend_for_the_other_side_is_dropped():
    card = {"bet": "Under 206.5", "venue_name": "DraftKings", "price_american": -110, "market": "totals", "side": "Under"}
    facts = [cb.fact("F3", "Fair chance: 50.5%"),
             cb.trend_fact("T1", _trend("Pistons games stayed under 206.5 in 7 of their 21 games.", 7, 21), card),
             cb.trend_fact("T2", _trend("Celtics games went under 206.5 in 15 of their 22 games.", 15, 22), card)]
    wrong_pro = {"text": "Pistons games stayed under 206.5 in 7 of their 21 games.", "facts": ["T1"]}
    right_pro = {"text": "Celtics games went under 206.5 in 15 of their 22 games.", "facts": ["T2"]}
    wrong_con = {"text": "Celtics games went under 206.5 in 15 of their 22 games.", "facts": ["T2"]}
    right_con = {"text": "Pistons games went over 206.5 in most games: 33% stayed under.", "facts": ["T1"]}
    fair = {"text": "The fair chance is 50.5%.", "facts": ["F3"]}
    out = cb.debate(card, facts, gen=_scripted([wrong_pro, right_pro], [wrong_con, right_con, fair],
                                               [wrong_pro, right_pro], [wrong_con, right_con, fair]))
    assert [p["facts"] for p in out["pros"]] == [["T2"]]
    assert [p["facts"] for p in out["cons"]] == [["T1"], ["F3"]]
    whys = [d["why"] for d in out["dropped"]]
    assert "T1 is a trend that favors the Over, not this bet" in whys
    assert "T2 is a trend that favors this bet, so it isn't a con" in whys
    # spreads and moneylines aren't direction-checked by code (the prompt asks the agents to check)
    spread = {**card, "market": "spreads", "side": "Detroit Pistons"}
    out = cb.debate(spread, facts, gen=_scripted([wrong_pro], [wrong_con], [wrong_pro], [wrong_con]))
    assert out["pros"] and out["cons"]


def test_words_from_an_older_card_builder_are_not_shown(setup):
    run(setup)
    store = setup["store"]
    key = next(iter(store.cards))
    store.cards[key] = {**store.cards[key], "card_version": cb.CARD_VERSION - 1}
    words = cb.load_upcoming(NOW, store)
    assert key not in words and len(words) == len(store.cards) - 1
