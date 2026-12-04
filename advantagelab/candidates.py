"""The structured output every scout returns: a candidate edge. Pydantic checks the schema, so a scout
that returns a malformed candidate fails loudly instead of putting a bad number on a card.
"""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Market = Literal["h2h", "spreads", "totals"]
Scout = Literal["price", "market", "logic", "forecaster"]


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Numbers keep full precision. Only the display rounds them, so the stake and grades are exact.

    candidate_id: str
    scout: Scout
    sport: str
    event_id: str
    commence_time: str
    home_team: str
    away_team: str
    market: Market
    side: str                                  # team name, or "Over" / "Under"
    point: float | None = None                 # spread or total line; None for moneyline
    bet: str                                   # the bet in plain words, e.g. "Miami Heat -5.5"
    venue: str                                 # sportsbook key, or "kalshi"
    price_decimal: float = Field(gt=1)
    price_american: int
    priced_at: str                             # when we recorded this price (snapshot time)
    price_updated_at: str | None = None        # when the venue last changed it, if known
    fair_prob: float = Field(gt=0, lt=1)       # consensus chance with the margin removed
    implied_prob: float = Field(gt=0, lt=1)    # the chance this price implies
    edge: float                                # expected return per $1
    ev_per_100: float                          # expected profit per $100
    consensus_books: list[str]                 # books behind fair_prob (the venue itself excluded)
    sharp_prob: float | None = None            # Pinnacle's own no-vig chance, if Pinnacle priced it
    method: str = ""                           # how fair_prob was computed, for "How we got this"
    liquidity: float | None = None             # contracts on offer at this price (Kalshi only)
    venue_ref: dict | None = None              # exact contract to buy (Kalshi: ticker, yes/no, ask, fee)

    @property
    def bet_key(self) -> str:
        """The same bet at any venue: game, market, side and line."""
        return bet_key(self.event_id, self.market, self.side, self.point)


def bet_key(event_id: str, market: str, side: str, point: float | None) -> str:
    return f"{event_id}|{market}|{side}|{'' if point is None else f'{point:g}'}"


def describe_bet(market: str, side: str, point: float | None) -> str:
    if market == "h2h":
        return f"{side} win"
    if market == "spreads":
        return f"{side} {point:+g}"
    return f"{side} {point:g}"


def make_id(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12]
