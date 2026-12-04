"""Results data for trends: nflverse and balldontlie normalizing, team_games, read-only SQL, refreshes."""

from datetime import datetime, timezone

import pytest

from advantagelab import config, stats
from advantagelab.sources import balldontlie, nflverse

NOW = datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)

# Two real rows from nflverse games.csv (Dec 4, 2026 download), trimmed to the columns we read.
NFL_CSV = """game_id,season,game_type,week,gameday,away_team,away_score,home_team,home_score,location,result,total,spread_line,total_line
2026_13_KC_LA,2026,REG,13,2026-12-03,KC,17,LA,10,Home,-7,27,1.5,43.5
2026_12_JAX_LA,2026,REG,12,2026-11-25,JAX,13,LA,26,Home,13,39,2.5,43.5
2026_14_JAX_KC,2026,REG,14,2026-12-06,JAX,,KC,,Home,,,-3,45
2019_01_OAK_KC,2019,REG,1,2019-09-08,OAK,10,KC,40,Home,30,50,7,50
"""


def test_nflverse_normalize_maps_teams_and_lines():
    games = nflverse.normalize(NFL_CSV, since=2020)
    assert len(games) == 3                                                 # 2019 dropped
    g = games[0]
    assert (g["home_team"], g["away_team"], g["home_score"], g["away_score"]) == (
        "Los Angeles Rams", "Kansas City Chiefs", 10, 17)
    assert g["home_line"] == -1.5 and g["total_line"] == 43.5           # nflverse +1.5 home favored → -1.5
    assert games[1]["away_team"] == "Jacksonville Jaguars" and games[2]["home_score"] is None


def test_team_rows_against_the_spread_totals_and_rest():
    rows = stats.team_rows(nflverse.normalize(NFL_CSV, since=2020))
    assert len(rows) == 4                                                  # the unplayed game is skipped
    rams = sorted((r for r in rows if r["team"] == "Los Angeles Rams"), key=lambda r: r["game_date"])
    assert [r["ats"] for r in rams] == ["cover", "miss"]                  # won by 13 as -2.5, lost as -1.5
    assert rams[1]["rest_days"] == 8 and rams[0]["rest_days"] is None and rams[1]["game_no"] == 2
    chiefs = next(r for r in rows if r["team"] == "Kansas City Chiefs")
    assert (chiefs["team_line"], chiefs["ats"], chiefs["won"], chiefs["ou"]) == (1.5, "cover", 1, "under")


def test_balldontlie_normalize_from_the_documented_shape():
    """Hand-written from the docs' sample (no real response yet: the key isn't set up)."""
    games = [
        {"id": 1, "date": "2026-12-03", "season": 2026, "status": "Final", "status_state": "final", "postseason": False,
         "home_team_score": 125, "visitor_team_score": 121,
         "home_team": {"full_name": "Miami Heat"}, "visitor_team": {"full_name": "Washington Wizards"}},
        {"id": 2, "date": "2026-12-05", "season": 2026, "status": "7:30 pm ET", "status_state": "scheduled",
         "postseason": False, "home_team_score": 0, "visitor_team_score": 0,
         "home_team": {"full_name": "LA Clippers"}, "visitor_team": {"full_name": "Utah Jazz"}},
        {"id": 3, "date": "2026-12-05", "season": 2026, "status": "Final", "status_state": "final", "postseason": False,
         "home_team_score": 1, "visitor_team_score": 0,
         "home_team": {"full_name": "Team LeBron"}, "visitor_team": {"full_name": "Utah Jazz"}},
    ]
    out = balldontlie.normalize(games)
    assert len(out) == 2                                                   # an unknown team is skipped
    assert (out[0]["home_score"], out[0]["away_score"], out[0]["game_id"]) == (125, 121, "bdl-1")
    assert out[1]["home_team"] == "Los Angeles Clippers" and out[1]["home_score"] is None


class FakeBDL:
    def __init__(self, pages):
        self.pages, self.requests, self.asked = pages, 0, []

    def games(self, season, start_date=None, end_date=None, max_pages=20):
        self.requests += 1
        self.asked.append((season, start_date, end_date))
        return self.pages.get((season, start_date), [])


def bdl(gid, day, hs, vs, final=True):
    return {"id": gid, "date": day, "season": 2026, "status_state": "final" if final else "scheduled",
            "home_team_score": hs, "visitor_team_score": vs, "postseason": False,
            "home_team": {"full_name": "Miami Heat"}, "visitor_team": {"full_name": "Utah Jazz"}}


def test_refresh_nba_backfills_then_only_asks_for_recent_days(monkeypatch):
    monkeypatch.setattr(config, "NBA_STATS_SEASONS", [2026])
    first = FakeBDL({(2026, None): [bdl(1, "2026-12-01", 100, 90), bdl(2, "2026-12-04", 0, 0, final=False)]})
    assert stats.refresh_nba(NOW, client=first, backfill=True)["finals"] == 1
    later = FakeBDL({(2026, "2026-11-29"): [bdl(2, "2026-12-04", 101, 99), bdl(3, "2026-12-05", 0, 0, final=False)]})
    rep = stats.refresh_nba(NOW, client=later)
    assert later.asked == [(2026, "2026-11-29", "2026-12-06")] and rep == {"games": 3, "finals": 2, "requests": 1}


def test_refresh_safely_once_a_day_and_never_raises(monkeypatch):
    state = {}
    out = stats.refresh_safely(state, NOW)
    assert "error" in out["americanfootball_nfl"]                         # downloads are blocked in tests
    assert out["basketball_nba"] == {"skipped": "BALLDONTLIE_API_KEY is not set"}
    monkeypatch.setattr(nflverse, "fetch_csv", lambda: NFL_CSV)
    out = stats.refresh_safely(state, NOW)
    assert out["americanfootball_nfl"]["finals"] == 2 and state["stats_refreshed"]["americanfootball_nfl"] == "2026-12-05"
    assert "americanfootball_nfl" not in (stats.refresh_safely(state, NOW) or {})     # done for today


@pytest.mark.parametrize("sql", [
    "DROP TABLE team_games", "SELECT 1; SELECT 2", "SELECT * FROM read_parquet('x')", "SET threads = 1",
    "SELECT * FROM team_games -- hi", "ATTACH 'x.db' AS y", "SELECT * FROM 'data.csv'", "PRAGMA version",
    "SELECT getenv('HOME')", "SELECT * FROM duckdb_settings()", "INSTALL httpfs",
])
def test_check_sql_refuses_anything_but_one_select(sql):
    with pytest.raises(stats.SQLRefused):
        stats.check_sql(sql)


def test_engine_blocks_files_even_past_the_keyword_check():
    db = stats.StatsDB([])
    with pytest.raises(Exception, match="(?i)permission|disabled"):
        db.con.execute("SELECT * FROM read_csv_auto('pyproject.toml')").fetchall()
    assert db.query("SELECT COUNT(*) AS n FROM team_games") == {"columns": ["n"], "rows": [[0]], "truncated": False}
