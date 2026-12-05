"""Game results for stat trends, and the read-only SQL the Trend agent runs on them.

Sources: nflverse (NFL, with closing spread and total lines) and balldontlie (NBA, scores only). Both are
normalized to one games format and saved as derived/stats/<sport>.json in the bucket. The collector job
refreshes them once a day. The first NBA download (two seasons, ~17 pages at 5 requests a minute) is a
one-time backfill from a laptop: uv run python -m advantagelab.stats --backfill

The Trend agent queries one table, team_games (one row per team per finished game), in an in-memory
DuckDB database with external access turned off, so a query can't read files or the network. On top of
that, check_sql allows a single SELECT and refuses anything that writes, attaches, sets or loads.
"""

from __future__ import annotations

import argparse
import logging
import re
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta

import duckdb

from advantagelab import config, snapshots
from advantagelab.timeutil import iso

log = logging.getLogger("advantagelab.stats")
STATS_REL = "derived/stats/{sport}.json"
QUERY_TIMEOUT_SECONDS = 5
MAX_ROWS = 20

COLUMNS = [
    ("sport", "VARCHAR"), ("season", "INTEGER"), ("game_date", "DATE"), ("week", "INTEGER"),
    ("playoff", "BOOLEAN"), ("team", "VARCHAR"), ("opponent", "VARCHAR"), ("is_home", "BOOLEAN"),
    ("neutral", "BOOLEAN"), ("points_for", "INTEGER"), ("points_against", "INTEGER"), ("margin", "INTEGER"),
    ("won", "INTEGER"), ("total_points", "INTEGER"), ("team_line", "DOUBLE"), ("ats", "VARCHAR"),
    ("total_line", "DOUBLE"), ("ou", "VARCHAR"), ("rest_days", "INTEGER"), ("game_no", "INTEGER"),
]

SCHEMA_DOC = """Table team_games: one row per team per finished game (each game appears twice, once per team).
  sport          'americanfootball_nfl' or 'basketball_nba'
  season         start year of the season (NBA 2026 = the 2026-27 season, NFL 2026 = the 2026 season)
  game_date      DATE (local game day)
  week           NFL week number (NULL for NBA)
  playoff        TRUE for playoff games
  team           full team name, e.g. 'Kansas City Chiefs', 'Miami Heat'
  opponent       full name of the other team
  is_home        TRUE if team was the home team
  neutral        TRUE for neutral-site games
  points_for     team's points; points_against: opponent's points
  margin         points_for - points_against
  won            1 win, 0 loss, NULL tie
  total_points   points_for + points_against
  team_line      closing spread for this team, sportsbook style (-3.5 = favored by 3.5). NFL only, NULL for NBA
  ats            against the spread: 'cover', 'miss' or 'push' (NULL when no line)
  total_line     closing total (NFL only, NULL for NBA)
  ou             'over', 'under' or 'push' against total_line (NULL when no line)
  rest_days      days since this team's previous game in the same season (NULL for its first game)
  game_no        this team's nth game of the season (1 = first)"""

FORBIDDEN = re.compile(
    r"\b(attach|detach|copy|export|import|install|load|pragma|create|insert|update|delete|drop|alter|call|set|"
    r"reset|checkpoint|vacuum|begin|commit|rollback|grant|truncate|merge|describe|summarize|information_schema)\b"
    r"|\bread_\w+|\bglob\s*\(|\bduckdb_\w+|\bsqlite_\w+|\bpg_\w+|https?:|getenv|\bfrom\s+'", re.I)


# --- the team_games rows -----------------------------------------------------------------------------------

def team_rows(games: list[dict]) -> list[dict]:
    """One row per team per finished game, with rest days and game numbers within the season."""
    rows = []
    for g in games:
        if g.get("home_score") is None or g.get("away_score") is None:
            continue
        for side in ("home", "away"):
            other = "away" if side == "home" else "home"
            pf, pa = g[f"{side}_score"], g[f"{other}_score"]
            line = g.get("home_line")
            team_line = None if line is None else (line if side == "home" else -line)
            total, tl = pf + pa, g.get("total_line")
            ats = None if team_line is None else ("cover" if pf - pa + team_line > 0
                                                  else "miss" if pf - pa + team_line < 0 else "push")
            rows.append({
                "sport": g["sport"], "season": g["season"], "game_date": g["game_date"], "week": g.get("week"),
                "playoff": bool(g.get("playoff")), "team": g[f"{side}_team"], "opponent": g[f"{other}_team"],
                "is_home": side == "home", "neutral": bool(g.get("neutral")), "points_for": pf,
                "points_against": pa, "margin": pf - pa, "won": None if pf == pa else int(pf > pa),
                "total_points": total, "team_line": team_line, "ats": ats, "total_line": tl,
                "ou": None if tl is None else ("over" if total > tl else "under" if total < tl else "push"),
            })
    by_team = defaultdict(list)
    for r in rows:
        by_team[(r["sport"], r["season"], r["team"])].append(r)
    for team_games in by_team.values():
        team_games.sort(key=lambda r: r["game_date"])
        prev = None
        for i, r in enumerate(team_games, 1):
            r["game_no"] = i
            d = date.fromisoformat(r["game_date"])
            r["rest_days"] = None if prev is None else (d - prev).days
            prev = d
    return rows


# --- storage and refresh -------------------------------------------------------------------------------------

def current_season(sport: str, today: date) -> int:
    """Start year of the season in progress (NBA starts in October, NFL in September)."""
    if sport == "basketball_nba":
        return today.year if today.month >= 10 else today.year - 1
    return today.year if today.month >= 8 else today.year - 1


def save(sport: str, games: list[dict], now: datetime, source: str) -> dict:
    doc = {"sport": sport, "source": source, "refreshed_at": iso(now), "games": games,
           "finals": sum(1 for g in games if g.get("home_score") is not None)}
    snapshots.save_json(STATS_REL.format(sport=sport), doc)
    _cache.pop(sport, None)
    return {"games": len(games), "finals": doc["finals"]}


def refresh_nfl(now: datetime, text: str | None = None) -> dict:
    from advantagelab.sources import nflverse

    games = nflverse.normalize(text if text is not None else nflverse.fetch_csv())
    return save("americanfootball_nfl", games, now, "nflverse games.csv")


def refresh_nba(now: datetime, client=None, backfill: bool = False) -> dict:
    """Backfill: every season in NBA_STATS_SEASONS. Otherwise only the last few days of this season."""
    from advantagelab.sources import balldontlie

    client = client or balldontlie.BallDontLie()
    existing = {} if backfill else {g["game_id"]: g for g in (load_doc("basketball_nba") or {}).get("games", [])}
    if backfill or not existing:
        raw = []
        for season in config.NBA_STATS_SEASONS:
            raw += client.games(season)
    else:
        season = current_season("basketball_nba", now.date())
        finals = [g["game_date"] for g in existing.values() if g["season"] == season and g["home_score"] is not None]
        start = (date.fromisoformat(max(finals)) - timedelta(days=2)).isoformat() if finals else None
        # end at tomorrow: without it the API pages through the rest of the season's schedule (~10 requests)
        raw = client.games(season, start_date=start, end_date=(now.date() + timedelta(days=1)).isoformat())
    for g in balldontlie.normalize(raw):
        existing[g["game_id"]] = g
    games = sorted(existing.values(), key=lambda g: (g["game_date"], g["game_id"]))
    return {**save("basketball_nba", games, now, "balldontlie"), "requests": client.requests}


def refresh_safely(state: dict, now: datetime) -> dict | None:
    """Once a day per sport (collector job). NBA is skipped until the backfill exists, since the backfill
    takes several minutes at the free tier's rate limit and would hold up the collector."""
    day = now.strftime("%Y-%m-%d")
    done = state.setdefault("stats_refreshed", {})
    out = {}
    for sport in config.SPORTS:
        if done.get(sport) == day:
            continue
        try:
            if sport == "americanfootball_nfl":
                out[sport] = refresh_nfl(now)
            elif not config.BALLDONTLIE_API_KEY:
                out[sport] = {"skipped": "BALLDONTLIE_API_KEY is not set"}
                continue
            elif load_doc(sport) is None:
                out[sport] = {"skipped": "run the one-time NBA backfill first (python -m advantagelab.stats --backfill)"}
                continue
            else:
                out[sport] = refresh_nba(now)
            done[sport] = day
        except Exception as exc:  # noqa: BLE001  stats must never stop the collector
            log.exception("Refreshing %s stats failed", sport)
            out[sport] = {"error": f"{exc.__class__.__name__}: {exc}"[:200]}
    return out or None


_cache: dict[str, tuple[float, dict | None]] = {}
_cache_lock = threading.Lock()


def load_doc(sport: str, max_age: float = 600) -> dict | None:
    with _cache_lock:
        hit = _cache.get(sport)
        if hit and time.monotonic() - hit[0] < max_age:
            return hit[1]
    doc = snapshots.load_json(STATS_REL.format(sport=sport))
    with _cache_lock:
        _cache[sport] = (time.monotonic(), doc)
    return doc


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# --- read-only SQL -------------------------------------------------------------------------------------------

class SQLRefused(ValueError):
    pass


def check_sql(sql: str) -> str:
    """The query, cleaned, if it's one read-only SELECT. Raises SQLRefused with a plain reason otherwise."""
    q = (sql or "").strip().rstrip(";").strip()
    if not q:
        raise SQLRefused("empty query")
    if ";" in q:
        raise SQLRefused("only one statement is allowed")
    if not re.match(r"(?is)^(select|with)\b", q):
        raise SQLRefused("only SELECT queries are allowed")
    if "--" in q or "/*" in q:
        raise SQLRefused("comments are not allowed")
    m = FORBIDDEN.search(q)
    if m:
        raise SQLRefused(f"'{m.group(0)}' is not allowed (read-only)")
    return q


def load_table(con, name: str, columns: list[tuple[str, str]], rows: list[dict]) -> int:
    """Create `name` and fill it column by column (one statement: ~40x faster than a row-by-row executemany)."""
    con.execute(f"CREATE TABLE {name} ({', '.join(f'{n} {t}' for n, t in columns)})")
    if rows:
        cols = ", ".join(f"UNNEST($p{i})::{t}" for i, (_n, t) in enumerate(columns))
        con.execute(f"INSERT INTO {name} SELECT {cols}",
                    {f"p{i}": [r.get(n) for r in rows] for i, (n, _t) in enumerate(columns)})
    return len(rows)


def connect():
    """An in-memory DuckDB that can't read files or the network."""
    return duckdb.connect(":memory:", config={"enable_external_access": False})


class StatsDB:
    """An in-memory DuckDB with team_games, no file or network access, and a time limit per query."""

    def __init__(self, games: list[dict]):
        self.con = connect()
        self.rows = load_table(self.con, "team_games", COLUMNS, team_rows(games))

    @classmethod
    def from_saved(cls, sports: list[str] | str | None = None) -> "StatsDB":
        games = []
        if isinstance(sports, str):
            sports = [sports]
        for sport in sports or list(config.SPORTS):
            games += (load_doc(sport) or {}).get("games", [])
        return cls(games)

    def query(self, sql: str, max_rows: int = MAX_ROWS) -> dict:
        """Run a checked query on its own cursor. {columns, rows (list of lists), truncated}."""
        return run_query(self.con, sql, max_rows)


def run_query(con, sql: str, max_rows: int = MAX_ROWS) -> dict:
    """A checked, read-only query with a time limit. {columns, rows (list of lists), truncated}."""
    q = check_sql(sql)
    cur = con.cursor()
    timer = threading.Timer(QUERY_TIMEOUT_SECONDS, cur.interrupt)
    timer.start()
    try:
        res = cur.execute(f"SELECT * FROM ({q}) AS q LIMIT {max_rows + 1}")
        columns = [d[0] for d in res.description]
        rows = [[_plain(v) for v in row] for row in res.fetchall()]
    except duckdb.InterruptException:
        raise SQLRefused(f"the query took longer than {QUERY_TIMEOUT_SECONDS} s") from None
    except duckdb.Error as exc:
        raise SQLRefused(f"the query failed: {str(exc).splitlines()[0][:200]}") from None
    finally:
        timer.cancel()
        cur.close()
    return {"columns": columns, "rows": rows[:max_rows], "truncated": len(rows) > max_rows}


def _plain(v):
    """JSON-friendly values: dates as text, Decimals as floats."""
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if v is not None and v.__class__.__name__ == "Decimal":
        return float(v)
    return v


def main(argv: list[str] | None = None) -> int:
    """uv run python -m advantagelab.stats [--backfill] : refresh NFL, and NBA (backfill the first time)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(description=main.__doc__)
    p.add_argument("--backfill", action="store_true", help="download every NBA season in NBA_STATS_SEASONS")
    p.add_argument("--sport", choices=["nfl", "nba", "both"], default="both")
    a = p.parse_args(argv)
    now = snapshots.now_utc()
    if a.sport in ("nfl", "both"):
        print("NFL:", refresh_nfl(now))
    if a.sport in ("nba", "both"):
        if not config.BALLDONTLIE_API_KEY:
            print("NBA: skipped, BALLDONTLIE_API_KEY is not set in .env")
        else:
            print("NBA: downloading (the free tier allows 5 requests a minute, so this takes a few minutes)...")
            print("NBA:", refresh_nba(now, backfill=a.backfill))
    db = StatsDB.from_saved()
    print(f"team_games rows: {db.rows}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
