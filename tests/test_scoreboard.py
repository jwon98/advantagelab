"""Scoreboard: baselines from recorded prices, agent stats from the ledger, the user's record, the rebuild."""

from datetime import timedelta
from statistics import mean, stdev

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import collector, oddsmath, scoreboard, snapshots
from advantagelab.ledger import Ledger, MemoryBackend
from advantagelab.risk import review
from advantagelab.scouts import price
from tests.oddsrows import AWAY, HOME, NOW, h2h, spread, total

START = NOW + timedelta(hours=8)
CLOSE_AT = START - timedelta(minutes=10)
BOOKS = ["pinnacle", "draftkings", "betmgm", "betrivers"]


def pick_pull(event="evt-1", ts=NOW, start=START):
    rows = []
    for b in BOOKS:
        rows += h2h(b, 1.80, 2.10, ts=ts, start=start, event=event)
        rows += total(b, 221.5, 1.91, 1.91, ts=ts, start=start, event=event)
    rows += h2h("fanduel", 1.62, 2.40, ts=ts, start=start, event=event)
    return rows


def closing_pull(event="evt-1", start=START):
    rows = []
    for b in BOOKS + ["fanduel"]:
        rows += h2h(b, 1.70, 2.25, ts=CLOSE_AT, start=start, event=event)
    return [{**r, "pull": "closing"} for r in rows]


def final(home_score, away_score, event="evt-1", start=START):
    return {"event_id": event, "sport": "basketball_nba", "commence_time": start.isoformat().replace("+00:00", "Z"),
            "home_team": HOME, "away_team": AWAY, "home_score": home_score, "away_score": away_score,
            "completed": True}


def fair_of(prices_by_book, side_index):
    return mean(oddsmath.no_vig_probs(p)[side_index] for p in prices_by_book)


# --- statistics ----------------------------------------------------------------------------------------------

def test_interval_is_mean_plus_minus_1_96_standard_errors():
    vals = [-100.0, 50.0, 50.0, 40.0]
    iv = scoreboard.interval(vals)
    half = 1.96 * stdev(vals) / len(vals) ** 0.5
    assert iv["mean"] == pytest.approx(10.0) and iv["low"] == pytest.approx(10 - half) and iv["high"] == pytest.approx(10 + half)
    assert scoreboard.interval([5.0]) == {"n": 1, "mean": 5.0, "low": None, "high": None}
    assert scoreboard.interval([])["mean"] is None


# --- baselines ---------------------------------------------------------------------------------------------

def test_bench_rows_price_fair_chance_result_and_clv():
    odds = pick_pull() + closing_pull()
    rows = scoreboard.bench_rows(odds, {"evt-1": final(110, 104)})          # Heat win by 6, total 214
    by = {(r["market"], r["side"]): r for r in rows}
    assert set(by) == {("h2h", HOME), ("h2h", AWAY), ("totals", "Over"), ("totals", "Under")}

    away = by[("h2h", AWAY)]
    # fair chance from all five books at the pick pull, sides sorted by name (Miami Heat, Washington Wizards)
    prices = [[1.80, 2.10]] * 4 + [[1.62, 2.40]]
    assert away["fair_prob"] == pytest.approx(fair_of(prices, 1))
    assert (away["venue"], away["price_decimal"], away["priced_at"]) == ("fanduel", 2.40, "2026-12-05T16:00:00Z")
    assert (away["result"], away["outcome"], away["return_per_100"]) == ("loss", 0, -100.0)
    close_fair = oddsmath.no_vig_probs([1.70, 2.25])[1]
    assert away["clv_prob"] == pytest.approx(close_fair * 2.40 - 1)

    home = by[("h2h", HOME)]
    assert home["venue"] in ("betmgm", "betrivers", "draftkings") and home["price_decimal"] == 1.80
    assert home["return_per_100"] == pytest.approx(80.0) and home["outcome"] == 1
    under = by[("totals", "Under")]
    assert under["result"] == "win" and under["clv_prob"] is None            # no totals in the closing pull


def test_bench_ignores_prices_after_the_start_kalshi_and_unknown_teams():
    late = [{**r, "price_decimal": 9.0} for r in h2h("fanduel", 1.5, 9.0, ts=START + timedelta(minutes=5), start=START)]
    kalshi = [{**r, "book": "kalshi"} for r in h2h("draftkings", 1.5, 5.0, start=START)]
    rows = scoreboard.bench_rows(pick_pull() + late + kalshi, {"evt-1": final(110, 104)})
    away = next(r for r in rows if r["side"] == AWAY)
    assert away["price_decimal"] == 2.40 and away["clv_prob"] is None       # nothing between pick and start
    wrong = {**final(110, 104), "home_team": "Boston Celtics"}
    assert scoreboard.bench_rows(pick_pull(), {"evt-1": wrong}) == []


def test_bench_needs_two_books_behind_the_fair_chance():
    rows = h2h("pinnacle", 1.80, 2.10, start=START) + h2h("fanduel", 1.62, 2.40, start=START)
    assert len(scoreboard.bench_rows(rows, {"evt-1": final(1, 0)})) == 2
    assert scoreboard.bench_rows(h2h("fanduel", 1.62, 2.40, start=START), {"evt-1": final(1, 0)}) == []


def test_strategies_random_favorite_and_best_card():
    rows = scoreboard.bench_rows(pick_pull() + closing_pull(), {"evt-1": final(110, 104)})
    s = scoreboard.strategies(rows)
    assert len(s["random"]) == 2 and len(s["best_card"]) == 2 and len(s["favorite"]) == 1
    ml = next(x for x in s["random"] if x["market"] == "h2h")
    assert ml["return_per_100"] == pytest.approx((80.0 - 100.0) / 2)
    assert s["favorite"][0]["side"] == HOME
    best_ml = next(x for x in s["best_card"] if x["market"] == "h2h")
    assert best_ml["side"] == AWAY                                            # +140 at FanDuel is the better value
    assert best_ml["ev_per_100"] > next(r for r in rows if r["market"] == "h2h" and r["side"] == HOME)["ev_per_100"]


def test_calibration_bins_and_brier_count_each_market_once():
    rows = scoreboard.bench_rows(pick_pull(), {"evt-1": final(110, 104)})
    cal = scoreboard.calibration(rows)
    assert cal["markets"] == 2 and sum(b["n"] for b in cal["bins"]) == 4
    one_side = sorted(rows, key=lambda r: (r["market"], r["side"]))[::2]
    assert cal["brier"] == pytest.approx(oddsmath.brier([r["fair_prob"] for r in one_side], [r["outcome"] for r in one_side]))


# --- agents, ledger, you -----------------------------------------------------------------------------------

def graded_ledger():
    rows = pick_pull()
    (p,) = review(price.scout(rows), NOW).picks
    led = Ledger(MemoryBackend())          # its own ledger, so other fixtures' picks never collide with it
    entry = led.append_pick(p, NOW)
    from advantagelab import referee

    g = referee.grade_pick(entry, final(110, 104), rows + closing_pull(), NOW + timedelta(hours=12))
    led.append_grade(g, NOW + timedelta(hours=12))
    return led, p


def test_view_agents_baselines_ledger_and_sports():
    led, p = graded_ledger()
    bench = {"rows": scoreboard.bench_rows(pick_pull() + closing_pull(), {"evt-1": final(110, 104)}),
             "results": {"evt-1": final(110, 104)}, "built_at": "x", "first_day": "2026-12-04", "activity": {}}
    v = scoreboard.view(led.entries(), bench, [], [], NOW + timedelta(hours=13))
    nba = v["by_sport"]["basketball_nba"]["rows"]
    agent = nba[0]
    assert agent["key"] == "scout:price" and (agent["n"], agent["losses"], agent["open"]) == (1, 1, 0)
    assert agent["roi"]["mean"] == -100.0 and agent["profit"] == -p["stake"]
    assert agent["clv"]["mean"] == pytest.approx(100 * (oddsmath.no_vig_probs([1.70, 2.25])[1] * 2.40 - 1))
    assert [r["key"] for r in nba[1:]] == ["best_card", "favorite", "random"]
    assert v["by_sport"]["americanfootball_nfl"]["rows"][0]["n"] == 0        # no NFL picks: a zero row
    assert v["ledger"]["ok"] and v["ledger"]["entries"] == 2 and v["ledger"]["picks"] == 1
    assert v["by_sport"]["all"]["agent_brier"]["n"] == 1
    assert v["picks"][0]["status"] == "graded" and v["picks"][0]["result"] == "loss"


def test_view_shows_a_broken_chain():
    led, _ = graded_ledger()
    entries = led.entries()
    entries[0] = {**entries[0], "body": {**entries[0]["body"], "price_american": 999}}
    v = scoreboard.view(entries, None, [], [], NOW)
    assert not v["ledger"]["ok"] and "changed" in v["ledger"]["problem"]


def test_you_saves_passes_and_mock_bets():
    card = {"event_id": "evt-1", "market": "h2h", "side": AWAY, "point": None, "home_team": HOME, "away_team": AWAY,
            "venue": "fanduel", "price_decimal": 2.40}
    swipes = [{"action": "save", "card": card},
              {"action": "pass", "card": {**card, "side": HOME, "price_decimal": 1.80}},
              {"action": "save", "card": {**card, "event_id": "evt-2"}}]                # not finished yet
    bets = [{"status": "settled", "result": "win", "stake": 50.0, "profit": 40.0, "expected_profit": 1.0},
            {"status": "open", "result": None, "stake": 10.0, "profit": None, "expected_profit": None}]
    you = scoreboard._you(swipes, bets, {"evt-1": final(110, 104)})
    assert (you["saves"]["n"], you["saves"]["losses"], you["saves"]["roi"]["mean"]) == (1, 1, -100.0)
    assert you["passes"]["roi"]["mean"] == pytest.approx(80.0) and you["waiting"] == 1
    assert you["mock_roi"]["roi"]["mean"] == pytest.approx(80.0) and you["mock_bets"]["open"] == 1


# --- rebuild from saved files, the collector trigger, the API ------------------------------------------------

def test_rebuild_reads_saved_snapshots_and_load_returns_it():
    snapshots.save("odds_api", "basketball_nba", "odds_pick", NOW, [], pick_pull())
    snapshots.save("odds_api", "basketball_nba", "odds_closing", CLOSE_AT, [], closing_pull())
    snapshots.save("odds_api", "basketball_nba", "scores", START + timedelta(hours=3), [], [final(110, 104)])
    snapshots.save("pipeline", "basketball_nba", "review", NOW, {}, [
        {"outcome": "rejected", "rules_failed": ["min_edge", "enough_books"]}, {"outcome": "rejected", "rules_failed": ["min_edge"]}])
    rep = scoreboard.rebuild(START + timedelta(hours=4))
    assert rep == {"games": 1, "rows": 4, "finals": 1, "pick_pulls": 1}
    doc = scoreboard.load()
    assert doc["activity"]["rejected_by_rule"] == {"min_edge": 2, "enough_books": 1}
    assert doc["activity"]["prices_checked"] == len(pick_pull()) and doc["results"]["evt-1"]["home_score"] == 110


def test_collector_rebuilds_after_new_finals_new_prices_or_a_new_format(monkeypatch):
    calls = []
    monkeypatch.setattr(scoreboard, "rebuild_safely", lambda now: calls.append(now) or {"games": 0})
    state = {}
    assert collector.refresh_baselines(state, {}, NOW) == {"games": 0}                     # first time: build
    assert state["baselines"]["version"] == scoreboard.BENCH_VERSION
    assert collector.refresh_baselines(state, {"basketball_nba": {"final": 0}}, NOW) is None   # nothing new
    collector.refresh_baselines(state, {"basketball_nba": {"final": 2}}, NOW)              # new finals
    assert len(calls) == 2
    assert collector.refresh_baselines(state, {}, NOW, [{"done": False}]) is None           # a skipped pull
    collector.refresh_baselines(state, {}, NOW, [{"done": True, "kind": "pick"}])          # new prices: activity line
    assert len(calls) == 3


def test_api_scoreboard(monkeypatch):
    led, _ = graded_ledger()
    monkeypatch.setattr(app_module.feed, "ledger_entries", led.entries)
    monkeypatch.setattr(app_module.scoreboard, "load", lambda: None)
    d = TestClient(app_module.app).get("/api/scoreboard").json()
    assert d["ledger"]["ok"] and d["by_sport"]["all"]["rows"][0]["n"] == 1
    assert d["baselines"]["built_at"] is None and d["by_sport"]["all"]["calibration"]["brier"] is None
