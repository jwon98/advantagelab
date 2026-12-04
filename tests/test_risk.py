from datetime import timedelta

import pytest

from advantagelab import risk
from advantagelab.scouts import price
from tests.oddsrows import AWAY, NOW, h2h, outlier_market


def review(rows, **limits):
    return risk.review(price.scout(rows), NOW, risk.Limits(**limits) if limits else None)


def test_outlier_becomes_a_pick_with_exact_stake():
    r = review(outlier_market())
    assert r.checked == 1 and r.rejections == []          # 2.40 shifts the others' consensus too little
    (p,) = r.picks
    assert p["venue"] == "fanduel" and p["bet_key"] == f"evt-1|h2h|{AWAY}|"
    # full Kelly = edge / (d - 1) = (1.4/13) / 1.4 = 1/13; quarter Kelly = 1.923% (under the 2% cap)
    assert p["kelly_full"] == pytest.approx(1 / 13, abs=1e-6)
    assert p["stake"] == 19.23                       # $1000 x 1/52, rounded down to the cent
    assert p["prob_lose"] == pytest.approx(7 / 13, abs=1e-6)
    assert p["expected_profit"] == pytest.approx(19.23 * 1.4 / 13, abs=0.01)


def rejected_for(r, venue=None):
    """Rules failed, for one venue's candidates (default: every non-trivial rejection).

    A skewed outlier book also shifts the others' consensus a little, so the other books get tiny
    "edges" too. Those fail min_edge, which is correct, and they're left out here.
    """
    return [rule for rej in r.rejections for rule in rej["rules_failed"]
            if (rej["venue"] == venue if venue else rej["edge"] >= 0.02)]


def test_reference_books_are_not_bettable():
    r = review(outlier_market(outlier_book="bovada"))
    assert r.picks == [] and rejected_for(r) == ["bettable_book"]
    assert "fair price only" in r.rejections[0]["reasons"][0]


def test_edge_too_small():
    r = review(outlier_market(outlier_away=2.20))      # 6/13 x 2.20 - 1 = 1.5%
    assert r.picks == [] and rejected_for(r, "fanduel") == ["min_edge"]


def test_edge_too_big_to_trust():
    r = review(outlier_market(outlier_away=2.60))      # 6/13 x 2.60 - 1 = 20%
    assert r.picks == [] and rejected_for(r) == ["max_edge"]


def test_stale_price():
    rows = outlier_market()
    for x in rows:
        if x["book"] == "fanduel":
            x["market_last_update"] = "2026-12-05T15:15:00Z"    # 45 min before the pull
    r = review(rows)
    assert rejected_for(r) == ["fresh_price"] and "45 min" in r.rejections[0]["reasons"][0]


def test_too_close_to_start_and_started():
    assert rejected_for(review(outlier_market(start=NOW + timedelta(minutes=10)))) == ["lead_time"]
    r = review(outlier_market(start=NOW - timedelta(minutes=1)))
    assert rejected_for(r) == ["lead_time"] and r.rejections[0]["reasons"] == ["The game has started"]


def test_not_enough_books():
    rows = [x for x in outlier_market() if x["book"] != "betrivers"]   # 3 other books
    assert rejected_for(review(rows)) == ["enough_books"]
    assert review(rows, min_books=3).picks


def test_longshot():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += h2h(b, 1.05, 12.0)
    rows += h2h("fanduel", 1.02, 13.5)                 # fair 1.05/13.05 = 8%, edge 8.6%
    r = review(rows)
    assert r.picks == [] and rejected_for(r) == ["not_longshot"]


def test_all_failed_rules_are_reported_together():
    r = review(outlier_market(outlier_book="bovada", outlier_away=2.20))
    assert rejected_for(r, "bovada") == ["bettable_book", "min_edge"]


def test_best_price_wins_and_the_rest_are_logged():
    rows = []
    for b in ["pinnacle", "betmgm", "betrivers", "lowvig"]:
        rows += h2h(b, 1.80, 2.10)
    rows += h2h("fanduel", 1.62, 2.40) + h2h("draftkings", 1.62, 2.35)
    r = review(rows)
    (p,) = r.picks
    assert p["venue"] == "fanduel"
    assert p["edge"] == pytest.approx((4 * 6 / 13 + 1.62 / 3.97) / 5 * 2.40 - 1, abs=1e-9)
    assert p["also_at"] == [{"venue": "draftkings", "price_decimal": 2.35, "price_american": 135}]
    assert rejected_for(r) == ["best_price"]
    (dup,) = [x for x in r.rejections if x["rules_failed"] == ["best_price"]]
    assert dup["venue"] == "draftkings" and "FanDuel has a better price" in dup["reasons"][0]
