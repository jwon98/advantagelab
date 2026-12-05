"""Risk Manager: the guardrails between a scout's candidate and an agent pick. Plain code, no LLM.

Every rule has a name and a plain-words reason. A candidate becomes a pick only if it passes every rule.
Every rejection is kept with all the rules it failed, so the app can show what was turned down and why.
When several books offer the same bet with an edge, only the best price becomes the pick.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from advantagelab import config, oddsmath
from advantagelab.candidates import Candidate
from advantagelab.timeutil import iso, minutes_between


@dataclass
class Limits:
    bettable: list[str] = field(default_factory=lambda: list(config.BETTABLE_BOOKS))
    min_edge: float = config.MIN_EDGE
    min_edge_by_scout: dict = field(default_factory=lambda: {"forecaster": config.FORECAST_MIN_EDGE})
    max_edge: float = config.MAX_EDGE
    min_books: int = config.MIN_CONSENSUS_BOOKS
    stale_minutes: int = config.STALE_MINUTES
    min_lead_minutes: int = config.MIN_LEAD_MINUTES
    min_fair_prob: float = config.MIN_FAIR_PROB
    min_contracts: int = config.MIN_KALSHI_CONTRACTS
    bankroll: float = config.PAPER_BANKROLL
    kelly_fraction: float = config.KELLY_FRACTION
    stake_cap: float = config.STAKE_CAP


def _name(book: str) -> str:
    return config.BOOK_NAMES.get(book, book)


def rules(limits: Limits, now: datetime) -> list[tuple[str, Callable[[Candidate], str | None]]]:
    """(rule name, check). A check returns None when the candidate passes, else the reason in plain words."""
    def bettable(c):
        if c.venue not in limits.bettable:
            return f"{_name(c.venue)} is used for the fair price only, not for picks"

    def min_edge(c):
        floor = limits.min_edge_by_scout.get(c.scout, limits.min_edge)
        if c.edge < floor:
            extra = " for the Forecaster, whose chance is its own estimate" if c.scout in limits.min_edge_by_scout else ""
            return f"Edge is ${c.ev_per_100:.2f} per $100, under the ${floor * 100:.2f} minimum{extra}"

    def max_edge(c):
        if c.edge > limits.max_edge:
            return (f"Edge of ${c.ev_per_100:.2f} per $100 is too big to trust. "
                    "It's most likely a stale or wrong price")

    def enough_books(c):
        if len(c.consensus_books) < limits.min_books:
            return f"Only {len(c.consensus_books)} other books priced this line (need {limits.min_books})"

    def fresh(c):
        if c.price_updated_at:
            age = minutes_between(c.price_updated_at, c.priced_at)
            if age > limits.stale_minutes:
                return f"{_name(c.venue)} last updated this price {age:.0f} min before we checked it"

    def lead_time(c):
        left = minutes_between(now, c.commence_time)
        if left < limits.min_lead_minutes:
            return ("The game has started" if left <= 0
                    else f"The game starts in {left:.0f} min (need {limits.min_lead_minutes})")

    def not_longshot(c):
        if c.fair_prob < limits.min_fair_prob:
            return (f"Fair chance is {c.fair_prob:.0%}, under {limits.min_fair_prob:.0%}. "
                    "Longshots lose money on average")

    def liquid(c):
        if c.venue == "kalshi" and (c.liquidity or 0) < limits.min_contracts:
            return (f"Only {c.liquidity or 0:.0f} contracts on offer at this price on Kalshi "
                    f"(need {limits.min_contracts})")

    return [("bettable_book", bettable), ("min_edge", min_edge), ("max_edge", max_edge),
            ("enough_books", enough_books), ("fresh_price", fresh), ("lead_time", lead_time),
            ("not_longshot", not_longshot), ("liquidity", liquid)]


def to_pick(c: Candidate, limits: Limits, others: list[Candidate]) -> dict:
    """The pick: the candidate plus a capped fractional-Kelly paper stake and the chance of losing."""
    stake = oddsmath.paper_stake(c.fair_prob, c.price_decimal, limits.bankroll, limits.kelly_fraction, limits.stake_cap)
    return {
        **c.model_dump(),
        "bet_key": c.bet_key,
        "stake": stake,
        "bankroll": limits.bankroll,
        "kelly_full": round(oddsmath.kelly_fraction(c.fair_prob, c.price_decimal), 6),
        "prob_lose": round(oddsmath.prob_lose(c.fair_prob), 6),
        "expected_profit": round(stake * c.edge, 2),
        "also_at": [{"venue": o.venue, "price_decimal": o.price_decimal, "price_american": o.price_american}
                    for o in others],
    }


@dataclass
class Review:
    picks: list[dict]
    rejections: list[dict]
    checked: int


def review(candidates: list[Candidate], now: datetime, limits: Limits | None = None) -> Review:
    limits = limits or Limits()
    checks = rules(limits, now)
    passed: dict[str, list[Candidate]] = {}
    rejections = []
    for c in candidates:
        failed = [{"rule": name, "reason": why} for name, check in checks if (why := check(c))]
        if failed:
            rejections.append(_rejection(c, failed, now))
        else:
            passed.setdefault(c.bet_key, []).append(c)

    best_of: list[tuple[Candidate, list[Candidate]]] = []
    for group in passed.values():
        group.sort(key=lambda c: (c.price_decimal, c.edge), reverse=True)
        best, rest = group[0], group[1:]
        best_of.append((best, rest))
        for o in rest:
            rejections.append(_rejection(o, [{"rule": "best_price", "reason":
                f"{_name(best.venue)} has a better price for the same bet ({best.price_american:+d})"}], now))

    # Rungs of one Kalshi ladder move together, so the Market Scout gets one pick per game and bet type,
    # and the Props Scout one per player and stat.
    ladders: dict[tuple, list] = {}
    for best, rest in best_of:
        if best.scout in ("market", "props"):
            ladders.setdefault((best.scout, best.event_id, best.market, best.player), []).append((best, rest))
    dropped = set()
    for rungs in ladders.values():
        rungs.sort(key=lambda br: br[0].edge, reverse=True)
        top = rungs[0][0]
        for c, _rest in rungs[1:]:
            dropped.add(c.candidate_id)
            rejections.append(_rejection(c, [{"rule": "one_per_ladder", "reason":
                f"Another line of the same Kalshi ladder has a bigger edge ({top.bet})"}], now))
    picks = [to_pick(best, limits, rest) for best, rest in best_of if best.candidate_id not in dropped]
    picks.sort(key=lambda p: p["edge"], reverse=True)
    return Review(picks=picks, rejections=rejections, checked=len(candidates))


def _rejection(c: Candidate, failed: list[dict], now: datetime) -> dict:
    return {"reviewed_at": iso(now), "candidate_id": c.candidate_id, "scout": c.scout, "sport": c.sport,
            "event_id": c.event_id, "bet": c.bet, "venue": c.venue, "price_american": c.price_american,
            "edge": c.edge, "fair_prob": c.fair_prob, "rules_failed": [f["rule"] for f in failed],
            "reasons": [f["reason"] for f in failed]}
