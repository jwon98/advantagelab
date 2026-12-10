"""Who played each game (Ask's player_games): Kalshi's confirmed DNPs, games with no market, NFL snap counts, and
the "with or without a player" query on top of team_games."""

from datetime import date

from advantagelab import ask, participation, playerlogs, stats
from tests.test_snapshot import kalshi_market

NBA, NFL = "basketball_nba", "americanfootball_nfl"


def game(day, away, home, a, h, sport=NBA, gid=None):
    return {"sport": sport, "season": 2026, "game_date": day, "home_team": home, "away_team": away,
            "home_score": h, "away_score": a, "game_id": gid}


def test_dnp_rows_keep_kalshis_confirmed_dnp_and_only_that():
    d = date(2026, 10, 28)
    sat = [kalshi_market(d, "LAL", "LAC", "LAL", "Luka Doncic", "Confirmed DNP", rung=r, result="scalar") for r in (25, 30)]
    played = [kalshi_market(d, "LAL", "LAC", "LAL", "Austin Reaves", "31", rung=35, result="no")]
    (row,) = playerlogs.dnp_rows(sat + played, NBA)
    assert (row["player"], row["team"], row["opponent"], row["home"], row["date"]) == \
        ("Luka Doncic", "Los Angeles Lakers", "Los Angeles Clippers", False, "2026-10-28")
    # a DNP never becomes a stat line
    assert [r["player"] for r in playerlogs.reduce(sat + played, NBA, "KXNBAPTS")] == ["Austin Reaves"]


def test_snap_rows_from_nflverse():
    games = [{"game_id": "2026_13_CAR_MIN", "game_date": "2026-12-06", "home_team": "Minnesota Vikings",
              "away_team": "Carolina Panthers"}]
    text = ("game_id,season,game_type,week,player,position,team,opponent,offense_snaps,offense_pct,defense_snaps,"
            "defense_pct,st_snaps,st_pct\n"
            "2026_13_CAR_MIN,2026,REG,13,J.J. McCarthy,QB,MIN,CAR,61,1,0,0,0,0\n"
            "2026_99_XXX_YYY,2026,REG,13,Nobody,QB,MIN,CAR,61,1,0,0,0,0\n")
    (row,) = playerlogs.snap_rows(text, games)
    assert (row["player"], row["team"], row["home"], row["offense_snaps"], row["position"]) == \
        ("J.J. McCarthy", "Minnesota Vikings", True, 61, "QB")


def logs_and_status():
    """A Lakers star: played games 1, 2 and 4, Kalshi confirmed he sat game 3, no market at all for game 5."""
    def r(day, team, opp, home, value):
        return {"sport": NBA, "market": "player_points", "player": "Luka Dončić", "team": team, "opponent": opp,
                "home": home, "date": day, "game": day, "value": value}
    logs = {"rows": {NBA: {"player_points": [r("2026-10-21", "Los Angeles Lakers", "Golden State Warriors", True, 28.0),
                                             r("2026-10-23", "Los Angeles Lakers", "Los Angeles Clippers", True, 23.0),
                                             r("2026-10-30", "Los Angeles Lakers", "Golden State Warriors", False, 37.0)]}}}
    status = {"dnp": {"x": {"sport": NBA, "player": "Luka Dončić", "team": "Los Angeles Lakers",
                            "opponent": "Utah Jazz", "home": False, "date": "2026-10-25", "game": "g3"}},
              "snaps": [{"sport": NFL, "player": "Pat Quarterback", "team": "Kansas City Chiefs", "opponent": "Denver Broncos",
                         "home": True, "date": "2026-09-10", "game": "n1", "position": "QB", "offense_snaps": 60,
                         "offense_pct": 1.0, "defense_snaps": 0, "st_snaps": 0}]}
    games = [game("2026-10-21", "Golden State Warriors", "Los Angeles Lakers", 105, 127),
             game("2026-10-23", "Los Angeles Clippers", "Los Angeles Lakers", 117, 125),
             game("2026-10-25", "Los Angeles Lakers", "Utah Jazz", 132, 123),
             game("2026-10-30", "Los Angeles Lakers", "Golden State Warriors", 95, 112),
             game("2026-11-02", "Miami Heat", "Los Angeles Lakers", 117, 138),
             game("2026-10-01", "Miami Heat", "Los Angeles Lakers", 100, 90),       # before his first game: not his
             game("2026-09-10", "Denver Broncos", "Kansas City Chiefs", 10, 20, NFL, "n1"),
             game("2026-09-17", "Kansas City Chiefs", "Buffalo Bills", 17, 24, NFL, "n2")]
    return logs, status, games


def test_rows_mark_played_did_not_play_not_listed_and_no_snaps():
    logs, status, games = logs_and_status()
    rows = participation.rows(logs, status, stats.team_rows(games))
    luka = sorted((r["game_date"], r["status"], r.get("points")) for r in rows if r["player_key"] == "luka doncic")
    assert luka == [("2026-10-21", "played", 28.0), ("2026-10-23", "played", 23.0), ("2026-10-25", "did not play", None),
                    ("2026-10-30", "played", 37.0), ("2026-11-02", "not listed", None)]
    qb = sorted((r["game_date"], r["status"]) for r in rows if r["player"] == "Pat Quarterback")
    assert qb == [("2026-09-10", "played"), ("2026-09-17", "no snaps")]


def test_a_traded_player_stops_counting_for_his_old_team():
    def r(day, team):
        return {"sport": NBA, "market": "player_points", "player": "Moved Guy", "team": team, "opponent": "X",
                "home": True, "date": day, "game": day, "value": 10.0}
    logs = {"rows": {NBA: {"player_points": [r("2026-10-21", "Miami Heat"), r("2026-11-05", "Boston Celtics")]}}}
    games = [game("2026-10-21", "X", "Miami Heat", 1, 2), game("2026-10-28", "X", "Miami Heat", 1, 2),
             game("2026-11-10", "X", "Miami Heat", 1, 2), game("2026-11-05", "X", "Boston Celtics", 1, 2)]
    rows = participation.rows(logs, {}, stats.team_rows(games))
    assert sorted((r["team"], r["game_date"], r["status"]) for r in rows) == [
        ("Boston Celtics", "2026-11-05", "played"), ("Miami Heat", "2026-10-21", "played"),
        ("Miami Heat", "2026-10-28", "not listed")]                # Nov 10 is after the trade: not his game


def test_ask_answers_with_and_without_a_player_in_sql():
    logs, status, games = logs_and_status()
    db = ask.AskDB({"games": games, "players": participation.rows(logs, status, stats.team_rows(games))})
    res = db.query("SELECT p.status = 'played' AS played, COUNT(*) AS games, SUM(t.won) AS wins FROM team_games t "
                   "JOIN player_games p ON p.league = t.league AND p.game_date = t.game_date AND p.team = t.team "
                   "WHERE p.player_key LIKE '%doncic%' GROUP BY 1 ORDER BY 1")
    assert res["rows"] == [[False, 2, 2], [True, 3, 2]]
    assert "player_games" in ask.SCHEMA_DOC and db.counts["player_games"] == 7
    assert "player_games: 7 rows" in ask.notes(db, ask.parse("2026-12-10T15:00:00Z"))
