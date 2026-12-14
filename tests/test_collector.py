"""Collector tests: scheduling and budget rules with a fake clock, and a full run against recorded responses.

Kalshi fixtures are real responses recorded Dec 3, 2026. The Odds API fixture is hand-written from the v4
docs' response format, because recording a real one costs credits. It gets replaced with a recorded
response after the first real run.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from advantagelab import collector, config, snapshots
from advantagelab.collector import Budget, plan_run
from advantagelab.sources import kalshi as kalshi_src
from advantagelab.sources import odds_api
from tests.conftest import FIXTURES

ET = ZoneInfo("America/New_York")
NBA, NFL = "basketball_nba", "americanfootball_nfl"


def et(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ET).astimezone(timezone.utc)


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


def priced(sport, *starts):
    """State as a real run leaves it: the games a pull returned wait in to_score."""
    return {"to_score": {sport: {f"g{i}": odds_api.iso(t) for i, t in enumerate(starts)}}}


def budget(**kw):
    base = dict(markets=["h2h", "spreads", "totals"], bookmakers=[f"b{i}" for i in range(10)], reserve=60,
                daily_cap=40, pick_windows=[11, 15, 18], lookahead_hours=30, closing_lead_minutes=10,
                cluster_minutes=15)
    return Budget(**{**base, **kw})


# --- cost ---

def test_odds_cost():
    assert odds_api.odds_cost(["h2h", "spreads", "totals"], ["b"] * 10) == 3
    assert odds_api.odds_cost(["h2h", "spreads", "totals"], ["b"] * 11) == 6
    assert odds_api.odds_cost(["h2h"], ["b"]) == 1


# --- plan_run: pick windows ---

def test_pick_window_due():
    pulls, skipped = plan_run(et(4, 11, 5), {NBA: [et(4, 19)], NFL: []}, {}, budget())
    assert skipped == []
    assert [(p["sport"], p["kind"], p["window"], p["cost"]) for p in pulls] == [(NBA, "pick", 11, 3)]


def test_before_first_window_nothing_due():
    # the game was already priced (yesterday evening's pull), so nothing until the 11 am window
    pulls, _ = plan_run(et(4, 9), {NBA: [et(4, 19)]}, priced(NBA, et(4, 19)), budget())
    assert pulls == []


def test_window_already_done():
    state = {"pick_done": {NBA: {"2026-12-04": [11]}}, **priced(NBA, et(4, 19))}
    pulls, _ = plan_run(et(4, 12), {NBA: [et(4, 19)]}, state, budget())
    assert pulls == []


def test_missed_windows_caught_up_once():
    pulls, _ = plan_run(et(4, 16), {NBA: [et(4, 19)]}, {}, budget())
    assert pulls[0]["window"] == 15 and pulls[0]["windows_covered"] == [11, 15]
    state = priced(NBA, et(4, 19))
    collector.mark_done(state, pulls[0], et(4, 16), 3)
    assert state["pick_done"][NBA]["2026-12-04"] == [11, 15]
    assert state["spent"]["2026-12-04"] == 3
    assert plan_run(et(4, 16, 5), {NBA: [et(4, 19)]}, state, budget())[0] == []


def test_no_games_no_pull():
    # NBA plays tomorrow, so the feed has games: NFL's Sunday game waits, and no credits are spent on it
    pulls, _ = plan_run(et(4, 11, 5), {NFL: [et(6, 13)], NBA: [et(5, 19)]}, {}, budget())
    assert [p["sport"] for p in pulls] == [NBA]


def test_window_is_today_and_tomorrow_or_the_next_game_day():
    now = et(4, 1)                                                   # 1 am: 30 hours would end at 7 am tomorrow
    assert collector.horizon(now, {NBA: [et(5, 19)]}) == et(6, 0)    # ... but tomorrow evening's games are in
    # nothing today or tomorrow in any sport: reach to the end of the next game day, so the feed isn't empty
    assert collector.horizon(now, {NFL: [et(7, 13)], NBA: [et(8, 19)]}) == et(8, 0)
    pulls, _ = plan_run(et(4, 11, 5), {NFL: [et(7, 13)], NBA: [et(8, 19)]}, {}, budget())
    assert [p["sport"] for p in pulls] == [NFL]
    assert collector.horizon(now, {}) == et(6, 0)


def test_fill_pull_at_night_when_no_game_ahead_has_a_price():
    games = {NFL: [et(10, 20, 15)], NBA: []}
    # 12:45 am Wednesday: no pick window, but nothing ahead is priced, so the feed would be empty
    pulls, _ = plan_run(et(9, 0, 45), games, {}, budget())
    assert [(p["sport"], p["kind"], p.get("fill")) for p in pulls] == [(NFL, "pick", True)]
    state = {}
    collector.mark_done(state, pulls[0], et(9, 0, 45), 3)
    assert state["fill_at"][NFL] == odds_api.iso(et(9, 0, 45)) and "pick_done" not in state
    # the books returned nothing: no retry for 3 hours
    assert plan_run(et(9, 1, 30), games, state, budget())[0] == []
    assert len(plan_run(et(9, 3, 50), games, state, budget())[0]) == 1
    # once a game ahead is priced, no more night pulls (the pick windows take over)
    priced = {"to_score": {NFL: {"g1": odds_api.iso(et(10, 20, 15))}}}
    assert plan_run(et(9, 1, 30), games, priced, budget())[0] == []
    assert plan_run(et(9, 11, 5), games, priced, budget())[0][0]["window"] == 11


# --- plan_run: closing pulls ---

def test_closing_pull_not_repeated_when_the_start_time_shifts():
    # The Odds API moved real games' start times a few minutes as kickoff neared (18:00 -> 18:03 -> 18:05).
    # Each new time used to look like a new game and bought another closing pull.
    def events(t):
        return {"events": {NBA: {"games": [{"id": "g1", "commence_time": collector._iso(t)}]}}}
    state = {"pick_done": {NBA: {"2026-12-04": [11, 15, 18]}}, **priced(NBA, et(4, 19)), **events(et(4, 19))}
    pulls, _ = plan_run(et(4, 18, 52), {NBA: [et(4, 19)]}, state, budget())
    assert len(pulls) == 1 and pulls[0]["closing_ids"] == ["g1"]
    collector.mark_done(state, pulls[0], et(4, 18, 52), 3)
    state.update(events(et(4, 19, 3)))
    state["to_score"][NBA]["g1"] = collector._iso(et(4, 19, 3))
    assert plan_run(et(4, 18, 57), {NBA: [et(4, 19, 3)]}, state, budget())[0] == []
    # a different game at the new time still gets its own closing pull
    state["events"][NBA]["games"].append({"id": "g2", "commence_time": collector._iso(et(4, 19, 3))})
    assert len(plan_run(et(4, 18, 57), {NBA: [et(4, 19, 3)]}, state, budget())[0]) == 1
    collector.prune_state(state, et(8, 12))
    assert state["closing_ids"][NBA] == {}


def test_closing_cluster_merges_nearby_starts():
    starts = [et(4, 19), et(4, 19, 10), et(4, 19, 30), et(4, 22)]
    state = {"pick_done": {NBA: {"2026-12-04": [11, 15, 18]}}, **priced(NBA, *starts)}
    pulls, _ = plan_run(et(4, 18, 52), {NBA: starts}, state, budget())
    assert len(pulls) == 1
    p = pulls[0]
    assert p["kind"] == "closing" and p["window"] is None
    assert p["closing_starts"] == [odds_api.iso(et(4, 19)), odds_api.iso(et(4, 19, 10))]

    collector.mark_done(state, p, et(4, 18, 52), 3)
    # 18:57: the 19:00 group is covered, 19:30 is not within 10 minutes yet
    assert plan_run(et(4, 18, 57), {NBA: starts}, state, budget())[0] == []
    # 19:22: the 19:30 game gets its own closing pull (the started games have dropped out)
    later = [t for t in starts if t > et(4, 19, 22)]
    pulls2, _ = plan_run(et(4, 19, 22), {NBA: later}, state, budget())
    assert pulls2[0]["closing_starts"] == [odds_api.iso(et(4, 19, 30))]


def test_closing_and_window_in_one_call():
    pulls, _ = plan_run(et(4, 18, 52), {NBA: [et(4, 19)]}, {}, budget())
    assert len(pulls) == 1
    assert pulls[0]["kind"] == "closing" and pulls[0]["window"] == 18


def test_closing_not_due_too_early():
    state = {"pick_done": {NBA: {"2026-12-04": [11, 15, 18]}}, **priced(NBA, et(4, 19))}
    pulls, _ = plan_run(et(4, 18, 45), {NBA: [et(4, 19)]}, state, budget())
    assert pulls == []


# --- plan_run: budget guard ---

def test_reserve_blocks_pick_pull():
    state = {"credits": {"remaining": 62}}
    pulls, skipped = plan_run(et(4, 11, 5), {NBA: [et(4, 19)]}, state, budget())
    assert pulls == [] and "reserve" in skipped[0]["why"]


def test_daily_cap_blocks_pick_but_not_closing():
    state = {"credits": {"remaining": 300}, "spent": {"2026-12-04": 38}}
    pulls, skipped = plan_run(et(4, 11, 5), {NBA: [et(4, 19)]}, state, budget())
    assert pulls == [] and "daily cap" in skipped[0]["why"]
    pulls, _ = plan_run(et(4, 18, 52), {NBA: [et(4, 19)]}, state, budget())
    assert pulls[0]["kind"] == "closing"


def test_closing_floor():
    assert plan_run(et(4, 18, 52), {NBA: [et(4, 19)]}, {"credits": {"remaining": 13}}, budget())[0]
    pulls, skipped = plan_run(et(4, 18, 52), {NBA: [et(4, 19)]}, {"credits": {"remaining": 12}}, budget())
    assert pulls == [] and skipped[0]["kind"] == "closing"


def test_budget_counts_pulls_planned_in_same_run():
    state = {"credits": {"remaining": 66}}
    pulls, skipped = plan_run(et(6, 11, 5), {NBA: [et(6, 18)], NFL: [et(6, 13)]}, state, budget())
    assert [p["sport"] for p in pulls] == [NBA, NFL]          # 66 → 63 → 60, both at or above the reserve
    state = {"credits": {"remaining": 65}}
    pulls, skipped = plan_run(et(6, 11, 5), {NBA: [et(6, 18)], NFL: [et(6, 13)]}, state, budget())
    assert [p["sport"] for p in pulls] == [NBA] and skipped[0]["sport"] == NFL


# --- normalizers ---

def test_normalize_odds():
    rows = odds_api.normalize_odds(fixture("odds_nba.json"), "2026-12-04T16:05:00Z", "pick")
    assert len(rows) == 10
    heat = [r for r in rows if r["book"] == "pinnacle" and r["market"] == "h2h" and r["side"] == "Miami Heat"][0]
    assert heat["price_decimal"] == 1.5 and heat["price_american"] == -200
    assert heat["commence_time"] == "2026-12-05T00:30:00Z" and heat["pull"] == "pick"
    wiz = [r for r in rows if r["book"] == "fanduel" and r["side"] == "Washington Wizards"][0]
    assert wiz["price_american"] == 200
    spread = [r for r in rows if r["market"] == "spreads" and r["side"] == "Miami Heat"][0]
    assert spread["point"] == -5.5


def test_normalize_kalshi():
    rows = kalshi_src.normalize_events(fixture("kalshi_nba_game_events.json")["events"], "t", NBA, "KXNBAGAME")
    assert len(rows) == 4
    r = rows[0]
    assert r["market_ticker"].startswith("KXNBAGAME-26DEC03") and r["event_title"]
    assert 0 < r["yes_bid"] < 1 and 0 < r["yes_ask"] <= 1 and r["yes_bid"] <= r["yes_ask"]
    spread = kalshi_src.normalize_events(fixture("kalshi_nba_spread_events.json")["events"], "t", NBA, "KXNBASPREAD")
    assert spread[0]["strike_type"] == "greater" and isinstance(spread[0]["floor_strike"], float)
    settled = kalshi_src.normalize_markets(fixture("kalshi_nba_settled_markets.json")["markets"], "t", NBA, "KXNBAGAME")
    assert {r["result"] for r in settled} == {"yes", "no"}


# --- a full run against mocked APIs ---

@pytest.fixture(autouse=True)
def _no_morning_props(monkeypatch):
    """These runs test the game lines. The morning prop pull has its own tests (test_props.py)."""
    monkeypatch.setattr(config, "PROPS_EARLY", "off")


def mock_apis(odds_status=200, events_cost=0):
    calls = []

    def odds_handler(request: httpx.Request):
        calls.append(request)
        headers = {"x-requests-remaining": "497", "x-requests-used": "3", "x-requests-last": "0"}
        if request.url.path.endswith("/events"):
            headers["x-requests-last"] = str(events_cost)
            evs = [{"id": "evt-was-mia", "commence_time": "2026-12-05T00:30:00Z"},
                   {"id": "evt-cle-chi", "commence_time": "2026-12-05T01:00:00Z"}]
            return httpx.Response(200, json=evs if "basketball" in request.url.path else [], headers=headers)
        if odds_status != 200:
            return httpx.Response(odds_status, json={"message": "Invalid API key"}, headers=headers)
        headers["x-requests-last"] = "3"
        headers["x-requests-remaining"] = "494"
        return httpx.Response(200, json=fixture("odds_nba.json"), headers=headers)

    def kalshi_handler(request: httpx.Request):
        p = request.url.params
        if request.url.path.endswith("/events") and p.get("series_ticker") == "KXNBAGAME":
            return httpx.Response(200, json=fixture("kalshi_nba_game_events.json"))
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json={"events": [], "cursor": ""})
        if request.url.path.endswith("/markets") and p.get("series_ticker") == "KXNBAGAME":
            return httpx.Response(200, json=fixture("kalshi_nba_settled_markets.json"))
        return httpx.Response(200, json={"markets": [], "cursor": ""})

    api = odds_api.OddsAPI(api_key="test-key", base="https://odds.test/v4", transport=httpx.MockTransport(odds_handler))
    kal = kalshi_src.Kalshi(base="https://kalshi.test/v2", transport=httpx.MockTransport(kalshi_handler), pause=0)
    return api, kal, calls


def test_full_run_writes_snapshots_and_state(caplog):
    caplog.set_level(logging.DEBUG)
    api, kal, calls = mock_apis()
    now = et(4, 11, 5)
    rep = collector.run(now=now, api=api, kalshi=kal, budget=budget(bookmakers=["pinnacle", "fanduel", "draftkings"]))

    assert rep["upcoming_games"] == {NBA: 2, NFL: 0}
    assert [(p["sport"], p["done"], p["credits_spent"], p["games"], p["rows"]) for p in rep["pulls"]] == [(NBA, True, 3, 2, 10)]
    assert rep["credits"]["remaining"] == 494 and rep["spent_today"] == 3
    assert rep["kalshi"]["KXNBAGAME"] == "2 events, 4 markets"

    root = snapshots.local_root()
    odds_rows = list(root.glob("rows/odds_api/date=2026-12-04/basketball_nba_*_odds_pick.jsonl.gz"))
    assert len(odds_rows) == 1
    lines = gzip.decompress(odds_rows[0].read_bytes()).decode().splitlines()
    assert len(lines) == 10 and json.loads(lines[0])["ts"] == "2026-12-04T16:05:00Z"
    assert list(root.glob("raw/odds_api/2026-12-04/basketball_nba/*_odds_pick.json.gz"))
    assert list(root.glob("rows/kalshi/date=2026-12-04/basketball_nba_*_KXNBAGAME_open.jsonl.gz"))
    assert list(root.glob("rows/kalshi/date=2026-12-04/basketball_nba_*_KXNBAGAME_settled.jsonl.gz"))

    state = snapshots.load_state()
    assert state["pick_done"][NBA]["2026-12-04"] == [11]
    assert state["spent"]["2026-12-04"] == 3 and state["last_run"] == "2026-12-04T16:05:00Z"
    # every priced game is queued for a score check after it ends
    assert state["to_score"][NBA] == {"evt-was-mia": "2026-12-05T00:30:00Z", "evt-cle-chi": "2026-12-05T01:00:00Z"}
    assert rep["pulls"][0]["picks"]["summary"].endswith("new picks logged")

    # the key never reaches the logs
    assert "test-key" not in caplog.text

    # the next run 5 minutes later pays for nothing and doesn't re-fetch the schedule
    paid_before = sum(1 for c in calls if c.url.path.endswith("/odds"))
    events_before = sum(1 for c in calls if c.url.path.endswith("/events"))
    rep2 = collector.run(now=now + timedelta(minutes=5), api=api, kalshi=kal, budget=budget())
    assert rep2["pulls"] == []
    assert sum(1 for c in calls if c.url.path.endswith("/odds")) == paid_before
    assert sum(1 for c in calls if c.url.path.endswith("/events")) == events_before


def test_a_pull_is_saved_as_done_before_the_slow_steps_start(monkeypatch):
    """A run still busy with scouts, forecasts or cards when the next run starts must not cause a second pull."""
    api, kal, _calls = mock_apis()
    seen = {}

    def slow_picks(rows, now, sport, kalshi_rows=None):
        seen["done"] = snapshots.load_state().get("pick_done", {}).get(sport)
        return {"summary": "skipped", "logged": []}

    monkeypatch.setattr(collector, "make_picks_safely", slow_picks)
    collector.run(now=et(4, 11, 5), api=api, kalshi=kal, budget=budget(bookmakers=["pinnacle", "fanduel", "draftkings"]))
    assert seen["done"] == {"2026-12-04": [11]}


def test_dry_run_pays_for_nothing():
    api, kal, calls = mock_apis()
    rep = collector.run(dry_run=True, now=et(4, 11, 5), api=api, kalshi=kal, budget=budget())
    assert rep["pulls"][0]["done"] is False
    assert not any(c.url.path.endswith("/odds") for c in calls)
    assert snapshots.load_state() == {}


def test_odds_error_hides_key():
    api, kal, _ = mock_apis(odds_status=401)
    rep = collector.run(now=et(4, 11, 5), api=api, kalshi=kal, budget=budget())
    err = rep["pulls"][0]["error"]
    assert "401" in err and "test-key" not in err
    assert snapshots.load_state().get("pick_done") is None   # a failed pull isn't marked done


def test_paid_events_endpoint_slows_refresh():
    api, kal, _ = mock_apis(events_cost=1)
    collector.run(now=et(4, 11, 5), api=api, kalshi=kal, budget=budget())
    assert snapshots.load_state()["events_cost"] == 1


def test_missing_key_is_a_clear_error():
    with pytest.raises(odds_api.OddsAPIError, match="ODDS_API_KEY"):
        odds_api.OddsAPI(api_key="")


def test_cli_dry_run_writes_log(monkeypatch, tmp_path, capsys):
    import sys

    fake = {"at": "2026-12-04T16:05:00Z", "dry_run": True, "kalshi": {"KXNBAGAME": "2 events, 4 markets"},
            "upcoming_games": {NBA: 2}, "pulls": [], "skipped": [], "credits": {"remaining": 500, "used": 0},
            "spent_today": 0}
    monkeypatch.setattr(collector, "run", lambda dry_run=False: fake)
    log = tmp_path / "logs" / "collector.log"
    before = sys.stdout
    assert collector.main(["--dry-run", "--log", str(log)]) == 0
    assert sys.stdout is before
    text = log.read_text(encoding="utf-8")
    assert "Kalshi KXNBAGAME: 2 events, 4 markets" in text and "500 left" in text
    assert "500 left" in capsys.readouterr().out
