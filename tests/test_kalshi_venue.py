"""Kalshi as a venue: ticker parsing, game matching, contract → price conversion, and the full path to a pick.
Row shapes copy the live Kalshi snapshot of Dec 4, 2026 (PHI at ATL)."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from advantagelab import kalshi_venue as kv
from advantagelab import referee, risk
from advantagelab.oddsmath import kalshi_effective_decimal
from advantagelab.scouts import ScoutInput, run_all
from advantagelab.timeutil import iso
from tests.conftest import FIXTURES

NBA = "basketball_nba"
NOW = datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc)
START = "2026-12-05T00:10:00Z"                      # 7:10 pm ET on Dec 4
HOME, AWAY = "Atlanta Hawks", "Philadelphia 76ers"


def krow(series, suffix, yes_bid, yes_ask, size_bid=5000.0, size_ask=5000.0, strike=None, status="active",
         event="26DEC04PHIATL", sport=NBA):
    return {"ts": iso(NOW), "source": "kalshi", "sport": sport, "series": series,
            "event_ticker": f"{series}-{event}", "market_ticker": f"{series}-{event}-{suffix}",
            "status": status, "strike_type": "greater" if strike is not None else "structured",
            "floor_strike": strike, "yes_bid": yes_bid, "yes_ask": yes_ask,
            "no_bid": round(1 - yes_ask, 2), "no_ask": round(1 - yes_bid, 2),
            "yes_bid_size": size_bid, "yes_ask_size": size_ask}


def book(b, market, side, price, point=None, event="evt-phi-atl"):
    from advantagelab.oddsmath import decimal_to_american
    return {"ts": iso(NOW), "source": "odds_api", "sport": NBA, "event_id": event, "commence_time": START,
            "home_team": HOME, "away_team": AWAY, "book": b, "market": market, "side": side, "point": point,
            "market_last_update": iso(NOW - timedelta(minutes=2)), "price_decimal": price,
            "price_american": round(decimal_to_american(price))}


def books_h2h(home=1.95, away=1.95, names=("pinnacle", "draftkings", "fanduel", "betmgm", "betrivers")):
    return [r for b in names for r in (book(b, "h2h", HOME, home), book(b, "h2h", AWAY, away))]


# --- tickers and team tables --------------------------------------------------------------------------------

@pytest.mark.parametrize("ticker,sport,expected", [
    ("KXNBAGAME-26DEC04PHIATL", NBA, ("2026-12-04", ("PHI", "ATL"))),
    ("KXNFLGAME-26DEC06GBNO", "americanfootball_nfl", ("2026-12-06", ("GB", "NO"))),
    ("KXNFLSPREAD-26DEC06LACTB", "americanfootball_nfl", ("2026-12-06", ("LAC", "TB"))),
    ("KXNFLGAME-26DEC06NONE", "americanfootball_nfl", ("2026-12-06", ("NO", "NE"))),
    ("KXNBAGAME-26XYZ04PHIATL", NBA, None), ("KXNBAGAME-26DEC04PHIXXX", NBA, None), ("garbage", NBA, None),
])
def test_parse_event_ticker(ticker, sport, expected):
    got = kv.parse_event_ticker(ticker, sport)
    assert (None if got is None else (got[0].isoformat(), got[1])) == expected


def test_team_tables_match_the_odds_api_names():
    with open(os.path.join(FIXTURES, "odds_scores_nfl.json"), encoding="utf-8") as f:
        nfl_names = {n for g in json.load(f) for n in (g["home_team"], g["away_team"])}
    assert set(kv.NFL.values()) == nfl_names                       # all 32 teams, exact spelling
    with open(os.path.join(FIXTURES, "odds_scores_nba.json"), encoding="utf-8") as f:
        nba_names = {n for g in json.load(f) for n in (g["home_team"], g["away_team"])}
    assert nba_names <= set(kv.NBA.values()) and len(kv.NBA) == 30


# --- contracts → prices -------------------------------------------------------------------------------------

def test_matching_uses_date_and_team_pair_not_order():
    odds = books_h2h()
    assert set(kv.match_games(odds, [krow("KXNBAGAME", "PHI", 0.51, 0.52)], NBA)) == {"26DEC04PHIATL"}
    flipped = [krow("KXNBAGAME", "PHI", 0.51, 0.52, event="26DEC04ATLPHI")]
    assert set(kv.match_games(odds, flipped, NBA)) == {"26DEC04ATLPHI"}
    other_day = [krow("KXNBAGAME", "PHI", 0.51, 0.52, event="26DEC05PHIATL")]
    assert kv.match_games(odds, other_day, NBA) == {}


def test_winner_contracts_take_the_cheaper_way_to_back_each_team():
    k = [krow("KXNBAGAME", "PHI", 0.51, 0.52, size_bid=29992, size_ask=559626),
         krow("KXNBAGAME", "ATL", 0.47, 0.49, size_bid=54813, size_ask=530251)]
    rows = {r["side"]: r for r in kv.venue_rows(books_h2h(), k)}
    # Philadelphia: YES "PHI wins" at 52c beats NO "ATL wins" at 53c
    assert rows[AWAY]["venue_ref"]["ticker"].endswith("-PHI") and rows[AWAY]["venue_ref"]["contract"] == "yes"
    assert rows[AWAY]["price_decimal"] == pytest.approx(100 / (52 + 1.75))       # fee 0.07*100*.52*.48 = 1.75
    assert rows[AWAY]["liquidity"] == 559626
    # Atlanta: YES "ATL wins" at 49c and NO "PHI wins" at 49c cost the same
    assert rows[HOME]["venue_ref"]["ask"] == 0.49
    assert rows[HOME]["event_id"] == "evt-phi-atl" and rows[HOME]["book"] == "kalshi"


def test_spread_and_total_contracts_map_to_both_sides():
    k = [krow("KXNBASPREAD", "ATL2", 0.43, 0.46, size_bid=6758, size_ask=6597, strike=1.5),
         krow("KXNBATOTAL", "221", 0.50, 0.52, size_bid=100, size_ask=200, strike=220.5)]
    rows = kv.venue_rows(books_h2h(), k)
    got = {(r["market"], r["side"], r["point"]): r for r in rows}
    yes = got[("spreads", HOME, -1.5)]                   # "Atlanta wins by over 1.5" YES = Atlanta -1.5
    no = got[("spreads", AWAY, 1.5)]                     # ... NO = Philadelphia +1.5
    assert (yes["venue_ref"]["contract"], yes["venue_ref"]["ask"], yes["liquidity"]) == ("yes", 0.46, 6597)
    assert (no["venue_ref"]["contract"], no["venue_ref"]["ask"], no["liquidity"]) == ("no", 0.57, 6758)
    assert got[("totals", "Over", 220.5)]["price_decimal"] == pytest.approx(kalshi_effective_decimal(0.52))
    assert got[("totals", "Under", 220.5)]["liquidity"] == 100               # NO size = YES bid size


def test_inactive_extreme_and_unmatched_markets_are_skipped():
    k = [krow("KXNBAGAME", "PHI", 0.51, 0.52, status="closed"), krow("KXNBAGAME", "ATL", 0.47, 0.49, status="closed"),
         krow("KXNBATOTAL", "201", 0.98, 0.99, strike=200.5),
         krow("KXNBAGAME", "BOS", 0.5, 0.52, event="26DEC04BOSDET"), krow("KXNBAGAME", "DET", 0.46, 0.48, event="26DEC04BOSDET")]
    assert kv.venue_rows(books_h2h(), k) == []


# --- through the scout and Risk Manager ---------------------------------------------------------------------

def kalshi_edge_rows(size_ask=5000.0):
    # Sportsbooks: 50/50. Kalshi sells "ATL wins" YES at 47c: 100/(47+1.75) = 2.0513 → edge +2.56%
    return [krow("KXNBAGAME", "ATL", 0.45, 0.47, size_ask=size_ask), krow("KXNBAGAME", "PHI", 0.52, 0.54)]


def test_kalshi_edge_becomes_a_pick_with_the_exact_contract():
    cands, report = run_all(ScoutInput(now=NOW, odds_rows=books_h2h(), kalshi_rows=kalshi_edge_rows()))
    (c,) = [x for x in cands if x.venue == "kalshi"]
    assert c.side == HOME and c.fair_prob == pytest.approx(0.5)
    assert c.edge == pytest.approx(0.5 * 100 / 48.75 - 1)
    assert "kalshi" not in c.consensus_books and len(c.consensus_books) == 5
    (p,) = risk.review(cands, NOW).picks
    assert p["venue"] == "kalshi" and p["venue_ref"]["ticker"] == "KXNBAGAME-26DEC04PHIATL-ATL"
    assert p["venue_ref"]["contract"] == "yes" and p["venue_ref"]["fee_per_100"] == 1.75


def test_thin_kalshi_book_is_rejected():
    cands, _ = run_all(ScoutInput(now=NOW, odds_rows=books_h2h(), kalshi_rows=kalshi_edge_rows(size_ask=40)))
    r = risk.review(cands, NOW)
    assert r.picks == []
    (rej,) = [x for x in r.rejections if x["venue"] == "kalshi"]
    assert rej["rules_failed"] == ["liquidity"] and "40 contracts" in rej["reasons"][0]


def test_kalshi_is_never_part_of_the_sportsbook_consensus():
    # A wild Kalshi price must not move the fair price used for sportsbooks.
    rows = books_h2h() + [book("bovada", "h2h", HOME, 1.80), book("bovada", "h2h", AWAY, 2.12)]
    k = [krow("KXNBAGAME", "ATL", 0.20, 0.22), krow("KXNBAGAME", "PHI", 0.77, 0.79)]
    cands, _ = run_all(ScoutInput(now=NOW, odds_rows=rows, kalshi_rows=k))
    (b,) = [c for c in cands if c.venue == "bovada"]
    assert b.fair_prob == pytest.approx(0.5) and "kalshi" not in b.consensus_books


# --- grading a Kalshi pick on a tie ---------------------------------------------------------------------------

@pytest.mark.parametrize("contract,expected", [("no", "win"), ("yes", "loss")])
def test_kalshi_moneyline_tie_has_no_push(contract, expected):
    pick = {"event_id": "e", "commence_time": START, "home_team": HOME, "away_team": AWAY, "market": "h2h",
            "side": HOME, "point": None, "bet": "x", "bet_key": "k", "sport": NBA, "scout": "price",
            "venue": "kalshi", "venue_ref": {"contract": contract}, "price_decimal": 2.0, "stake": 10.0,
            "fair_prob": 0.5}
    result = {"home_team": HOME, "away_team": AWAY, "home_score": 20, "away_score": 20, "completed": True}
    g = referee.grade_pick({"seq": 1, "body": pick}, result, [], NOW + timedelta(days=1))
    assert g["result"] == expected
