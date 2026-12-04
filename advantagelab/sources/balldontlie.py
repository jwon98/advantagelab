"""NBA results from the balldontlie API (docs checked Dec 4, 2026: https://docs.balldontlie.io).

- GET https://api.balldontlie.io/v1/games, key in the `Authorization` header (no prefix).
- Filters: seasons[] (start year: 2026 = 2026-27), start_date / end_date (YYYY-MM-DD), per_page up to
  100, cursor pagination via meta.next_cursor (absent on the last page).
- Free tier: /games is included, 5 requests a minute. We wait 13 s between pages.
- A finished game has status_state "final" (status "Final"). No betting lines on the free tier.

The key is never logged: httpx request logging is turned down to WARNING, and errors name only the path.
"""

from __future__ import annotations

import logging
import time

import httpx

from advantagelab import config
from advantagelab.kalshi_venue import NBA as KALSHI_NBA

log = logging.getLogger("advantagelab.balldontlie")
logging.getLogger("httpx").setLevel(logging.WARNING)
BASE = "https://api.balldontlie.io/v1"
PAGE_WAIT_SECONDS = 13
NAMES = set(KALSHI_NBA.values())
ALIASES = {"LA Clippers": "Los Angeles Clippers"}


class BallDontLieError(Exception):
    pass


class BallDontLie:
    def __init__(self, api_key: str | None = None, transport: httpx.BaseTransport | None = None,
                 wait: float = PAGE_WAIT_SECONDS):
        self.api_key = api_key if api_key is not None else config.BALLDONTLIE_API_KEY
        if not self.api_key:
            raise BallDontLieError("BALLDONTLIE_API_KEY is not set. Get a free key at https://app.balldontlie.io")
        self.wait = wait
        self.requests = 0
        self.http = httpx.Client(base_url=BASE, timeout=30, transport=transport,
                                 headers={"Authorization": self.api_key, "User-Agent": "advantagelab-stats/0.1"})

    def _get(self, path: str, params: list[tuple]) -> dict:
        for attempt in range(3):
            if self.requests:
                time.sleep(self.wait)                  # free tier: 5 requests a minute
            self.requests += 1
            try:
                r = self.http.get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise BallDontLieError(f"Network error on {path}: {exc.__class__.__name__}") from None
                continue
            if r.status_code == 429 and attempt < 2:
                time.sleep(60)
                continue
            if r.status_code == 401:
                raise BallDontLieError("balldontlie refused the key (401). Check BALLDONTLIE_API_KEY.")
            if r.status_code >= 400:
                raise BallDontLieError(f"balldontlie {path} returned {r.status_code}")
            return r.json()
        raise BallDontLieError(f"balldontlie {path} kept failing")

    def games(self, season: int, start_date: str | None = None, end_date: str | None = None,
              max_pages: int = 20) -> list[dict]:
        params: list[tuple] = [("seasons[]", season), ("per_page", 100)]
        if start_date:
            params.append(("start_date", start_date))
        if end_date:
            params.append(("end_date", end_date))
        out, cursor = [], None
        for _ in range(max_pages):
            page = self._get("/games", params + ([("cursor", cursor)] if cursor else []))
            out += page.get("data", [])
            cursor = (page.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        return out


def team_name(team: dict) -> str | None:
    name = ALIASES.get(team.get("full_name"), team.get("full_name"))
    return name if name in NAMES else None


def normalize(games: list[dict]) -> list[dict]:
    """balldontlie games → the shared games format. Unfinished games keep empty scores."""
    out, unknown = [], set()
    for g in games:
        home, away = team_name(g.get("home_team") or {}), team_name(g.get("visitor_team") or {})
        if not home or not away:
            unknown.update(t.get("full_name") for t in (g.get("home_team") or {}, g.get("visitor_team") or {})
                           if team_name(t) is None)
            continue
        final = g.get("status_state") == "final" or g.get("status") == "Final"
        out.append({
            "sport": "basketball_nba", "game_id": f"bdl-{g['id']}", "season": g["season"],
            "game_date": g["date"][:10], "week": None, "playoff": bool(g.get("postseason")), "neutral": False,
            "home_team": home, "away_team": away,
            "home_score": g.get("home_team_score") if final else None,
            "away_score": g.get("visitor_team_score") if final else None,
            "home_line": None, "total_line": None,
        })
    if unknown:
        log.warning("balldontlie team names not mapped (games skipped): %s", sorted(n for n in unknown if n))
    return out
