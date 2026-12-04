"""Gold tests for the betting math. Every expected value is computed by hand (shown in comments)."""

import pytest

from advantagelab import oddsmath as om

approx = lambda x: pytest.approx(x, abs=1e-6)  # noqa: E731


# --- odds formats ---

@pytest.mark.parametrize("american, decimal", [
    (120, 2.20),            # 1 + 120/100
    (-110, 1.9090909091),   # 1 + 100/110
    (-200, 1.5),            # 1 + 100/200
    (100, 2.0),
    (-100, 2.0),
    (350, 4.5),
])
def test_american_to_decimal(american, decimal):
    assert om.american_to_decimal(american) == approx(decimal)


@pytest.mark.parametrize("decimal, american", [(2.20, 120), (1.9090909091, -110), (1.5, -200), (2.0, 100), (4.5, 350)])
def test_decimal_to_american(decimal, american):
    assert om.decimal_to_american(decimal) == pytest.approx(american, abs=1e-6)


def test_implied_prob():
    assert om.implied_prob(om.american_to_decimal(-110)) == approx(0.5238095238)   # 110/210
    assert om.implied_prob(om.american_to_decimal(120)) == approx(0.4545454545)    # 100/220
    assert om.prob_to_decimal(0.25) == approx(4.0)


@pytest.mark.parametrize("bad", [50, -50, 99.9, 0])
def test_bad_american_odds(bad):
    with pytest.raises(ValueError):
        om.american_to_decimal(bad)


def test_bad_inputs():
    with pytest.raises(ValueError):
        om.implied_prob(1.0)
    with pytest.raises(ValueError):
        om.ev_per_100(1.2, 2.0)
    with pytest.raises(ValueError):
        om.kalshi_fee(10, 1.0)


# --- margin removal ---

def test_overround_standard_line():
    d = om.american_to_decimal(-110)
    assert om.overround([d, d]) == approx(0.0476190476)   # 2 × 110/210 − 1


def test_no_vig_even_line():
    d = om.american_to_decimal(-110)
    assert om.no_vig_probs([d, d]) == [approx(0.5), approx(0.5)]


def test_no_vig_favorite_underdog():
    # -150 → 0.6, +130 → 0.4347826; total 1.0347826
    probs = om.no_vig_probs([om.american_to_decimal(-150), om.american_to_decimal(130)])
    assert probs == [approx(0.5798319328), approx(0.4201680672)]


def test_no_vig_three_way():
    # 2.5, 3.2, 3.0 → 0.4, 0.3125, 0.333333; total 1.0458333
    probs = om.no_vig_probs([2.5, 3.2, 3.0])
    assert probs == [approx(0.3824701195), approx(0.2988047809), approx(0.3187250996)]
    assert sum(probs) == approx(1.0)


def test_no_vig_power_method_takes_more_off_the_longshot():
    decimals = [om.american_to_decimal(-300), om.american_to_decimal(250)]
    prop = om.no_vig_probs(decimals)
    power = om.no_vig_probs(decimals, method="power")
    assert sum(power) == approx(1.0)
    assert power[0] > prop[0] and power[1] < prop[1]


def test_no_vig_needs_two_outcomes():
    with pytest.raises(ValueError):
        om.no_vig_probs([2.0])


def test_consensus():
    assert om.consensus_prob([0.50, 0.52, 0.54]) == approx(0.52)
    assert om.consensus_prob([0.50, 0.51, 0.60], method="median") == approx(0.51)


# --- value and stake ---

def test_ev_per_100():
    assert om.ev_per_100(0.5, 2.2) == approx(10.0)           # 100 × (0.5 × 2.2 − 1)
    assert om.ev_per_100(0.5, om.american_to_decimal(-110)) == approx(-4.5454545455)
    assert om.ev_per_100(1 / 2.2, 2.2) == approx(0.0)         # fair price, no edge
    assert om.edge(0.5, 2.2) == approx(0.10)


def test_kelly():
    assert om.kelly_fraction(0.5, 2.2) == approx(0.0833333333)   # (1.1 − 1) / 1.2
    assert om.kelly_fraction(0.4, 2.2) == 0.0                     # negative edge → no bet


def test_paper_stake_fraction_and_cap():
    # quarter Kelly = 0.0208333 > 2% cap → $20 on $1,000
    assert om.paper_stake(0.5, 2.2, 1000) == 20.0
    # p = 0.47 at 2.2: Kelly = 0.034/1.2 = 0.0283333, quarter = 0.0070833 → $7.08 on $1,000
    assert om.paper_stake(0.47, 2.2, 1000) == 7.08
    assert om.paper_stake(0.4, 2.2, 1000) == 0.0


def test_prob_lose():
    assert om.prob_lose(0.42) == approx(0.58)


# --- Kalshi fees ---

@pytest.mark.parametrize("contracts, price, rate, rounding, fee", [
    (100, 0.50, 0.07, "cent", 1.75),     # 0.07 × 100 × 0.25
    (1, 0.50, 0.07, "cent", 0.02),       # 0.0175 rounds up to 2¢
    (1, 0.50, 0.07, "6dp", 0.0175),
    (10, 0.90, 0.07, "cent", 0.07),      # 0.07 × 10 × 0.09 = 0.063 → 7¢
    (10, 0.90, 0.07, "6dp", 0.063),
    (100, 0.50, 0.0175, "cent", 0.44),   # maker: 0.4375 → 44¢
    (100, 0.10, 0.07, "cent", 0.63),     # 0.07 × 100 × 0.09
    (0, 0.50, 0.07, "cent", 0.0),
])
def test_kalshi_fee(contracts, price, rate, rounding, fee):
    assert om.kalshi_fee(contracts, price, rate=rate, rounding=rounding) == approx(fee)


def test_kalshi_fee_peaks_at_50_cents():
    fees = {p: om.kalshi_fee(100, p) for p in (0.1, 0.3, 0.5, 0.7, 0.9)}
    assert max(fees, key=fees.get) == 0.5


def test_kalshi_multiplier():
    assert om.kalshi_fee(100, 0.50, multiplier=0.5) == approx(0.88)   # 0.875 → 88¢


def test_kalshi_effective_decimal_and_ev():
    # 100 contracts at 50¢: cost $50 + $1.75 fee = $51.75 for a $100 payout
    d = om.kalshi_effective_decimal(0.50, contracts=100)
    assert d == approx(1.9323671498)
    assert om.ev_per_100(0.55, d) == approx(6.2801932367)    # 100 × (0.55 × 1.93237 − 1)
    # without fees 50¢ would be exactly 2.0; the fee is what makes a 50/50 contract a losing bet
    assert om.ev_per_100(0.5, d) < 0


# --- grading ---

def test_clv():
    assert om.clv_price(2.2, 2.0) == approx(0.10)
    assert om.clv_price(1.9, 2.0) == approx(-0.05)
    assert om.clv_prob(2.2, 0.5) == approx(0.10)
    assert om.clv_prob(2.2, 0.48) == approx(0.056)   # 0.48 × 2.2 − 1


def test_brier():
    assert om.brier([0.7, 0.2], [1, 0]) == approx(0.065)   # (0.09 + 0.04) / 2
    assert om.brier([0.5], [1]) == approx(0.25)
    with pytest.raises(ValueError):
        om.brier([0.5], [1, 0])


def test_profit():
    assert om.profit(10, 2.2, True) == approx(12.0)
    assert om.profit(10, 2.2, False) == approx(-10.0)
    assert om.profit(10, 2.2, None) == 0.0
