"""NFL results with closing lines, from nflverse's public games file (checked Dec 4, 2026).

https://github.com/nflverse/nfldata/raw/master/data/games.csv has one row per game since 1999, updated
during the season: scores, and the closing `spread_line` and `total_line`. nflverse convention:
spread_line is the home team's expected margin (positive = home favored), result = home - away.
"""

from __future__ import annotations

import csv
import io
import logging

import httpx

from advantagelab import config
from advantagelab.kalshi_venue import NFL as KALSHI_NFL

log = logging.getLogger("advantagelab.nflverse")
# nflverse codes → the full names The Odds API uses. Same as Kalshi's table except JAX and LA.
TEAMS = {**{k: v for k, v in KALSHI_NFL.items() if k not in ("JAC", "LAR")},
         "JAX": "Jacksonville Jaguars", "LA": "Los Angeles Rams"}


def fetch_csv(url: str | None = None, transport: httpx.BaseTransport | None = None) -> str:
    with httpx.Client(timeout=60, follow_redirects=True, transport=transport,
                      headers={"User-Agent": "advantagelab-stats/0.1"}) as http:
        r = http.get(url or config.NFLVERSE_GAMES_URL)
        r.raise_for_status()
        return r.text


def _num(x: str):
    try:
        return float(x) if x not in ("", "NA") else None
    except ValueError:
        return None


def normalize(text: str, since: int | None = None) -> list[dict]:
    """Finished games (and scheduled ones without scores) from `since`, in the shared games format."""
    since = config.NFL_STATS_SINCE if since is None else since
    out, unknown = [], set()
    for r in csv.DictReader(io.StringIO(text)):
        try:
            season = int(r["season"])
        except (KeyError, ValueError):
            continue
        if season < since:
            continue
        home, away = TEAMS.get(r["home_team"]), TEAMS.get(r["away_team"])
        if not home or not away:
            unknown.update(t for t in (r["home_team"], r["away_team"]) if t not in TEAMS)
            continue
        hs, as_ = _num(r.get("home_score", "")), _num(r.get("away_score", ""))
        spread = _num(r.get("spread_line", ""))
        out.append({
            "sport": "americanfootball_nfl", "game_id": r["game_id"], "season": season,
            "game_date": r["gameday"], "week": int(r["week"]) if r.get("week", "").isdigit() else None,
            "playoff": r.get("game_type") not in ("REG", ""), "neutral": r.get("location") == "Neutral",
            "home_team": home, "away_team": away,
            "home_score": None if hs is None else int(hs), "away_score": None if as_ is None else int(as_),
            "home_line": None if spread is None else -spread,       # sportsbook style: negative = favored
            "total_line": _num(r.get("total_line", "")),
        })
    if unknown:
        log.warning("nflverse team codes not mapped (games skipped): %s", sorted(unknown))
    return out
