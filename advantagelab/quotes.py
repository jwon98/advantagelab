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

from advantagelab import config, kalshi_venue, ladder, oddsmath, props, snapshots
from advantagelab.candidates import bet_key as make_bet_key
from advantagelab.candidates import describe_bet, is_prop
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines
from advantagelab.timeutil import minutes_between

log = logging.getLogger("advantagelab.quotes")
CACHE_SECONDS = 60


def _days(now: datetime, back: int) -> list[str]:
    return [(now - timedelta(days=k)).strftime("%Y-%m-%d") for k in range(back + 1)]


def latest_odds_rows(sport: str, now: datetime, listing: dict[str, list[dict]] | None = None) -> list[dict]:
    """Rows of the newest Odds API pull (pick window or closing) for the sport, within 2 days."""
    for day in _days(now, 2):
        files = [f for f in _listing(listing, day, sport) if f["label"].startswith("odds_")]
        if files:
            return snapshots.read_rows(files[-1]["rel"])
    return []


def latest_prop_rows(sport: str, now: datetime, listing: dict[str, list[dict]] | None = None,
                     skip_pulls: tuple[str, ...] = ()) -> list[dict]:
    """Player prop rows: the newest prop pull of each game (one file per game and pull), within 2 days.
    skip_pulls: label prefixes to leave out (the Pick'em Scout skips the morning "props_early" pulls)."""
    newest: dict[str, dict] = {}
    for day in reversed(_days(now, 2)):                 # oldest day first, so later files win
        for f in _listing(listing, day, sport):
            if f["label"].startswith("props_") and not f["label"].startswith(tuple(skip_pulls)):
                newest[f["label"].rsplit("_", 1)[-1]] = f
    rows = []
    for f in newest.values():
        rows += snapshots.read_rows(f["rel"])
    return rows


def latest_alt_rows(sport: str, now: datetime) -> list[dict]:
    """Alternate prop rows (PrizePicks goblins and demons, the books' ladders): the newest pull of each game."""
    newest: dict[str, dict] = {}
    for day in reversed(_days(now, 2)):
        for f in snapshots.list_rows("odds_api", day, sport, "altprops_"):
            newest[f["label"].rsplit("_", 1)[-1]] = f
    rows = []
    for f in newest.values():
        rows += snapshots.read_rows(f["rel"])
    return rows


def _listing(listing: dict | None, day: str, sport: str) -> list[dict]:
    if listing is None:
        return snapshots.list_rows("odds_api", day, sport)
    if (day, sport) not in listing:
        listing[(day, sport)] = snapshots.list_rows("odds_api", day, sport)
    return listing[(day, sport)]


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
            if r["book"] in config.DFS_BOOKS:
                continue          # PrizePicks has no prices to quote: its lines become pick'em legs (below)
            self.by_bet[make_bet_key(r["event_id"], r["market"], r["side"], r.get("point"), r.get("player"))][r["book"]] = r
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
        # Player props: exact-line consensus where 3+ books offer the line, else the props model.
        self.prop_fairs = props.fairs([r for r in rows if is_prop(r.get("market"))])
        for key, info in self.prop_fairs.items():
            self.fair[key] = info["fair"]
            self.fair_source[key] = info["source"]
            self.model_note[key] = info["note"]
        self._legs: list[dict] | None = None

    def pickem_legs(self, now: datetime | None = None) -> list[dict]:
        """PrizePicks lines priced by the sportsbooks (pick'em legs), with ages as of `now`."""
        from advantagelab import pickem

        if self._legs is None:
            self._legs = pickem.legs(self.rows, self.now, pickem.kalshi_listed(self.rows), self.prop_fairs)
        now = now or self.now
        return [{**leg, "age_minutes": round(minutes_between(leg["priced_at"], now), 1)} for leg in self._legs]

    def quote(self, bet_key: str, venue: str, now: datetime | None = None) -> dict | None:
        r = self.by_bet.get(bet_key, {}).get(venue)
        if not r:
            return None
        fair = self.fair.get(bet_key)
        return {
            "bet_key": bet_key, "venue": venue, "venue_name": config.BOOK_NAMES.get(venue, venue),
            "sport": r["sport"], "event_id": r["event_id"], "commence_time": r["commence_time"],
            "home_team": r["home_team"], "away_team": r["away_team"], "market": r["market"],
            "side": r["side"], "point": r.get("point"), "player": r.get("player"),
            "bet": describe_bet(r["market"], r["side"], r.get("point"), r.get("player")),
            "settle_ticker": (((self.by_bet[bet_key].get("kalshi") or {}).get("venue_ref") or {}).get("ticker")
                              if is_prop(r["market"]) else None),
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
        listing: dict = {}
        odds = latest_odds_rows(sport, now, listing)
        prop = latest_prop_rows(sport, now, listing)
        kalshi = latest_kalshi_rows(sport, now)
        rows += odds + kalshi_venue.venue_rows(odds, kalshi)
        rows += prop + kalshi_venue.prop_rows(prop, kalshi)[0]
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
