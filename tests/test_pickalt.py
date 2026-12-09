"""PrizePicks goblins and demons: fair chances from the sportsbooks' alternate ladders, and break-even payouts."""

from datetime import datetime, timedelta, timezone

import pytest

from advantagelab import pickalt, pickemboard

NOW = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
START = NOW + timedelta(hours=3)
NBA = "basketball_nba"
PTS, ALT = "player_points", "player_points_alternate"


def row(book, market, player, point, side, price, ev="ev1", start=START):
    return {"book": book, "event_id": ev, "market": market, "player": player, "point": point, "side": side,
            "price_decimal": price, "sport": NBA, "commence_time": start.isoformat().replace("+00:00", "Z"),
            "home_team": f"Home {ev}", "away_team": f"Away {ev}", "ts": NOW.isoformat().replace("+00:00", "Z")}


def main(book, player, point, over, under, ev="ev1"):
    return [row(book, PTS, player, point, "Over", over, ev), row(book, PTS, player, point, "Under", under, ev)]


def test_overround_from_the_two_sided_main_line():
    exact, by_book = pickalt.overrounds(main("fanduel", "A", 24.5, 1.87, 1.95))
    o = 1 / 1.87 + 1 / 1.95
    assert exact[("fanduel", "ev1", PTS, "A")] == pytest.approx(o)
    assert by_book["fanduel"] == pytest.approx(o)


def test_ladder_takes_the_cut_out_of_alternate_overs_and_keeps_the_main_line_exact():
    rows = main("fanduel", "A", 24.5, 1.90, 1.90)                      # overround 1.0526, no-vig 50%
    alt = [row("fanduel", ALT, "A", 19.5, "Over", 1.30), row("fanduel", ALT, "A", 24.5, "Over", 2.10)]
    (lad,) = pickalt.ladders(rows, alt)[("ev1", PTS, "A")].values()
    o = 2 / 1.90
    assert lad[0] == (19.5, pytest.approx((1 / 1.30) / o))
    assert lad[1] == (24.5, pytest.approx(0.5))                         # the main line's exact price wins


def test_chance_at_reads_exact_lines_interpolates_between_and_never_extrapolates():
    lad = [(15.5, 0.85), (20.5, 0.65), (25.5, 0.40)]
    assert pickalt.chance_at(lad, 20.5) == 0.65
    mid = pickalt.chance_at(lad, 18.0)
    assert 0.65 < mid < 0.85
    assert pickalt.chance_at(lad, 12.5) is None and pickalt.chance_at(lad, 30.5) is None


def test_fair_needs_two_books_and_takes_the_median():
    one = {"fanduel": [(18.5, 0.80)]}
    assert pickalt.fair(one, 18.5) == (None, ["fanduel"])
    three = {"a": [(18.5, 0.78)], "b": [(18.5, 0.82)], "c": [(18.5, 0.90)]}
    p, books = pickalt.fair(three, 18.5)
    assert p == pytest.approx(0.82) and books == ["a", "b", "c"]


def board_rows():
    """Two games. PrizePicks standard 24.5 for A and 8.5 for B, a goblin and a demon each, three books' ladders."""
    rows, alt = [], []
    for ev, player, std in (("ev1", "A", 24.5), ("ev2", "B", 8.5)):
        rows += [row("prizepicks", PTS, player, std, "Over", 1.37, ev), row("prizepicks", PTS, player, std, "Under", 1.37, ev)]
        for book in ("fanduel", "draftkings", "betmgm"):
            rows += main(book, player, std, 1.90, 1.90, ev)
            alt += [row(book, ALT, player, std - 6, "Over", 1.25, ev), row(book, ALT, player, std + 5, "Over", 3.2, ev)]
        alt += [row("prizepicks", ALT, player, std - 5, "Over", 1.73, ev), row("prizepicks", ALT, player, std + 3, "Over", 2.0, ev)]
    return rows, alt


def test_legs_classify_against_the_standard_line_and_price_from_the_books():
    rows, alt = board_rows()
    legs = pickalt.legs(rows, alt, NOW)
    assert len(legs) == 4 and all(leg["fair_prob"] is not None and leg["n_books"] == 3 for leg in legs)
    a = {leg["kind"]: leg for leg in legs if leg["player"] == "A"}
    assert a["goblin"]["point"] == 19.5 and a["demon"]["point"] == 27.5 and a["goblin"]["standard_point"] == 24.5
    assert 0.5 < a["goblin"]["fair_prob"] < 0.8 and a["demon"]["fair_prob"] < 0.5
    assert a["goblin"]["pick"] == "A more than 19.5 points"
    assert legs[0]["kind"] == "goblin"                                  # likeliest first


def test_whole_lines_and_started_games_are_left_out_or_unpriced():
    rows, alt = board_rows()
    alt.append(row("prizepicks", ALT, "A", 20.0, "Over", 1.73))
    leg = next(leg for leg in pickalt.legs(rows, alt, NOW) if leg["point"] == 20.0)
    assert leg["fair_prob"] is None and "Whole-number" in leg["note"]
    assert pickalt.legs(rows, alt, START + timedelta(minutes=1)) == []


def test_pairs_cross_games_and_need_one_over_the_chance_both_hit():
    rows, alt = board_rows()
    legs = pickalt.legs(rows, alt, NOW)
    pairs = pickalt.pairs(legs, [])
    assert pairs and all(p["legs"][0]["event_id"] != p["legs"][1]["event_id"] for p in pairs)
    top = pairs[0]
    assert {leg["kind"] for leg in top["legs"]} == {"goblin"}
    assert top["break_even_payout"] == pytest.approx(1 / (top["legs"][0]["fair_prob"] * top["legs"][1]["fair_prob"]))
    used = [leg["bet_key"] for p in pairs for leg in p["legs"]]
    assert len(used) == len(set(used))                                  # each leg in one pair at most
    assert pickalt.break_even_payout(0.8, 0.8) == pytest.approx(1.5625)


def test_board_alt_view_counts_and_carries_the_pairs():
    rows, alt = board_rows()
    view = pickemboard.alt_view(rows, alt, [], NOW, None)
    assert view["counts"] == {"goblins": 2, "demons": 2, "priced": 4}
    assert view["pairs"] and view["min_books"] == pickalt.MIN_BOOKS
    assert pickemboard.alt_view(rows, [], [], NOW, None)["legs"] == []
