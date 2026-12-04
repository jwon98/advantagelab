"""Referee: results, closing line, CLV and grades. Uses the real /scores response from Dec 4, 2026
(Heat 125, Wizards 121) with sportsbook rows built around it."""

import json
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from advantagelab import collector, referee, risk, snapshots
from advantagelab.ledger import Ledger, MemoryBackend
from advantagelab.scouts import price
from advantagelab.sources import odds_api
from advantagelab.timeutil import iso
from tests.conftest import FIXTURES
from tests.oddsrows import AWAY, HOME, h2h, outlier_market, spread

NBA = "basketball_nba"
HEAT_GAME = "8710b631f69438db26a552b01d05929e"          # real id: Wizards at Heat, final 125-121
T_PICK = datetime(2026, 12, 3, 16, 0, tzinfo=timezone.utc)        # 11 am ET pick window
START = datetime(2026, 12, 4, 0, 50, tzinfo=timezone.utc)         # start on the pick (scores say 00:41)
T_CLOSE = datetime(2026, 12, 4, 0, 31, tzinfo=timezone.utc)
T_GRADE = datetime(2026, 12, 4, 11, 0, tzinfo=timezone.utc)
BOOKS = ["pinnacle", "draftkings", "betmgm", "betrivers", "fanduel"]


def real_scores():
    with open(os.path.join(FIXTURES, "odds_scores_nba.json"), encoding="utf-8") as f:
        return json.load(f)


def heat_result():
    rows = odds_api.normalize_scores(real_scores(), iso(T_GRADE))
    return {r["event_id"]: r for r in rows}[HEAT_GAME]


def ml_pick_rows():
    return outlier_market(ts=T_PICK, start=START, event=HEAT_GAME)      # FanDuel Wizards at 2.40


def closing_rows(home=1.70, away=2.25, at=T_CLOSE):
    return [r for b in BOOKS for r in h2h(b, home, away, ts=at, start=START, event=HEAT_GAME)]


def logged_pick(rows, ledger=None):
    ledger = ledger or Ledger(MemoryBackend())
    (pick,) = risk.review(price.scout(rows), T_PICK).picks
    return ledger, ledger.append_pick(pick, T_PICK)


# --- results ---------------------------------------------------------------------------------------------

def test_real_scores_normalize():
    r = heat_result()
    assert (r["home_team"], r["home_score"], r["away_team"], r["away_score"]) == (HOME, 125, AWAY, 121)
    assert r["completed"] and r["commence_time"] == "2026-12-04T00:41:00Z"
    upcoming = [x for x in odds_api.normalize_scores(real_scores(), "t") if not x["completed"]]
    assert upcoming and all(x["home_score"] is None for x in upcoming)


@pytest.mark.parametrize("market,side,point,expected", [
    ("h2h", HOME, None, "win"), ("h2h", AWAY, None, "loss"),
    ("spreads", HOME, -3.5, "win"), ("spreads", HOME, -4.0, "push"), ("spreads", HOME, -4.5, "loss"),
    ("spreads", AWAY, 4.5, "win"), ("spreads", AWAY, 3.5, "loss"),
    ("totals", "Over", 245.5, "win"), ("totals", "Under", 245.5, "loss"), ("totals", "Over", 246.0, "push"),
])
def test_bet_result_heat_125_wizards_121(market, side, point, expected):
    assert referee.bet_result(market, side, point, HOME, AWAY, 125, 121) == expected


def test_tie_moneyline_is_a_push_and_unknown_side_fails():
    assert referee.bet_result("h2h", HOME, None, HOME, AWAY, 20, 20) == "push"
    with pytest.raises(ValueError):
        referee.bet_result("h2h", "Boston Celtics", None, HOME, AWAY, 1, 0)


# --- closing line and grade -------------------------------------------------------------------------------

def test_grade_with_closing_line_value():
    ledger, entry = logged_pick(ml_pick_rows())
    after_tip = closing_rows(1.30, 3.60, at=datetime(2026, 12, 4, 0, 45, tzinfo=timezone.utc))  # live prices
    odds = ml_pick_rows() + closing_rows() + after_tip
    g = referee.grade_pick(entry, heat_result(), odds, T_GRADE)

    # Wizards lost 121-125
    assert (g["result"], g["outcome"], g["return_per_100"], g["profit"]) == ("loss", 0, -100.0, -19.23)
    # closing = the 00:31 snapshot, because the real tip-off (00:41) is earlier than the pick's 00:50
    assert g["close"]["at"] == "2026-12-04T00:31:00Z" and g["close"]["minutes_before_start"] == 10.0
    close_fair = 1.70 / (1.70 + 2.25)
    assert g["fair_prob_at_close"] == pytest.approx(close_fair)
    assert g["close"]["sharp_prob"] == pytest.approx(close_fair)
    assert g["close"]["venue_price_decimal"] == 2.25 and g["close"]["books"] == 5
    assert g["clv_price"] == pytest.approx(2.40 / 2.25 - 1)          # +6.7% better odds than the close
    assert g["clv_prob"] == pytest.approx(close_fair * 2.40 - 1)     # +3.3% expected return at close
    assert g["grader_version"] == referee.GRADER_VERSION


def test_no_closing_line_when_nothing_was_recorded_after_the_pick():
    """Only the pick's own pull exists before the start: CLV would just echo our edge, so it stays empty."""
    ledger, entry = logged_pick(ml_pick_rows())
    g = referee.grade_pick(entry, heat_result(), ml_pick_rows(), T_GRADE)
    assert g["result"] == "loss"
    assert g["clv_prob"] is None and g["clv_price"] is None and g["fair_prob_at_close"] is None
    assert "between the pick and the start" in g["close"]["note"]


def test_winning_side_profit():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += h2h(b, 2.10, 1.80, ts=T_PICK, start=START, event=HEAT_GAME)
    rows += h2h("fanduel", 2.40, 1.62, ts=T_PICK, start=START, event=HEAT_GAME)   # Heat at 2.40
    _ledger, entry = logged_pick(rows)
    g = referee.grade_pick(entry, heat_result(), rows, T_GRADE)
    assert g["result"] == "win" and g["profit"] == pytest.approx(19.23 * 1.40, abs=0.01)
    assert g["return_per_100"] == pytest.approx(140.0)


def test_line_moved_leaves_clv_empty_and_says_why():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += spread(b, -5.5, 1.91, 1.91, ts=T_PICK, start=START, event=HEAT_GAME)
    rows += spread("fanduel", -5.5, 1.80, 2.05, ts=T_PICK, start=START, event=HEAT_GAME)   # Wizards +5.5
    _ledger, entry = logged_pick(rows)
    close = [r for b in BOOKS for r in spread(b, -6.5, 1.91, 1.91, ts=T_CLOSE, start=START, event=HEAT_GAME)]
    g = referee.grade_pick(entry, heat_result(), rows + close, T_GRADE)
    assert g["result"] == "win"                                        # lost by 4 with +5.5
    assert g["clv_prob"] is None and g["clv_price"] is None
    assert "line moved" in g["close"]["note"] and "-6.5 for Miami Heat" in g["close"]["note"]


def test_no_prices_before_start():
    _ledger, entry = logged_pick(ml_pick_rows())
    g = referee.grade_pick(entry, heat_result(), [], T_GRADE)
    assert g["clv_prob"] is None and "No prices" in g["close"]["note"]


# --- the run ----------------------------------------------------------------------------------------------

def test_run_grades_waits_voids_and_regrades(monkeypatch):
    ledger, heat = logged_pick(ml_pick_rows())
    later = outlier_market(ts=T_PICK, start=T_GRADE + timedelta(hours=8), event="evt-later")
    (p2,) = risk.review(price.scout(later), T_PICK).picks
    ledger.append_pick(p2, T_PICK)
    old_t = T_GRADE - timedelta(days=5)
    old = outlier_market(ts=old_t, start=old_t + timedelta(hours=6), event="evt-postponed")
    (p3,) = risk.review(price.scout(old), old_t).picks
    ledger.append_pick(p3, old_t)

    odds = ml_pick_rows() + closing_rows()
    rep = referee.run(T_GRADE, results={HEAT_GAME: heat_result()}, ledger=ledger,
                      odds_loader=lambda *_a: odds)
    assert [g["seq"] for g in rep["graded"]] == [heat["seq"]]
    assert [v["seq"] for v in rep["voided"]] == [3] and rep["waiting"] == 1
    assert referee.summary(rep) == "1 graded, 1 voided, 1 waiting"

    again = referee.run(T_GRADE + timedelta(hours=1), results={HEAT_GAME: heat_result()}, ledger=ledger,
                        odds_loader=lambda *_a: odds)
    assert again["graded"] == [] and again["pending"] == 1             # only the later game is left

    monkeypatch.setattr(referee, "GRADER_VERSION", referee.GRADER_VERSION + 1)   # a grading fix: re-grade all
    redo = referee.run(T_GRADE + timedelta(hours=2), results={HEAT_GAME: heat_result()}, ledger=ledger,
                       odds_loader=lambda *_a: odds)
    assert len(redo["graded"]) == 1 and len(redo["voided"]) == 1
    assert ledger.latest_grades()[1]["body"]["grader_version"] == referee.GRADER_VERSION
    assert ledger.verify()["ok"]


def test_run_reads_saved_snapshots():
    ledger, _ = logged_pick(ml_pick_rows())
    snapshots.save("odds_api", NBA, "odds_pick", T_PICK, [], ml_pick_rows())
    snapshots.save("odds_api", NBA, "odds_closing", T_CLOSE, [], closing_rows())
    snapshots.save("odds_api", NBA, "scores", T_GRADE, real_scores(),
                   odds_api.normalize_scores(real_scores(), iso(T_GRADE)))
    rep = referee.run(T_GRADE, ledger=ledger)
    (g,) = rep["graded"]
    assert g["result"] == "loss" and g["clv_prob"] == pytest.approx(1.70 / 3.95 * 2.40 - 1)


def test_one_bad_pick_does_not_block_the_rest():
    ledger, _ = logged_pick(ml_pick_rows())
    bad = {**heat_result(), "home_team": "Somebody Else", "away_team": "Another Team"}
    rep = referee.run(T_GRADE, results={HEAT_GAME: {**bad, "home_score": 1, "away_score": 0}},
                      ledger=ledger, odds_loader=lambda *_a: [])
    assert rep["graded"] == [] and rep["errors"] and rep["errors"][0]["seq"] == 1
    assert "but the pick is for" in rep["errors"][0]["error"]
    assert referee.pending_picks(ledger)                     # still ungraded, will be retried


def test_home_and_away_listed_the_other_way_round():
    _ledger, entry = logged_pick(ml_pick_rows())
    r = heat_result()
    flipped = {**r, "home_team": r["away_team"], "away_team": r["home_team"],
               "home_score": r["away_score"], "away_score": r["home_score"]}
    g = referee.grade_pick(entry, flipped, [], T_GRADE)
    assert (g["home_score"], g["away_score"], g["result"]) == (125, 121, "loss")


# --- collector: when to pay for scores ------------------------------------------------------------------

def state_with(starts: dict[str, datetime], scores_at: datetime | None = None) -> dict:
    s = {"to_score": {NBA: {eid: iso(t) for eid, t in starts.items()}}, "credits": {"remaining": 400}}
    if scores_at:
        s["scores_at"] = {NBA: iso(scores_at)}
    return s


def test_scores_due_rules():
    now = T_GRADE
    assert collector.scores_due(state_with({"a": now - timedelta(hours=2)}), now) == {}             # still playing
    assert "a" in collector.scores_due(state_with({"a": now - timedelta(hours=3)}), now)[NBA]
    assert collector.scores_due(state_with({"a": now - timedelta(hours=3)}, now - timedelta(minutes=30)), now) == {}
    late = {"a": now - timedelta(hours=10)}                                                         # postponed?
    assert collector.scores_due(state_with(late, now - timedelta(hours=2)), now) == {}
    assert collector.scores_due(state_with(late, now - timedelta(hours=13)), now)
    expired = state_with({"a": now - timedelta(hours=80)})
    assert collector.scores_due(expired, now) == {}
    assert collector.drop_expired(expired, now) == ["a"] and expired["to_score"][NBA] == {}


def test_collect_scores_pays_once_and_clears_finished_games():
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        return httpx.Response(200, json=real_scores(), headers={
            "x-requests-remaining": "398", "x-requests-used": "102", "x-requests-last": "2"})

    api = odds_api.OddsAPI(api_key="test-key", base="https://odds.test/v4", transport=httpx.MockTransport(handler))
    start = datetime(2026, 12, 4, 0, 41, tzinfo=timezone.utc)
    state = state_with({HEAT_GAME: start, "evt-still-playing": T_GRADE - timedelta(hours=3)})
    out = collector.collect_scores(api, state, T_GRADE)

    (req,) = calls
    assert req.url.path.endswith("/sports/basketball_nba/scores")
    assert req.url.params["daysFrom"] == "1"
    assert set(req.url.params["eventIds"].split(",")) == {HEAT_GAME, "evt-still-playing"}
    assert out[NBA]["final"] == 3 and out[NBA]["credits_spent"] == 2      # the fixture has 3 finished games
    assert state["to_score"][NBA] == {"evt-still-playing": iso(T_GRADE - timedelta(hours=3))}
    assert state["spent"][collector.et_day(T_GRADE)] == 2
    assert snapshots.list_rows("odds_api", "2026-12-04", NBA, "scores")
    assert out[NBA]["referee"]["summary"] == "0 graded, 0 voided, 0 waiting; mock bets: 0 settled, 0 voided, 0 waiting"

    assert collector.collect_scores(api, state, T_GRADE + timedelta(minutes=5)) == {}     # not again so soon
    assert len(calls) == 1


def test_collect_scores_respects_the_credit_floor():
    state = state_with({HEAT_GAME: T_GRADE - timedelta(hours=5)})
    state["credits"]["remaining"] = collector.CLOSING_FLOOR + 1
    out = collector.collect_scores(None, state, T_GRADE)
    assert "credits" in out[NBA]["skipped"]
