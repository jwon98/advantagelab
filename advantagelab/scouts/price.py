"""Price Scout: bet the outlier price, not an opinion (Kaunitz, Zhong & Kreiner 2017).

For every game, market and line, each sportsbook's two prices are turned into fair chances by removing
that book's margin (no-vig). For a given book, the fair chance of an outcome is the average no-vig
chance across all the OTHER books (leave-one-out, so an outlier can't pull its own consensus toward
itself). When the book's price pays more than that fair chance is worth, it's a candidate edge.

Only the same line is compared: Heat -5.5 at one book is never mixed with Heat -6 at another.
The scout reports every positive edge. The Risk Manager decides which ones are worth a pick.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from advantagelab import config, oddsmath
from advantagelab.candidates import Candidate, describe_bet, make_id

SHARP_BOOK = "pinnacle"
METHOD = ("Fair chance = average no-vig chance at the other books for the same line "
          "(each book's margin removed proportionally). Edge = fair chance x decimal odds - 1.")


def line_key(row: dict) -> float | None:
    """The line, from the home team's point of view for spreads."""
    market, point = row["market"], row.get("point")
    if market == "h2h":
        return None
    if point is None:
        raise ValueError("spread and total rows need a point")
    if market == "spreads" and row["side"] != row["home_team"]:
        return -point
    return point


def group_lines(rows: list[dict]) -> dict[tuple, dict[str, dict[str, dict]]]:
    """(event, market, line) → book → side → row. Only books that price both sides are kept."""
    groups: dict[tuple, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        if r.get("market") not in ("h2h", "spreads", "totals") or not r.get("event_id"):
            continue
        try:
            key = (r["event_id"], r["market"], line_key(r))
        except ValueError:
            continue
        groups[key][r["book"]][r["side"]] = r
    out = {}
    for key, books in groups.items():
        complete = {b: sides for b, sides in books.items() if len(sides) == 2}
        side_sets = {frozenset(s) for s in complete.values()}
        if len(side_sets) == 1 and len(complete) >= 2:      # every book agrees on the two outcomes
            out[key] = complete
    return out


# Venues that are compared against the consensus but never part of it. Kalshi's two sides include its
# fee and a bid/ask spread, and its order books can be thin, so the fair price comes from sportsbooks.
# PrizePicks has no prices at all (a fixed payout per entry), so its placeholder odds must never count.
NOT_IN_CONSENSUS = frozenset({"kalshi"}) | config.DFS_BOOKS


def scout(rows: list[dict], min_consensus_books: int = 2) -> list[Candidate]:
    """Every positive-edge price, with its fair chance from at least `min_consensus_books` other books."""
    candidates = []
    for (event_id, market, _line), books in group_lines(rows).items():
        no_vig: dict[str, dict[str, float]] = {}
        for book, sides in books.items():
            names = sorted(sides)
            probs = oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])
            no_vig[book] = dict(zip(names, probs))
        for book, sides in books.items():
            others = [b for b in books if b != book and b not in NOT_IN_CONSENSUS]
            if len(others) < min_consensus_books:
                continue
            for side, row in sides.items():
                fair = mean(no_vig[b][side] for b in others)
                price = row["price_decimal"]
                ev = oddsmath.ev_per_100(fair, price)
                if ev <= 0:
                    continue
                point = row.get("point")
                candidates.append(Candidate(
                    candidate_id=make_id("price", event_id, market, side, point, book, row["ts"]),
                    scout="price", sport=row["sport"], event_id=event_id,
                    commence_time=row["commence_time"], home_team=row["home_team"], away_team=row["away_team"],
                    market=market, side=side, point=point, bet=describe_bet(market, side, point),
                    venue=book, price_decimal=price, price_american=int(row["price_american"]),
                    priced_at=row["ts"], price_updated_at=row.get("market_last_update") or row.get("book_last_update"),
                    fair_prob=fair, implied_prob=oddsmath.implied_prob(price),
                    edge=ev / 100, ev_per_100=ev, consensus_books=sorted(others),
                    sharp_prob=no_vig[SHARP_BOOK][side] if SHARP_BOOK in no_vig and SHARP_BOOK != book else None,
                    method=METHOD, liquidity=row.get("liquidity"), venue_ref=row.get("venue_ref"),
                ))
    return candidates
