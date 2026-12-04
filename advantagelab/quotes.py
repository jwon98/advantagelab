"""Quotes: the newest price we have recorded for a bet at a venue. No paid calls, ever.

Sportsbook prices come from the latest saved Odds API pull for the sport. Kalshi prices come from the
latest Kalshi snapshot (every 5 minutes). Every quote says when its price was recorded, so the app can
say how old it is. The web app caches the index for a minute.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean

from advantagelab import config, kalshi_venue, ladder, oddsmath, snapshots
from advantagelab.candidates import bet_key as make_bet_key
from advantagelab.candidates import describe_bet
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines
from advantagelab.timeutil import minutes_between

log = logging.getLogger("advantagelab.quotes")
CACHE_SECONDS = 60


def _days(now: datetime, back: int) -> list[str]:
    return [(now - timedelta(days=k)).strftime("%Y-%m-%d") for k in range(back + 1)]


def latest_odds_rows(sport: str, now: datetime) -> list[dict]:
    """Rows of the newest Odds API pull (pick window or closing) for the sport, within 2 days."""
    for day in _days(now, 2):
        files = snapshots.list_rows("odds_api", day, sport, "odds_")
        if files:
            return snapshots.read_rows(files[-1]["rel"])
    return []


def latest_kalshi_rows(sport: str, now: datetime) -> list[dict]:
    """Rows of the newest Kalshi snapshot for the sport (all its series from that run)."""
    for day in _days(now, 1):
        files = [f for f in snapshots.list_rows("kalshi", day, sport) if f["label"].endswith("_open")]
        if files:
            newest = files[-1]["hms"]
            rows = []
            for f in files:
                if f["hms"] == newest:
                    rows += snapshots.read_rows(f["rel"])
            return rows
    return []


class QuoteBook:
    """bet_key → venue → row, plus the sportsbook consensus fair chance for each bet."""

    def __init__(self, rows: list[dict], now: datetime) -> None:
        self.now = now
        self.rows = rows
        self.by_bet: dict[str, dict[str, dict]] = defaultdict(dict)
        self.fair: dict[str, float] = {}
        for r in rows:
            self.by_bet[make_bet_key(r["event_id"], r["market"], r["side"], r.get("point"))][r["book"]] = r
        for (_event, _market, _line), books in group_lines(rows).items():
            no_vig = {}
            for book, sides in books.items():
                if book in NOT_IN_CONSENSUS:
                    continue
                names = sorted(sides)
                no_vig[book] = dict(zip(names, oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])))
            if len(no_vig) < 2:
                continue
            any_sides = next(iter(books.values()))
            for side, r in any_sides.items():
                self.fair[make_bet_key(r["event_id"], r["market"], side, r.get("point"))] = mean(
                    nv[side] for nv in no_vig.values())
        # Lines no two sportsbooks price (Kalshi's ladder rungs): the ladder model's fair chance, labeled.
        self.fair_source: dict[str, str] = {k: "consensus" for k in self.fair}
        self.model_note: dict[str, str] = {}
        for key, (p, center) in ladder.model_fairs(rows, skip=set(self.fair)).items():
            self.fair[key] = p
            self.fair_source[key] = "model"
            self.model_note[key] = ladder.describe(center)

    def quote(self, bet_key: str, venue: str, now: datetime | None = None) -> dict | None:
        r = self.by_bet.get(bet_key, {}).get(venue)
        if not r:
            return None
        fair = self.fair.get(bet_key)
        return {
            "bet_key": bet_key, "venue": venue, "venue_name": config.BOOK_NAMES.get(venue, venue),
            "sport": r["sport"], "event_id": r["event_id"], "commence_time": r["commence_time"],
            "home_team": r["home_team"], "away_team": r["away_team"], "market": r["market"],
            "side": r["side"], "point": r.get("point"), "bet": describe_bet(r["market"], r["side"], r.get("point")),
            "price_decimal": r["price_decimal"], "price_american": int(r["price_american"]),
            "priced_at": r["ts"], "age_minutes": round(minutes_between(r["ts"], now or self.now), 1),
            "fair_prob": fair, "ev_per_100": oddsmath.ev_per_100(fair, r["price_decimal"]) if fair else None,
            "fair_source": self.fair_source.get(bet_key), "fair_note": self.model_note.get(bet_key),
            "venue_ref": r.get("venue_ref"), "liquidity": r.get("liquidity"),
        }

    def best(self, bet_key: str, venues: list[str] | None = None, now: datetime | None = None) -> dict | None:
        """The best price for a bet among `venues` (all venues if None)."""
        options = [v for v in self.by_bet.get(bet_key, {}) if venues is None or v in venues]
        quotes = [self.quote(bet_key, v, now) for v in options]
        quotes = [q for q in quotes if q]
        return max(quotes, key=lambda q: q["price_decimal"]) if quotes else None


def build(now: datetime) -> QuoteBook:
    rows = []
    for sport in config.SPORTS:
        odds = latest_odds_rows(sport, now)
        kalshi = latest_kalshi_rows(sport, now)
        rows += odds + kalshi_venue.venue_rows(odds, kalshi)
    return QuoteBook(rows, now)


_cache: dict = {"book": None, "at": 0.0}
_lock = threading.Lock()


def current(now: datetime) -> QuoteBook:
    """The quote book, rebuilt at most once a minute. Pass `now` to quote() for up-to-date ages."""
    with _lock:
        if _cache["book"] is None or time.monotonic() - _cache["at"] > CACHE_SECONDS:
            _cache["book"] = build(now)
            _cache["at"] = time.monotonic()
        return _cache["book"]


def clear_cache() -> None:
    with _lock:
        _cache["book"] = None
