"""Market Scout: the ladder model, Kalshi rungs no sportsbook prices, one pick per ladder, model closing line."""

from datetime import timedelta
from statistics import NormalDist

import pytest

from advantagelab import feed, ladder, quotes, referee, risk, users
from advantagelab.candidates import bet_key
from advantagelab.kalshi_venue import _price_row
from advantagelab.ledger import Ledger
from advantagelab.scouts import ScoutInput, market, run_all
from advantagelab.timeutil import iso
from tests.oddsrows import AWAY, HOME, NOW, spread, total

Z = NormalDist()
START = NOW + timedelta(hours=8)
GAME = {"event_id": "evt-1", "home_team": HOME, "away_team": AWAY, "commence_time": iso(START)}


def books(home_point=-5.5, ts=NOW):
    """Four books, Heat -5.5 at a coin flip (1.91 / 1.91), total 221.5 at a coin flip."""
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += spread(b, home_point, 1.91, 1.91, ts=ts) + total(b, 221.5, 1.91, 1.91, ts=ts)
    return rows


def rung(side, point, ask, size=500, contract="yes", market="spreads"):
    r = _price_row(GAME, market, side, point, ask, size, iso(NOW), f"KX-{side[:3]}{point}", contract, ask - 0.02)
    return {**r, "sport": "basketball_nba"}


def ladder_rows():
    """Model (center Heat by 5.5, width 12): Wizards +7.5 at 52 cents is +5.3 per $100 and +9.5 at 59 cents is
    +3.9 (one ladder: only the best may become a pick). Heat -9.5 at 33 cents is positive by the model but
    under the 50-cent floor. A Kalshi contract at the main line is the Price Scout's job. Under 251.5 at 80
    cents is a "huge edge" from the model's far tail, which the Risk Manager's max_edge must refuse.
    Over 241.5 at 6 cents is a longshot this scout never buys."""
    return [rung(AWAY, 7.5, 0.52, contract="no"), rung(AWAY, 9.5, 0.59, contract="no"), rung(HOME, -9.5, 0.33),
            rung(HOME, -5.5, 0.45), rung("Under", 251.5, 0.80, contract="no", market="totals"),
            rung("Over", 241.5, 0.06, market="totals")]


def test_model_gives_back_the_consensus_at_the_main_line():
    c = ladder.centers(books())[("evt-1", "spreads")]
    assert c.mu == pytest.approx(5.5) and c.books == ("betmgm", "betrivers", "draftkings", "pinnacle")
    assert ladder.fair(c, HOME, -5.5) == pytest.approx(0.5) and ladder.fair(c, AWAY, 5.5) == pytest.approx(0.5)
    assert ladder.fair(c, HOME, -9.5) == pytest.approx(1 - Z.cdf(4 / 12))
    assert ladder.fair(c, HOME, -9.5) + ladder.fair(c, AWAY, 9.5) == pytest.approx(1)
    assert ladder.fair(c, HOME, -12.5) < ladder.fair(c, HOME, -9.5) < ladder.fair(c, HOME, -1.5)
    t = ladder.centers(books())[("evt-1", "totals")]
    assert ladder.fair(t, "Over", 221.5) == pytest.approx(0.5)
    assert ladder.fair(t, "Over", 239.5) == pytest.approx(1 - Z.cdf(18 / 18))


def test_uneven_prices_move_the_center():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm"]:
        rows += spread(b, -3.0, 1.80, 2.05)                  # the Heat cover -3 more often than not
    c = ladder.centers(rows)[("evt-1", "spreads")]
    p = 2.05 / (1.80 + 2.05)
    assert c.prob == pytest.approx(p) and c.mu == pytest.approx(3 + 12 * Z.inv_cdf(p))
    assert ladder.fair(c, HOME, -3.0) == pytest.approx(p)


def test_scout_prices_only_rungs_no_sportsbook_offers_and_only_the_favorite_side():
    found = market.scout(books() + ladder_rows())
    assert sorted(c.bet for c in found) == ["Under 251.5", "Washington Wizards +7.5", "Washington Wizards +9.5"]
    c = next(c for c in found if c.point == 7.5)
    assert c.scout == "market" and c.venue == "kalshi" and c.fair_prob == pytest.approx(Z.cdf(2 / 12))
    assert c.ev_per_100 == pytest.approx(5.3, abs=0.1) and "model" in c.method and "assumed" in c.method
    assert c.venue_ref["fair_source"] == "model" and c.venue_ref["ticker"] and c.venue_ref["contract"] == "no"


def test_risk_manager_keeps_one_rung_per_ladder():
    rev = risk.review(market.scout(books() + ladder_rows()), NOW)
    assert [p["bet"] for p in rev.picks] == ["Washington Wizards +7.5"]
    other = next(r for r in rev.rejections if r["bet"] == "Washington Wizards +9.5")
    assert other["rules_failed"] == ["one_per_ladder"] and "+7.5" in other["reasons"][0]
    tail = next(r for r in rev.rejections if r["bet"] == "Under 251.5")     # the model's tails aren't trusted
    assert "max_edge" in tail["rules_failed"]
    thin = risk.review(market.scout(books() + [rung(AWAY, 7.5, 0.52, size=20, contract="no")]), NOW)
    assert not thin.picks and thin.rejections[0]["rules_failed"] == ["liquidity"]


def test_fan_out_runs_every_scout():
    kalshi_snapshot = []          # the venue rows come from Kalshi snapshots; here we feed rows straight in
    cands, rep = run_all(ScoutInput(now=NOW, odds_rows=books(), kalshi_rows=kalshi_snapshot))
    assert set(rep) == {"price", "market", "logic", "forecaster"} and all("error" not in r for r in rep.values())
    direct = market.scout(books() + ladder_rows())
    assert all(c.scout == "market" for c in direct)


def test_quotes_label_model_fair_chances_and_the_feed_shows_the_pick():
    rows = books() + ladder_rows()
    book = quotes.QuoteBook(rows, NOW)
    alt, main = bet_key("evt-1", "spreads", AWAY, 7.5), bet_key("evt-1", "spreads", HOME, -5.5)
    assert book.quote(alt, "kalshi")["fair_source"] == "model" and "normally" in book.quote(alt, "kalshi")["fair_note"]
    assert book.quote(main, "kalshi")["fair_source"] == "consensus"
    led = Ledger()
    (pick,) = risk.review(market.scout(rows), NOW).picks
    led.append_pick(pick, NOW)
    cards = feed.build(book, led.picks(), {**users.DEFAULT_SETTINGS}, NOW, set(), {})
    edge = next(c for c in cards if c["kind"] == "edge")
    assert edge["tag"] == "Longshot bias" and edge["fair_source"] == "model" and not edge["edge_gone"]
    assert edge["ev_per_100"] == pytest.approx(pick["ev_per_100"])
    assert all(c["point"] in (None, -5.5, 5.5, 221.5) for c in cards if c["kind"] == "best")   # no rung floods


def test_referee_closes_a_ladder_pick_with_the_model():
    pick = {"event_id": "evt-1", "market": "spreads", "side": HOME, "point": -9.5, "home_team": HOME,
            "venue": "kalshi", "scout": "market", "bet": "Miami Heat -9.5"}
    close_rows = books(home_point=-6.5, ts=START - timedelta(minutes=10))
    out = referee.closing_line(close_rows, pick, START, after=NOW)
    assert out["fair_prob"] == pytest.approx(1 - Z.cdf(3 / 12)) and "ladder model" in out["note"]
    assert referee.closing_line(close_rows, {**pick, "scout": "price"}, START, after=NOW)["fair_prob"] is None
