import pytest

from advantagelab.scouts import ScoutInput, price, run_all
from tests.oddsrows import AWAY, HOME, NOW, h2h, outlier_market, spread, total


def test_outlier_is_the_only_candidate_with_exact_numbers():
    cands = price.scout(outlier_market())
    assert len(cands) == 1
    c = cands[0]
    assert (c.venue, c.side, c.market, c.bet) == ("fanduel", AWAY, "h2h", f"{AWAY} win")
    # fair = 1.8 / 3.9 = 6/13 from the four other books; edge = 6/13 * 2.40 - 1 = 1.4/13
    assert c.fair_prob == pytest.approx(6 / 13, abs=1e-6)
    assert c.edge == pytest.approx(1.4 / 13, abs=1e-6)
    assert c.ev_per_100 == pytest.approx(140 / 13, abs=1e-4)
    assert c.implied_prob == pytest.approx(1 / 2.4, abs=1e-6)
    assert c.price_american == 140
    assert c.consensus_books == ["betmgm", "betrivers", "draftkings", "pinnacle"]
    assert c.sharp_prob == pytest.approx(6 / 13, abs=1e-6)     # Pinnacle's own no-vig chance
    assert c.priced_at == "2026-12-05T16:00:00Z"


def test_outlier_does_not_count_toward_its_own_fair_price():
    # With leave-one-out, adding more of the same outlier book's skew never raises its own fair chance.
    (c,) = [x for x in price.scout(outlier_market(outlier_away=2.60)) if x.venue == "fanduel"]
    assert c.fair_prob == pytest.approx(6 / 13, abs=1e-6)


def test_different_lines_are_never_mixed():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm"]:
        rows += spread(b, -5.5, 1.91, 1.91)
    rows += spread("fanduel", -6.0, 2.10, 1.75)      # a different line, alone: nothing to compare it to
    assert price.scout(rows) == []


def test_spread_sides_share_one_line_key():
    groups = price.group_lines(spread("pinnacle", -5.5, 1.91, 1.91) + spread("fanduel", -5.5, 1.95, 1.87))
    assert list(groups) == [("evt-1", "spreads", -5.5)]


def test_spread_candidate_uses_the_sides_own_point():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += spread(b, -5.5, 1.91, 1.91)
    rows += spread("fanduel", -5.5, 1.80, 2.05)
    (c,) = price.scout(rows)
    assert (c.side, c.point, c.bet) == (AWAY, 5.5, f"{AWAY} +5.5")
    assert c.edge == pytest.approx(0.5 * 2.05 - 1, abs=1e-6)


def test_totals_candidate():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += total(b, 221.5, 1.91, 1.91)
    rows += total("fanduel", 221.5, 2.02, 1.80)
    (c,) = price.scout(rows)
    assert (c.side, c.point, c.bet) == ("Over", 221.5, "Over 221.5")


def test_book_with_one_side_is_ignored():
    rows = outlier_market()
    rows = [r for r in rows if not (r["book"] == "fanduel" and r["side"] == HOME)]
    assert price.scout(rows) == []


def test_min_consensus_books():
    rows = h2h("pinnacle", 1.8, 2.1) + h2h("fanduel", 1.62, 2.4)
    assert price.scout(rows, min_consensus_books=2) == []
    # with one book each, each book is the other's "outlier": FanDuel's away side, Pinnacle's home side
    found = {(c.venue, c.side) for c in price.scout(rows, min_consensus_books=1)}
    assert found == {("fanduel", "Washington Wizards"), ("pinnacle", "Miami Heat")}


def test_fan_out_runs_scouts_and_survives_a_broken_one():
    def broken(_inp):
        raise RuntimeError("boom")

    def malformed(_inp):
        return [{"scout": "price"}]

    scouts = {"price": lambda inp: price.scout(inp.odds_rows), "broken": broken, "malformed": malformed}
    cands, report = run_all(ScoutInput(now=NOW, odds_rows=outlier_market()), scouts)
    assert len(cands) == 1
    assert report["price"]["candidates"] == 1
    assert "boom" in report["broken"]["error"]
    assert report["malformed"] == {"candidates": 0, "malformed": 1, "seconds": report["malformed"]["seconds"]}
