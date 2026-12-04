"""Betting math. Pure functions with no I/O, so every number Advantage Lab shows can be checked exactly.

Conventions:
- "decimal" odds are the total payout per $1 staked, stake included (+120 American = 2.20 decimal).
- Probabilities are floats in (0, 1).
- Money comes back as floats in dollars. Kalshi fees use Decimal internally so rounding is exact.
"""

from __future__ import annotations

import math
from decimal import ROUND_CEILING, Decimal
from statistics import mean, median
from typing import Iterable, Sequence

# --- odds formats ----------------------------------------------------------------------------------


def american_to_decimal(american: float) -> float:
    """+120 → 2.20, -110 → 1.9091. American odds between -100 and +100 don't exist."""
    if -100 < american < 100:
        raise ValueError(f"American odds must be <= -100 or >= +100, got {american}")
    if american > 0:
        return 1 + american / 100
    return 1 + 100 / abs(american)


def decimal_to_american(decimal: float) -> float:
    """2.20 → +120, 1.9091 → -110 (before rounding)."""
    _check_decimal(decimal)
    if decimal >= 2:
        return (decimal - 1) * 100
    return -100 / (decimal - 1)


def implied_prob(decimal: float) -> float:
    """The chance a price implies, margin included: 1 / decimal odds."""
    _check_decimal(decimal)
    return 1 / decimal


def prob_to_decimal(p: float) -> float:
    """The fair decimal price for a probability (no margin)."""
    _check_prob(p)
    return 1 / p


# --- removing the bookmaker's margin -----------------------------------------------------------------


def overround(decimals: Sequence[float]) -> float:
    """The book's margin: how far the implied probabilities of all outcomes add up past 1."""
    return sum(implied_prob(d) for d in decimals) - 1


def no_vig_probs(decimals: Sequence[float], method: str = "proportional") -> list[float]:
    """Fair probabilities for a complete set of outcomes (e.g. both sides of a moneyline).

    proportional: scale implied probabilities so they add up to 1 (the standard method).
    power: find k with sum(q_i ** k) = 1. It takes more margin off longshots than favorites, which
           matches the favorite-longshot bias in betting prices.
    """
    if len(decimals) < 2:
        raise ValueError("Need at least two outcomes to remove the margin")
    q = [implied_prob(d) for d in decimals]
    total = sum(q)
    if method == "proportional":
        return [x / total for x in q]
    if method == "power":
        if abs(total - 1) < 1e-12:
            return list(q)
        lo, hi = (1.0, 50.0) if total > 1 else (0.01, 1.0)   # sum(q^k) falls as k grows
        for _ in range(200):
            k = (lo + hi) / 2
            if sum(x ** k for x in q) > 1:
                lo = k
            else:
                hi = k
        k = (lo + hi) / 2
        probs = [x ** k for x in q]
        s = sum(probs)
        return [x / s for x in probs]
    raise ValueError(f"Unknown method {method!r}")


def consensus_prob(probs: Iterable[float], method: str = "mean") -> float:
    """Combine one outcome's no-vig probability across books into a single fair probability."""
    values = list(probs)
    if not values:
        raise ValueError("No probabilities to combine")
    for p in values:
        _check_prob(p)
    return mean(values) if method == "mean" else median(values)


# --- value and stake ---------------------------------------------------------------------------------


def ev_per_100(p: float, decimal: float) -> float:
    """Expected profit per $100 staked at these odds, if the true chance of winning is p."""
    _check_prob(p)
    _check_decimal(decimal)
    return 100 * (p * decimal - 1)


def edge(p: float, decimal: float) -> float:
    """Expected return per $1 staked (ev_per_100 / 100)."""
    return ev_per_100(p, decimal) / 100


def kelly_fraction(p: float, decimal: float) -> float:
    """The full-Kelly share of bankroll to stake. 0 when the bet has no positive edge."""
    _check_prob(p)
    _check_decimal(decimal)
    return max(0.0, (p * decimal - 1) / (decimal - 1))


def paper_stake(p: float, decimal: float, bankroll: float, fraction: float = 0.25, cap: float = 0.02) -> float:
    """Fractional Kelly stake, capped at `cap` of bankroll. Rounded down to the cent."""
    share = min(fraction * kelly_fraction(p, decimal), cap)
    return math.floor(bankroll * share * 100) / 100


def prob_lose(p: float) -> float:
    _check_prob(p)
    return 1 - p


# --- Kalshi ---------------------------------------------------------------------------------------------

KALSHI_TAKER_RATE = 0.07
# Sports series use fee_type "quadratic_with_maker_fees". The maker rate below (a quarter of the taker
# rate) is inferred from Kalshi's series schema. Check Kalshi's fee schedule before quoting it.
KALSHI_MAKER_RATE = 0.0175


def kalshi_fee(contracts: float, price: float, rate: float = KALSHI_TAKER_RATE, multiplier: float = 1.0,
               rounding: str = "cent") -> float:
    """Kalshi trading fee in dollars: rate × multiplier × contracts × P × (1 − P), rounded up.

    rounding="cent" rounds up to the next cent (Kalshi's published fee schedule).
    rounding="6dp" rounds up to $0.000001 (the API docs' fee-rounding page).
    """
    _check_price(price)
    if contracts < 0:
        raise ValueError("contracts must be >= 0")
    p = Decimal(str(price))
    raw = Decimal(str(rate)) * Decimal(str(multiplier)) * Decimal(str(contracts)) * p * (1 - p)
    step = {"cent": Decimal("0.01"), "6dp": Decimal("0.000001")}.get(rounding)
    if step is None:
        raise ValueError(f"Unknown rounding {rounding!r}")
    return float((raw / step).to_integral_value(rounding=ROUND_CEILING) * step)


def kalshi_effective_decimal(price: float, contracts: float = 100, rate: float = KALSHI_TAKER_RATE,
                             multiplier: float = 1.0, rounding: str = "cent") -> float:
    """Kalshi price as decimal odds with the fee included: payout / (cost + fee).

    A contract pays $1 if it wins. This lets Kalshi sit next to sportsbooks in the same math.
    """
    if contracts <= 0:
        raise ValueError("contracts must be > 0")
    cost = contracts * price + kalshi_fee(contracts, price, rate, multiplier, rounding)
    return contracts / cost


# --- grading ---------------------------------------------------------------------------------------------


def clv_price(pick_decimal: float, close_decimal: float) -> float:
    """Closing line value as price: how much better the pick's odds were than the closing odds."""
    _check_decimal(pick_decimal)
    _check_decimal(close_decimal)
    return pick_decimal / close_decimal - 1


def clv_prob(pick_decimal: float, close_fair_prob: float) -> float:
    """Closing line value as expected return: the pick's edge using the closing no-vig probability."""
    return edge(close_fair_prob, pick_decimal)


def brier(probs: Sequence[float], outcomes: Sequence[int]) -> float:
    """Mean squared error of probability forecasts against 0/1 outcomes. Lower is better."""
    if len(probs) != len(outcomes) or not probs:
        raise ValueError("probs and outcomes must be the same non-zero length")
    return sum((p - o) ** 2 for p, o in zip(probs, outcomes)) / len(probs)


def profit(stake: float, decimal: float, won: bool | None) -> float:
    """Profit of a settled bet. won=None means a push or void (stake back)."""
    if won is None:
        return 0.0
    return stake * (decimal - 1) if won else -stake


# --- checks ---------------------------------------------------------------------------------------------


def _check_decimal(d: float) -> None:
    if not d > 1:
        raise ValueError(f"Decimal odds must be > 1, got {d}")


def _check_prob(p: float) -> None:
    if not 0 < p < 1:
        raise ValueError(f"Probability must be between 0 and 1, got {p}")


def _check_price(price: float) -> None:
    if not 0 < price < 1:
        raise ValueError(f"Kalshi price must be between $0 and $1, got {price}")
