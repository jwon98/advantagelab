"""Player game logs (Kalshi settled markets for NBA, nflverse for NFL) and the stats snapshot on the front of a card:
every number measured against the card's own line, from data we hold, nothing invented."""

from datetime import date, datetime, timedelta, timezone

import pytest

from advantagelab import config, playerlogs, snapshot, stats

NBA, NFL = "basketball_nba", "americanfootball_nfl"
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
START = "2026-12-10T00:30:00Z"           # 7:30 pm ET Dec 9


def kalshi_market(day: date, away: str, home: str, team: str, player: str, value, rung=10, series="KXNBAPTS",
                  result=None):
    code = f"{day:%y}{day:%b}{day:%d}".upper() + away + home
    if result is None:
        try:
            result = "yes" if float(value) > rung - 0.5 else "no"
        except ValueError:
            result = "no"
    return {"ticker": f"{series}-{code}-{team}{player.split()[-1].upper()}1-{rung}", "event_ticker": f"{series}-{code}",
            "title": f"{player}: {rung}+ points", "expiration_value": value, "result": result,
            "floor_strike": rung - 0.5, "status": "finalized"}


def tatum_markets(values, start=date(2026, 11, 20)):
    """Tatum's points, one game every other day, alternating home (BOS) and away, newest last."""
    out = []
    for i, v in enumerate(values):
        d = start + timedelta(days=2 * i)
        away, home = ("NYK", "BOS") if i % 2 == 0 else ("BOS", "MIA")
        # the low rung settles "yes" mid-game with a lower value, the high rung "no" after the game with the final
        out.append(kalshi_market(d, away, home, "BOS", "Jayson Tatum", str(min(float(v), 12)), result="yes")
                   if float(v) >= 10 else kalshi_market(d, away, home, "BOS", "Jayson Tatum", v))
        out.append(kalshi_market(d, away, home, "BOS", "Jayson Tatum", v, rung=45))
    return out


def test_reduce_keeps_one_row_per_player_and_game_and_reads_both_formats():
    ms = tatum_markets(["31", "18"])
    ms.append(kalshi_market(date(2026, 11, 24), "BOS", "MIA", "BOS", "Jaylen Brown", "Cancelled"))
    rows = playerlogs.reduce(ms, NBA, "KXNBAPTS")
    assert [(r["value"], r["home"], r["opponent"]) for r in sorted(rows, key=lambda r: r["date"])] == \
        [(31.0, True, "New York Knicks"), (18.0, False, "Miami Heat")]
    assert rows[0]["team"] == "Boston Celtics" and rows[0]["market"] == "player_points"
    nfl = [{"ticker": "KXNFLRSHYDS-26DEC06CARMIN-MINJMASON27-120", "event_ticker": "KXNFLRSHYDS-26DEC06CARMIN",
            "title": "Jordan Mason: 120+ rushing yards", "expiration_value": "55 rushing yards", "result": "no",
            "floor_strike": 119.5, "status": "finalized"},
           {"ticker": "KXNFLRSHYDS-26NOV30CARTB-CARTETIENNE23-30", "event_ticker": "KXNFLRSHYDS-26NOV30CARTB",
            "title": "Trevor Etienne: 30+ rushing yards", "expiration_value": "rushing_yards"}]      # no number: skipped
    (row,) = playerlogs.reduce(nfl, NFL, "KXNFLRSHYDS")
    assert (row["value"], row["team"], row["home"]) == (55.0, "Minnesota Vikings", True)


def test_reduce_takes_the_final_from_the_no_rungs_not_a_mid_game_yes():
    # Dec 4, 2026 as Kalshi reported it: the "yes" rungs carry the points when they settled, the "no" rungs the final
    d = date(2026, 12, 4)
    ms = [kalshi_market(d, "SAS", "DAL", "SAS", "Victor Wembanyama", v, rung=r, result=res)
          for r, v, res in ((20, "24", "yes"), (25, "29", "yes"), (30, "34", "yes"), (35, "39", "yes"),
                            (40, "40", "yes"), (45, "40", "no"), (50, "40", "no"))]
    (row,) = playerlogs.reduce(ms, NBA, "KXNBAPTS")
    assert row["value"] == 40.0
    # every rung "yes": only a floor (a big night), kept and marked, since leaving it out would pull averages down
    (row,) = playerlogs.reduce(ms[:5], NBA, "KXNBAPTS")
    assert row["value"] == 40.0 and row["floor"] is True


def test_nfl_rows_from_nflverse_count_only_games_with_a_carry_or_target():
    games = [{"game_id": "2026_13_CAR_MIN", "game_date": "2026-12-06", "home_team": "Minnesota Vikings",
              "away_team": "Carolina Panthers"}]
    text = ("player_display_name,team,game_id,season_type,rushing_yards,carries,receiving_yards,targets\n"
            "Jordan Mason,MIN,2026_13_CAR_MIN,REG,55,14,4,1\n"
            "Justin Jefferson,MIN,2026_13_CAR_MIN,REG,0,0,98,9\n"
            "Someone Else,MIN,2026_99_XXX_YYY,REG,10,2,0,0\n")
    rows = playerlogs.nfl_rows(text, games)
    assert sorted((r["player"], r["market"], r["value"]) for r in rows) == [
        ("Jordan Mason", "player_reception_yds", 4.0), ("Jordan Mason", "player_rush_yds", 55.0),
        ("Justin Jefferson", "player_reception_yds", 98.0)]
    assert all(r["opponent"] == "Carolina Panthers" and r["home"] for r in rows)


class FakeKalshi:
    def __init__(self, markets):
        self.markets, self.calls = markets, []

    def _paged(self, path, params, key, max_pages=20):
        self.calls.append(params)
        return self.markets if params["series_ticker"] == "KXNBAPTS" else []


def test_refresh_builds_tops_up_and_matches_names(monkeypatch):
    client = FakeKalshi(tatum_markets(["31", "18"]))
    out = playerlogs.refresh(NOW, client=client, backfill=True)
    assert out["counts"][NBA]["player_points"] == 2 and out["errors"] == {"nflverse": "RuntimeError", "snaps": "RuntimeError"}   # offline
    assert client.calls[0]["min_settled_ts"] == int(playerlogs.BACKFILL_FROM[NBA].timestamp())
    client.markets = tatum_markets(["31", "18", "40"])
    out = playerlogs.refresh(NOW + timedelta(hours=1), client=client)
    assert out["added"] == 1 and client.calls[-3]["min_settled_ts"] == int(NOW.timestamp()) - playerlogs.OVERLAP_SECONDS
    doc = playerlogs.load(0)
    games = playerlogs.games_for(doc, NBA, "player_points", "Jayson Tatum")
    assert [g["value"] for g in games] == [40.0, 18.0, 31.0]                       # newest first
    assert playerlogs.games_for(doc, NBA, "player_points", "Jayson Tatum Jr.") == games
    assert playerlogs.games_for(doc, NBA, "player_points", "Jayson Tatum", before="2026-11-22") == games[-1:]


def test_refresh_safely_is_off_in_tests_and_hourly_when_on(monkeypatch):
    assert playerlogs.refresh_safely({}, NOW) is None                              # PLAYER_LOGS off (conftest)
    monkeypatch.setattr(config, "PLAYER_LOGS", "on")
    calls = []
    monkeypatch.setattr(playerlogs, "refresh", lambda now: calls.append(now) or {"added": 0, "counts": {}})
    state = {}
    playerlogs.refresh_safely(state, NOW)
    assert playerlogs.refresh_safely(state, NOW + timedelta(minutes=30)) is None
    playerlogs.refresh_safely(state, NOW + timedelta(minutes=61))
    assert len(calls) == 2


# --- the snapshot --------------------------------------------------------------------------------------------------

def prop_card(point=24.5, side="Over", venue="draftkings", player="Jayson Tatum"):
    return {"sport": NBA, "market": "player_points", "player": player, "point": point, "side": side, "venue": venue,
            "home_team": "Detroit Pistons", "away_team": "Boston Celtics", "commence_time": START}


def logs_with(values):
    playerlogs.refresh(NOW, client=FakeKalshi(tatum_markets(values)), backfill=True)
    return playerlogs.load(0)


def test_player_snapshot_counts_against_the_cards_line():
    doc = logs_with(["20", "30", "22", "26", "27", "28", "29"])      # newest last: 4 straight over 24.5
    s = snapshot.player_snapshot(prop_card(), doc, "2026-12-09")
    assert (s["hits"], s["n_last"], s["streak"], s["season_hits"]) == (5, 7, 4, 5)
    assert s["headline"] == "Tatum has had over 24.5 points in 4 straight games"
    assert [b["value"] for b in s["bars"]] == [20, 30, 22, 26, 27, 28, 29]        # oldest to newest
    assert s["season_avg"] == pytest.approx(26.0) and s["last5_avg"] == pytest.approx(26.4)
    assert s["games"][0]["hit"] is True and s["bars"][0]["code"] in ("NYK", "MIA")
    under = snapshot.player_snapshot(prop_card(side="Under"), doc, "2026-12-09")
    assert under["headline"] == "Tatum has had under 24.5 points in 2 of the last 7 games"
    # Kalshi's wording on a Kalshi card; a game on the line is a push, not a win
    k = snapshot.player_snapshot(prop_card(point=27.5, venue="kalshi"), doc, "2026-12-09")
    assert k["headline"].startswith("Tatum has had 28+ points in ")
    assert snapshot.surname("Jaren Jackson Jr.") == "Jackson" and snapshot.surname(None) == ""
    whole = snapshot.player_snapshot(prop_card(point=28), doc, "2026-12-09")
    assert whole["bars"][-2]["hit"] is None
    # too few games: no snapshot (the card says so instead of guessing)
    assert snapshot.player_snapshot(prop_card(), logs_with(["20", "30"]), "2026-12-09") is None


def test_sentence_accounts_for_every_bar_on_a_whole_number_line():
    # Ingram, Dec 10: "under 4 assists in 0 of the last 5 games" next to bars of 4, 4, 4, 9, 4. The count was right
    # (a 4 is a push on a line of 4) but the sentence hid four of the five bars.
    doc = logs_with(["4", "4", "4", "9", "4"])
    s = snapshot.player_snapshot(prop_card(point=4, side="Under"), doc, "2026-12-09")
    assert [b["value"] for b in s["bars"]] == [4, 4, 4, 9, 4]
    assert [b["hit"] for b in s["bars"]] == [None, None, None, False, None]
    assert s["headline"] == "Tatum has had under 4 points in 0 of the last 5 games (exactly 4 in 4 of them)"
    # a half-point line has no pushes, so no note
    assert "(" not in snapshot.player_snapshot(prop_card(point=4.5, side="Under"), doc, "2026-12-09")["headline"]


def test_a_floor_decides_only_when_it_is_past_the_line():
    # 35+ (he cleared every Kalshi line): over 30.5 won, under 30.5 lost, over 40.5 can't be told
    assert snapshot._outcome(35, 30.5, "Over", floor=True) is True
    assert snapshot._outcome(35, 30.5, "Under", floor=True) is False
    assert snapshot._outcome(35, 40.5, "Over", floor=True) is None
    games = [{"hit": None, "floor": True}, {"hit": True}, {"hit": None}]
    assert snapshot.player_note(games, 40) == " (exactly 40 in 1 of them, 1 game not known)"


def team_games():
    """Celtics: 8 games, won by 10, lost by 3, alternating. Pistons: 6 games, totals 220 or 232."""
    gs = []
    for i in range(8):
        d = (date(2026, 11, 10) + timedelta(days=2 * i)).isoformat()
        won = i % 2 == 0
        gs.append({"sport": NBA, "game_id": f"b{i}", "season": 2026, "game_date": d, "home_team": "Boston Celtics",
                   "away_team": "Miami Heat", "home_score": 110 if won else 100, "away_score": 100 if won else 103,
                   "playoff": False, "neutral": False})
    for i in range(6):
        d = (date(2026, 11, 11) + timedelta(days=2 * i)).isoformat()
        gs.append({"sport": NBA, "game_id": f"d{i}", "season": 2026, "game_date": d, "home_team": "Orlando Magic",
                   "away_team": "Detroit Pistons", "home_score": 110, "away_score": 110 + (12 if i % 3 == 0 else 0),
                   "playoff": False, "neutral": False})
    return gs


@pytest.fixture
def season(monkeypatch):
    monkeypatch.setattr(stats, "load_doc", lambda sport, max_age=600: {"games": team_games()} if sport == NBA else None)


def team_card(market, side, point=None):
    return {"sport": NBA, "market": market, "side": side, "point": point, "home_team": "Detroit Pistons",
            "away_team": "Boston Celtics", "commence_time": START}


def test_moneyline_and_spread_snapshots(season):
    ml = snapshot.for_card(team_card("h2h", "Boston Celtics"))
    assert ml["headline"] == "Celtics have won 4 of their last 8" and ml["line"] == 0 and ml["focus"] == 0
    assert [b["value"] for b in ml["bars"]][:2] == [10, -3]
    fav = snapshot.for_card(team_card("spreads", "Boston Celtics", -4.5))
    assert fav["hits"] == 4 and fav["line"] == 4.5 and "covered -4.5 in 4 of their last 8" in fav["headline"]
    dog = snapshot.for_card(team_card("spreads", "Boston Celtics", 3.5))
    assert dog["hits"] == 8 and dog["headline"] == "Celtics have covered +3.5 in 8 straight"
    assert snapshot.for_card(team_card("spreads", "Detroit Pistons", 4.5))["teams"][1]["venue"] == "at home"
    # +3 on a team that lost by exactly 3 four times: four pushes, and the sentence says so
    push = snapshot.for_card(team_card("spreads", "Boston Celtics", 3))
    assert push["headline"] == "Celtics have covered +3 in 4 of their last 8 (lost by exactly 3 in 4)"
    assert sum(1 for b in push["bars"] if b["hit"] is None) == 4


def test_totals_snapshot_uses_each_teams_combined_scores(season):
    s = snapshot.for_card(team_card("totals", "Over", 225.5))
    celtics, pistons = s["totals"]
    assert (celtics["hits"], pistons["hits"], pistons["n"]) == (0, 2, 6)          # 210 or 203 vs 232 or 220
    assert s["headline"] == "Over 225.5 has hit in 0 of the Celtics' last 8 and 2 of the Pistons' last 6"
    assert snapshot.possessive("Heat") == "Heat's"
    # a whole-number total the Celtics hit exactly in their 4 wins (110-100)
    exact = snapshot.for_card(team_card("totals", "Over", 210))
    assert exact["headline"] == "Over 210 has hit in 0 of the Celtics' last 8 (exactly 210 in 4) and 6 of the Pistons' last 6"
    assert exact["totals"][0]["pushes"] == 4


def test_attach_never_breaks_a_card(season, monkeypatch):
    cards = [team_card("h2h", "Boston Celtics"), prop_card(), {"market": "h2h", "commence_time": START}]
    snapshot.attach(cards)
    assert cards[0]["snapshot"] and cards[1]["snapshot"] is None and cards[2]["snapshot"] is None
