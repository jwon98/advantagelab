"""Kalshi public market data (no login needed for reads).

Endpoints used (docs checked Dec 3, 2026):
- GET /events?series_ticker=X&status=open&with_nested_markets=true  → open games with all their markets
- GET /markets?series_ticker=X&status=settled&min_settled_ts=T       → results (result = "yes" / "no", and
  expiration_value: for player props, the player's final stat, checked against live settled markets Dec 5, 2026)
Both page with `cursor` until it comes back empty. Prices are dollar strings like "0.5600".
Kalshi's occurrence and expiration times are not game start times. Start times come from the Odds API.
"""

from __future__ import annotations

import logging
import time

import httpx

from advantagelab import config

log = logging.getLogger("advantagelab.kalshi")


class KalshiError(Exception):
    pass


class Kalshi:
    def __init__(self, base: str | None = None, transport: httpx.BaseTransport | None = None, pause: float = 0.2):
        self.http = httpx.Client(base_url=base or config.KALSHI_API_BASE, timeout=30, transport=transport,
                                 headers={"User-Agent": "advantagelab-collector/0.1", "Accept": "application/json"})
        self.pause = pause
        self.requests = 0

    def _get(self, path: str, params: dict) -> dict:
        delay = 1.0
        for attempt in range(5):
            try:
                r = self.http.get(path, params=params)
                self.requests += 1
            except httpx.HTTPError as exc:
                if attempt == 4:
                    raise KalshiError(f"Network error on {path}: {exc.__class__.__name__}") from None
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 429 or r.status_code >= 500:   # no penalty for 429, just back off
                if attempt == 4:
                    raise KalshiError(f"HTTP {r.status_code} on {path} after retries")
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code != 200:
                raise KalshiError(f"HTTP {r.status_code} on {path}: {r.text[:200]}")
            if self.pause:
                time.sleep(self.pause)
            return r.json()
        raise KalshiError(f"Gave up on {path}")

    def _paged(self, path: str, params: dict, key: str, max_pages: int = 20) -> list[dict]:
        out, cursor = [], None
        for _ in range(max_pages):
            data = self._get(path, {**params, **({"cursor": cursor} if cursor else {})})
            out.extend(data.get(key, []))
            cursor = data.get("cursor")
            if not cursor:
                break
        return out

    def open_events(self, series_ticker: str) -> list[dict]:
        return self._paged("/events", {"series_ticker": series_ticker, "status": "open",
                                       "with_nested_markets": "true", "limit": 200}, "events")

    def open_markets(self, series_ticker: str) -> list[dict]:
        """Every open market in a series (1,000 a page), for the Logic Scout's sweep."""
        return self._paged("/markets", {"series_ticker": series_ticker, "status": "open", "limit": 1000},
                           "markets", max_pages=30)

    def settled_markets(self, series_ticker: str, since_ts: int) -> list[dict]:
        return self._paged("/markets", {"series_ticker": series_ticker, "status": "settled",
                                        "min_settled_ts": since_ts, "limit": 1000}, "markets")


def _dollars(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def market_row(m: dict, collected_at: str, sport: str, series: str, event: dict | None = None) -> dict:
    event = event or {}
    return {
        "ts": collected_at, "source": "kalshi", "sport": sport, "series": series,
        "event_ticker": m.get("event_ticker") or event.get("event_ticker"),
        "event_title": event.get("title"), "event_sub_title": event.get("sub_title"),
        "market_ticker": m.get("ticker"), "title": m.get("title"), "yes_sub_title": m.get("yes_sub_title"),
        "strike_type": m.get("strike_type"), "floor_strike": m.get("floor_strike"),
        "status": m.get("status"), "result": m.get("result") or None,
        "yes_bid": _dollars(m.get("yes_bid_dollars")), "yes_ask": _dollars(m.get("yes_ask_dollars")),
        "no_bid": _dollars(m.get("no_bid_dollars")), "no_ask": _dollars(m.get("no_ask_dollars")),
        "last_price": _dollars(m.get("last_price_dollars")),
        "yes_bid_size": _dollars(m.get("yes_bid_size_fp")), "yes_ask_size": _dollars(m.get("yes_ask_size_fp")),
        "volume": _dollars(m.get("volume_fp")), "volume_24h": _dollars(m.get("volume_24h_fp")),
        "open_interest": _dollars(m.get("open_interest_fp")),
        "close_time": m.get("close_time"), "settlement_ts": m.get("settlement_ts"),
        "expected_expiration_time": m.get("expected_expiration_time"),
        # The value Kalshi settled on, once settled: a player prop's final stat ("31", "60 rushing yards"),
        # or "Confirmed DNP" (result "scalar") when the player didn't play. Grades PrizePicks lines exactly.
        "expiration_value": m.get("expiration_value") or None,
    }


def normalize_events(events: list[dict], collected_at: str, sport: str, series: str) -> list[dict]:
    return [market_row(m, collected_at, sport, series, ev) for ev in events for m in ev.get("markets", [])]


def normalize_markets(markets: list[dict], collected_at: str, sport: str, series: str) -> list[dict]:
    return [market_row(m, collected_at, sport, series) for m in markets]
