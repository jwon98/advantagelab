"""The structured output every scout returns: a candidate edge. Pydantic checks the schema, so a scout
that returns a malformed candidate fails loudly instead of putting a bad number on a card.
"""

from __future__ import annotations

import hashlib
import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

GAME_MARKETS = ("h2h", "spreads", "totals")
# Player props: Odds API market key → the stat in plain words (Kalshi lists the same stats as "X+" ladders).
PROP_STATS = {
    "player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
    "player_threes": "threes", "player_points_rebounds_assists": "points + rebounds + assists",
    "player_rush_yds": "rushing yards", "player_reception_yds": "receiving yards",
    "player_pass_yds": "passing yards", "player_receptions": "receptions",
}
Scout = Literal["price", "market", "logic", "forecaster", "props"]


def is_prop(market: str | None) -> bool:
    return market in PROP_STATS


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
    market: str                                # h2h, spreads, totals, or a player prop (PROP_STATS)
    side: str                                  # team name, or "Over" / "Under"
    point: float | None = None                 # spread, total or prop line; None for moneyline
    player: str | None = None                  # player props only: the player's name as the sportsbooks spell it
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

    @field_validator("market")
    @classmethod
    def _known_market(cls, v: str) -> str:
        if v not in GAME_MARKETS and not is_prop(v):
            raise ValueError(f"unknown market {v!r}")
        return v

    @property
    def bet_key(self) -> str:
        """The same bet at any venue: game, market, (player,) side and line."""
        return bet_key(self.event_id, self.market, self.side, self.point, self.player)


def bet_key(event_id: str, market: str, side: str, point: float | None, player: str | None = None) -> str:
    line = '' if point is None else f'{point:g}'
    if player:
        return f"{event_id}|{market}|{player}|{side}|{line}"
    return f"{event_id}|{market}|{side}|{line}"


def describe_bet(market: str, side: str, point: float | None, player: str | None = None) -> str:
    if is_prop(market) and player and point is not None:
        stat = PROP_STATS[market]
        if point % 1:                                   # half-point lines: say it the way Kalshi does
            n = math.ceil(point)
            return f"{player} {n}+ {stat}" if side == "Over" else f"{player} under {n} {stat}"
        return f"{player} {side.lower()} {point:g} {stat}"
    if market == "h2h":
        return f"{side} win"
    if market == "spreads":
        return f"{side} {point:+g}"
    return f"{side} {point:g}"


def make_id(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12]
