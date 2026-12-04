"""Builds normalized sportsbook rows (the collector's format) for tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from advantagelab.oddsmath import decimal_to_american
from advantagelab.timeutil import iso

NOW = datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)      # 11 am ET pick window
HOME, AWAY = "Miami Heat", "Washington Wizards"


def row(book, market, side, price, point=None, event="evt-1", start=None, updated=None, ts=None, sport="basketball_nba"):
    ts = ts or NOW
    return {
        "ts": iso(ts), "source": "odds_api", "pull": "pick", "sport": sport, "event_id": event,
        "commence_time": iso(start or NOW + timedelta(hours=8)), "home_team": HOME, "away_team": AWAY,
        "book": book, "book_last_update": iso(updated or ts - timedelta(minutes=3)), "market": market,
        "market_last_update": iso(updated or ts - timedelta(minutes=3)), "side": side, "point": point,
        "price_decimal": float(price), "price_american": round(decimal_to_american(float(price))),
    }


def h2h(book, home_price, away_price, **kw):
    return [row(book, "h2h", HOME, home_price, **kw), row(book, "h2h", AWAY, away_price, **kw)]


def spread(book, home_point, home_price, away_price, **kw):
    return [row(book, "spreads", HOME, home_price, point=home_point, **kw),
            row(book, "spreads", AWAY, away_price, point=-home_point, **kw)]


def total(book, point, over_price, under_price, **kw):
    return [row(book, "totals", "Over", over_price, point=point, **kw),
            row(book, "totals", "Under", under_price, point=point, **kw)]


def outlier_market(outlier_book="fanduel", outlier_away=2.40, **kw):
    """Four books at 1.80 / 2.10 and one book paying more on the away side.

    Proportional no-vig for two outcomes: p_away = d_home / (d_home + d_away) = 1.8 / 3.9 = 6/13.
    At 2.40 the outlier's edge is 6/13 * 2.40 - 1 = 1.4/13 = 0.107692 (+$10.77 per $100).
    """
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += h2h(b, 1.80, 2.10, **kw)
    rows += h2h(outlier_book, 1.62, outlier_away, **kw)
    return rows
