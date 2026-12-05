"""The Odds API v4 client (sportsbook odds).

Costs, from the v4 docs (checked Dec 3, 2026):
- /sports and /events are free.
- /odds costs markets × regions credits. Up to 10 bookmakers count as one region.
  A call that returns no events costs nothing.
- /events/{id}/odds (player props, one game per call) costs the number of markets that came back × regions.
  Markets with no data cost nothing.
Every call records the credit headers (x-requests-remaining / -used / -last) so the collector can
log them and enforce its budget.

The key is sent as a query parameter. It never appears in logs or error messages: httpx request
logging is turned down to WARNING, and errors name only the path.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timezone

import httpx

from advantagelab import config

log = logging.getLogger("advantagelab.odds_api")
logging.getLogger("httpx").setLevel(logging.WARNING)   # httpx logs full URLs, which include the key


class OddsAPIError(Exception):
    pass


def iso(dt: datetime) -> str:
    """The Odds API wants ISO 8601 without fractional seconds, e.g. 2026-12-04T00:00:00Z."""
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def odds_cost(markets: list[str], bookmakers: list[str]) -> int:
    """Credits one /odds call will cost if it returns any events."""
    return len(markets) * max(1, math.ceil(len(bookmakers) / 10))


class OddsAPI:
    def __init__(self, api_key: str | None = None, base: str | None = None, transport: httpx.BaseTransport | None = None):
        self.api_key = api_key if api_key is not None else config.ODDS_API_KEY
        if not self.api_key:
            raise OddsAPIError("ODDS_API_KEY is not set. Add it to .env (see .env.example).")
        self.http = httpx.Client(base_url=base or config.ODDS_API_BASE, timeout=30, transport=transport,
                                 headers={"User-Agent": "advantagelab-collector/0.1"})
        self.credits: dict = {}     # last seen credit headers

    def _get(self, path: str, params: dict) -> list | dict:
        params = {**params, "apiKey": self.api_key}
        for attempt in range(3):
            try:
                r = self.http.get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise OddsAPIError(f"Network error on {path}: {exc.__class__.__name__}") from None
                time.sleep(2 * (attempt + 1))
                continue
            self._read_credits(r, path)
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == 2:
                    raise OddsAPIError(f"HTTP {r.status_code} on {path} after retries")
                time.sleep(3 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise OddsAPIError(f"HTTP {r.status_code} on {path}: {r.text[:200]}")
            return r.json()
        raise OddsAPIError(f"Gave up on {path}")

    def _read_credits(self, r: httpx.Response, path: str) -> None:
        h = r.headers
        if "x-requests-remaining" not in h:
            return
        def num(name):
            try:
                return int(float(h.get(name, "")))
            except ValueError:
                return None
        self.credits = {"remaining": num("x-requests-remaining"), "used": num("x-requests-used"),
                        "last": num("x-requests-last"), "path": path}
        log.info("Odds API %s: cost %s credits, %s used, %s remaining", path, self.credits["last"],
                 self.credits["used"], self.credits["remaining"])

    def events(self, sport: str, start: datetime, end: datetime) -> list[dict]:
        """Upcoming games with start times. Free."""
        return self._get(f"/sports/{sport}/events", {
            "commenceTimeFrom": iso(start), "commenceTimeTo": iso(end), "dateFormat": "iso"})

    def odds(self, sport: str, start: datetime, end: datetime, markets: list[str] | None = None,
             bookmakers: list[str] | None = None, regions: str | None = None) -> list[dict]:
        """Odds for games starting between start and end. Paid: see odds_cost()."""
        params = {"markets": ",".join(markets or config.ODDS_MARKETS), "oddsFormat": "decimal",
                  "dateFormat": "iso", "commenceTimeFrom": iso(start), "commenceTimeTo": iso(end)}
        if regions:
            params["regions"] = regions
        else:
            params["bookmakers"] = ",".join(bookmakers or config.ODDS_BOOKMAKERS)
        return self._get(f"/sports/{sport}/odds", params)

    def event_odds(self, sport: str, event_id: str, markets: list[str], bookmakers: list[str] | None = None) -> dict:
        """One game's odds for any markets (player props). Paid: markets returned × regions."""
        return self._get(f"/sports/{sport}/events/{event_id}/odds", {
            "markets": ",".join(markets), "oddsFormat": "decimal", "dateFormat": "iso",
            "bookmakers": ",".join(bookmakers or config.ODDS_BOOKMAKERS)})

    def scores(self, sport: str, days_from: int = 1, event_ids: list[str] | None = None) -> list[dict]:
        """Live, upcoming and finished games (up to 3 days back) with scores.

        Costs 2 credits with days_from (needed to get finished games), 1 without.
        """
        if not 1 <= days_from <= 3:
            raise ValueError("days_from must be 1, 2 or 3")
        params = {"daysFrom": days_from, "dateFormat": "iso"}
        if event_ids:
            params["eventIds"] = ",".join(event_ids)
        return self._get(f"/sports/{sport}/scores", params)


def normalize_scores(payload: list[dict], collected_at: str) -> list[dict]:
    """One row per game. Scores arrive as strings; they become ints (None until the game has a score)."""
    rows = []
    for g in payload:
        by_team = {}
        for s in g.get("scores") or []:
            try:
                by_team[s.get("name")] = int(str(s.get("score")).strip())
            except (TypeError, ValueError):
                continue
        home, away = g.get("home_team"), g.get("away_team")
        rows.append({
            "ts": collected_at, "source": "odds_api", "sport": g.get("sport_key"), "event_id": g.get("id"),
            "commence_time": g.get("commence_time"), "home_team": home, "away_team": away,
            "completed": bool(g.get("completed")), "home_score": by_team.get(home), "away_score": by_team.get(away),
            "last_update": g.get("last_update"),
        })
    return rows


def normalize_odds(payload: list[dict], collected_at: str, pull: str) -> list[dict]:
    """One row per (game, book, market, outcome). Prices are decimal odds as the API sent them.
    Player props carry the player's name (the API's "description"); other rows have player None."""
    from advantagelab.oddsmath import decimal_to_american

    rows = []
    for ev in payload:
        for bk in ev.get("bookmakers", []):
            for mk in bk.get("markets", []):
                for oc in mk.get("outcomes", []):
                    price = oc.get("price")
                    if not isinstance(price, (int, float)) or price <= 1:
                        continue
                    rows.append({
                        "ts": collected_at, "source": "odds_api", "pull": pull,
                        "sport": ev.get("sport_key"), "event_id": ev.get("id"),
                        "commence_time": ev.get("commence_time"),
                        "home_team": ev.get("home_team"), "away_team": ev.get("away_team"),
                        "book": bk.get("key"), "book_last_update": bk.get("last_update"),
                        "market": mk.get("key"), "market_last_update": mk.get("last_update"),
                        "side": oc.get("name"), "point": oc.get("point"), "player": oc.get("description"),
                        "price_decimal": float(price),
                        "price_american": round(decimal_to_american(float(price))),
                    })
    return rows
