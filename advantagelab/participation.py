"""Who played each game: Ask's player_games table ("How have the Lakers done without Luka this season?").

One row per player per team game, from three free sources (no Odds API credits, no model call):

  NBA  played          Kalshi settled the player's points/rebounds/assists markets with his stat line
       did not play    Kalshi settled them "Confirmed DNP" (he was listed, then sat)
       not listed      a game of his team, after his first game for them, with no Kalshi market for him at all.
                       Kalshi stops listing a player who is out for a while, so for regular starters this almost
                       always means he was out. Not confirmed: Kalshi doesn't list every player every night.
  NFL  played          nflverse snap counts: on the field for at least one snap (offense, defense or special teams)
       no snaps        a game of his team, after his first game for them, where he had no snap

Coverage: NBA players with Kalshi prop markets this season (the starters and main scorers, since late October
2026). NFL: every player with a snap in 2026. A traded player's rows stop at his last game for the old team.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from advantagelab.props import norm_name

LEAGUE = {"basketball_nba": "NBA", "americanfootball_nfl": "NFL"}
STAT = {"player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
        "player_rush_yds": "rush_yds", "player_reception_yds": "rec_yds"}

COLUMNS = [("league", "VARCHAR"), ("season", "INTEGER"), ("game_date", "DATE"), ("team", "VARCHAR"),
           ("opponent", "VARCHAR"), ("is_home", "BOOLEAN"), ("player", "VARCHAR"), ("player_key", "VARCHAR"),
           ("position", "VARCHAR"), ("status", "VARCHAR"), ("points", "DOUBLE"), ("rebounds", "DOUBLE"),
           ("assists", "DOUBLE"), ("stat_floor", "BOOLEAN"), ("rush_yds", "DOUBLE"), ("rec_yds", "DOUBLE"),
           ("offense_snaps", "INTEGER"), ("offense_pct", "DOUBLE"), ("defense_snaps", "INTEGER"),
           ("st_snaps", "INTEGER")]

SCHEMA_DOC = """Table player_games: who played each game, one row per player per game of his team this season.
  league, season, game_date, team, opponent, is_home   (same meanings as team_games; join on
                 league, game_date and team to get the team's result that day)
  player         full name as listed, e.g. 'Luka Dončić', 'Patrick Mahomes'
  player_key     the name in lower case without accents or punctuation, e.g. 'luka doncic'. Match players with
                 player_key LIKE '%doncic%' (last name, lower case, no accents), never with player =.
  position       NFL only (e.g. 'QB', 'WR'), NULL for NBA
  status         'played'; NBA 'did not play' (Kalshi confirmed he sat) or 'not listed' (no Kalshi market for him
                 that game: usually out, not confirmed); NFL 'no snaps' (on the team, not on the field)
  points, rebounds, assists   NBA stat line when he played (NULL otherwise); stat_floor TRUE when a number is
                 only a lower bound (a big night: the highest market settled yes)
  rush_yds, rec_yds           NFL yards when he had a carry or a target (NULL otherwise)
  offense_snaps, offense_pct (0-1), defense_snaps, st_snaps   NFL only
"Without X" means the team's games where X's status is not 'played'. Coverage: NBA players Kalshi lists props
for (starters and main scorers) since Oct 2026, every NFL player with a snap in 2026."""


def _season(sport: str, day: str) -> int:
    d = date.fromisoformat(day)
    if sport == "basketball_nba":
        return d.year if d.month >= 8 else d.year - 1
    return d.year if d.month >= 3 else d.year - 1


def rows(logs: dict | None, status: dict | None, team_games: list[dict]) -> list[dict]:
    """player_games rows. `logs`: playerlogs doc (stat lines), `status`: player_status doc (DNPs, snaps),
    `team_games`: stats.team_rows (finished games, one row per team)."""
    played: dict[tuple, dict] = {}      # (sport, date, team, player) → row
    for sport, markets in ((logs or {}).get("rows") or {}).items():
        if sport == "americanfootball_nfl":
            continue                    # NFL rows come from the snap counts, stats merged in below
        for market, lst in markets.items():
            col = STAT.get(market)
            for r in lst:
                row = played.setdefault((sport, r["date"], r["team"], r["player"]), _base(r, "played"))
                if col:
                    row[col] = r["value"]
                    row["stat_floor"] = bool(row.get("stat_floor") or r.get("floor"))
    for r in ((status or {}).get("dnp") or {}).values():
        k = (r["sport"], r["date"], r["team"], r["player"])
        if k not in played:             # a stat line beats a DNP (a rung re-settled after a late scratch is rare)
            played[k] = _base(r, "did not play")
    nfl_stats = defaultdict(dict)
    for market, lst in (((logs or {}).get("rows") or {}).get("americanfootball_nfl") or {}).items():
        col = STAT.get(market)
        for r in lst:
            if col:
                nfl_stats[(r["date"], r["team"], norm_name(r["player"]))][col] = r["value"]
    for r in (status or {}).get("snaps") or []:
        on_field = (r.get("offense_snaps") or 0) + (r.get("defense_snaps") or 0) + (r.get("st_snaps") or 0) > 0
        row = {**_base(r, "played" if on_field else "no snaps"), "position": r.get("position"),
               "offense_snaps": r.get("offense_snaps"), "offense_pct": r.get("offense_pct"),
               "defense_snaps": r.get("defense_snaps"), "st_snaps": r.get("st_snaps"),
               **nfl_stats.get((r["date"], r["team"], norm_name(r["player"])), {})}
        played[(r["sport"], r["date"], r["team"], r["player"])] = row
    return list(played.values()) + _missing(played, team_games)


def _base(r: dict, status: str) -> dict:
    return {"league": LEAGUE.get(r["sport"], r["sport"]), "sport": r["sport"], "season": _season(r["sport"], r["date"]),
            "game_date": r["date"], "team": r["team"], "opponent": r.get("opponent"), "is_home": r.get("home"),
            "player": r["player"], "player_key": norm_name(r["player"]), "status": status}


def _missing(seen: dict[tuple, dict], team_games: list[dict]) -> list[dict]:
    """The team's games a player has no row for, from his first game with the team to the last one before he
    shows up for another team (a trade). 'not listed' (NBA) or 'no snaps' (NFL)."""
    games = defaultdict(list)           # (sport, team) → [(date, opponent, is_home)]
    for g in team_games:
        games[(g["sport"], g["team"])].append((g["game_date"], g["opponent"], g["is_home"]))
    by_player = defaultdict(list)       # (sport, player) → [(date, team)]
    for (sport, day, team, player) in seen:
        by_player[(sport, player)].append((day, team))
    out = []
    for (sport, player), dated in by_player.items():
        dated.sort()
        stints = []                     # (team, first date, date he first appears for the next team or None)
        for day, team in dated:
            if stints and stints[-1][0] == team:
                continue
            if stints:
                stints[-1][2] = day
            stints.append([team, day, None])
        season = _season(sport, dated[0][0])
        for team, start, end in stints:
            for day, opponent, is_home in games.get((sport, team), []):
                if day < start or (end is not None and day >= end) or _season(sport, day) != season:
                    continue
                if (sport, day, team, player) in seen:
                    continue
                out.append({**_base({"sport": sport, "date": day, "team": team, "player": player,
                                     "opponent": opponent, "home": is_home},
                                    "not listed" if sport == "basketball_nba" else "no snaps")})
    return out
