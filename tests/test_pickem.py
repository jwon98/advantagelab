"""Pick'em Scout (PrizePicks 2-pick entries): the payout math, pricing PrizePicks lines from the sportsbooks
(PrizePicks never in the consensus), whole-number lines, the guardrails, pairing across games, the ledger,
grading from Kalshi's settled stats by PrizePicks' rules, the feed, mock entries, settings and the Scoreboard.
Synthetic prices around known normal curves, so the fair chances can be checked against the truth."""

import math
from datetime import datetime, timedelta, timezone
from statistics import NormalDist

import pytest

from advantagelab import ask, config, feed, mockbets, pickem, props, quotes, scoreboard, users
from advantagelab.candidates import bet_key
from advantagelab.ledger import Ledger, LedgerError, MemoryBackend
from advantagelab.sources import kalshi as kalshi_src
from advantagelab.timeutil import iso

N = NormalDist()
NBA = "basketball_nba"
BOOKS = ["pinnacle", "draftkings", "fanduel", "betmgm", "espnbet"]
START_A = datetime(2026, 12, 6, 0, 40, tzinfo=timezone.utc)      # 7:40 pm ET Dec 5
START_B = datetime(2026, 12, 6, 3, 10, tzinfo=timezone.utc)      # 10:10 pm ET Dec 5
NOW = START_A - timedelta(hours=3)
GAMES = {
    "ev-a": {"home": "Detroit Pistons", "away": "Boston Celtics", "start": START_A, "code": "26DEC05BOSDET"},
    "ev-b": {"home": "Portland Trail Blazers", "away": "Memphis Grizzlies", "start": START_B, "code": "26DEC05MEMPOR"},
}
# player → (game, center, width, the books' main line, PrizePicks' line)
PLAYERS = {
    "Jayson Tatum": ("ev-a", 25.0, 7.0, 25.5, 22.5),       # PrizePicks lags the books by 3: Over is ~64%
    "Jalen Duren": ("ev-a", 14.0, 5.0, 14.5, 14.5),        # same line as the books: Over is ~46%
    "Ja Morant": ("ev-b", 20.0, 6.0, 20.5, 17.5),          # Over is ~66%
    "Deni Avdija": ("ev-b", 18.0, 6.0, 18.5, 18.5),        # same line: Over is ~47%
}


def over_prob(line, mu, sd):
    return 1 - N.cdf((line - mu) / sd)


def base(game_id, player, book, ts=NOW, market="player_points"):
    g = GAMES[game_id]
    return {"ts": iso(ts), "source": "odds_api", "pull": "props_pick", "sport": NBA, "event_id": game_id,
            "commence_time": iso(g["start"]), "home_team": g["home"], "away_team": g["away"], "book": book,
            "market": market, "player": player, "book_last_update": iso(ts), "market_last_update": iso(ts)}


def pair(game_id, player, book, line, mu, sd, ts=NOW, vig=1.045):
    p = over_prob(line, mu, sd)
    b = {**base(game_id, player, book, ts), "point": line}
    return [{**b, "side": "Over", "price_decimal": 1 / (p * vig), "price_american": 0},
            {**b, "side": "Under", "price_decimal": 1 / ((1 - p) * vig), "price_american": 0}]


def pp_pair(game_id, player, line, ts=NOW, price=1.73):
    """PrizePicks' rows: the Odds API gives every pick the same placeholder price."""
    b = {**base(game_id, player, "prizepicks", ts), "point": line}
    return [{**b, "side": side, "price_decimal": price, "price_american": -137} for side in ("Over", "Under")]


def kalshi_listing(game_id, player):
    return {**base(game_id, player, "kalshi"), "side": "Over", "point": 24.5, "price_decimal": 2.0,
            "price_american": 100, "source": "kalshi", "pull": "kalshi"}


def all_rows(ts=NOW, pp_lines=None, listed=True):
    rows = []
    for name, (g, mu, sd, main, pp) in PLAYERS.items():
        for b in BOOKS:
            rows += pair(g, name, b, main, mu, sd, ts)
        for line in (main - 4, main - 2, main, main + 2, main + 4):      # Bovada's ladder of lines
            rows += pair(g, name, "bovada", line, mu, sd, ts)
        rows += pp_pair(g, name, (pp_lines or {}).get(name, pp), ts)
        if listed:
            rows.append(kalshi_listing(g, name))
    return rows


def alt_rows(ts=NOW):
    """The alternate-market pull: each book's one-sided Over ladder (same 4.5% cut) and a PrizePicks goblin (3
    under its standard line) and demon (3 over) per player."""
    rows = []
    for name, (g, mu, sd, main, pp) in PLAYERS.items():
        for bk in BOOKS[1:]:
            for line in (main - 6, main - 3, main + 3, main + 6):
                rows.append({**base(g, name, bk, ts, "player_points_alternate"), "point": line, "side": "Over",
                             "price_decimal": 1 / (over_prob(line, mu, sd) * 1.045), "price_american": 0})
        for line, price in ((pp - 3, 1.73), (pp + 3, 2.0)):
            rows.append({**base(g, name, "prizepicks", ts, "player_points_alternate"), "point": line, "side": "Over",
                         "price_decimal": price, "price_american": 0})
    return rows


def test_goblins_priced_from_the_books_ladders_land_near_the_truth():
    from advantagelab import pickalt

    legs = {(leg["player"], leg["kind"]): leg for leg in pickalt.legs(all_rows(), alt_rows(), NOW)}
    assert len(legs) == 8
    for name, (_g, mu, sd, _main, pp) in PLAYERS.items():
        gob, dem = legs[(name, "goblin")], legs[(name, "demon")]
        assert gob["point"] == pp - 3 and dem["point"] == pp + 3
        assert gob["fair_prob"] == pytest.approx(over_prob(pp - 3, mu, sd), abs=0.02)
        assert dem["fair_prob"] == pytest.approx(over_prob(pp + 3, mu, sd), abs=0.02)


def key(name, side="Over", line=None):
    g, _mu, _sd, _main, pp = PLAYERS[name]
    return bet_key(g, "player_points", side, pp if line is None else line, name)


def legs_by_key(rows=None, now=NOW):
    rows = rows or all_rows()
    return {leg["bet_key"]: leg for leg in pickem.legs(rows, now, pickem.kalshi_listed(rows))}


# --- the math -------------------------------------------------------------------------------------------------

def test_power_and_flex_math():
    assert pickem.power_ev(0.6, 0.6) == pytest.approx(0.08)
    assert pickem.power_ev(0.5, 0.5) == pytest.approx(-0.25)                   # picking at random
    assert pickem.power_break_even() == pytest.approx(math.sqrt(1 / 3))         # 57.7%
    assert pickem.power_ev(pickem.power_break_even(), pickem.power_break_even()) == pytest.approx(0, abs=1e-12)
    # Flex: 2x both, 0.5x one → p^2 + p - 1 = 0 → 61.8%
    assert pickem.flex_break_even() == pytest.approx((math.sqrt(5) - 1) / 2)
    assert pickem.flex_ev(0.6, 0.6) == pytest.approx(2 * 0.36 + 0.5 * 0.48 - 1)
    # Power beats Flex whenever both legs are over 50%, and Flex loses less below it
    assert pickem.power_ev(0.55, 0.6) > pickem.flex_ev(0.55, 0.6)
    assert pickem.power_ev(0.45, 0.45) < pickem.flex_ev(0.45, 0.45)


# --- pricing PrizePicks lines -------------------------------------------------------------------------------

def test_prizepicks_is_never_in_the_consensus_and_its_price_is_ignored():
    assert "prizepicks" in props.NOT_IN_CONSENSUS
    a = legs_by_key()
    rows = [r if r["book"] != "prizepicks" else {**r, "price_decimal": 9.0} for r in all_rows()]
    b = legs_by_key(rows)
    assert a.keys() == b.keys()
    for k in a:
        assert a[k]["fair_prob"] == pytest.approx(b[k]["fair_prob"])
        assert "prizepicks" not in a[k]["books"]


def test_legs_are_priced_from_the_books():
    legs = legs_by_key()
    tatum = legs[key("Jayson Tatum")]
    assert tatum["fair_prob"] == pytest.approx(over_prob(22.5, 25, 7), abs=0.01)      # the model (no book prices 22.5)
    assert tatum["fair_source"] == "model" and tatum["pick"] == "Jayson Tatum over 22.5 points"
    duren = legs[key("Jalen Duren")]
    assert duren["fair_source"] == "consensus"                                          # 6 books price 14.5 exactly
    assert duren["fair_prob"] == pytest.approx(over_prob(14.5, 14, 5), abs=0.002)
    under = legs[key("Jalen Duren", "Under")]
    assert under["fair_prob"] == pytest.approx(1 - duren["fair_prob"])
    assert all(leg["gradeable"] for leg in legs.values())


def test_an_over_only_line_in_the_standard_market_is_a_goblin_not_a_pick():
    """Dec 9: the Odds API listed Justin Jefferson over 56.5 (Over only) next to his standard 81.5 (both sides).
    The 56.5 is a goblin with a lower payout. Priced as a standard pick it made a fake +$16 per $100 pair."""
    from advantagelab import pickalt

    g, _mu, _sd, _main, pp = PLAYERS["Jayson Tatum"]
    goblin = {**base(g, "Jayson Tatum", "prizepicks"), "point": pp - 2, "side": "Over",
              "price_decimal": 1.73, "price_american": -137}
    rows = all_rows() + [goblin]
    legs = legs_by_key(rows)
    assert key("Jayson Tatum", line=pp - 2) not in legs
    assert key("Jayson Tatum") in legs and key("Jayson Tatum", "Under") in legs
    assert pickem.two_sided(rows) >= {(g, "player_points", "Jayson Tatum", pp)}
    assert (g, "player_points", "Jayson Tatum", pp - 2) not in pickem.two_sided(rows)
    # the goblins section still measures its goblins and demons from the two-sided standard line
    for leg in pickalt.legs(rows, alt_rows(), NOW):
        if leg["player"] == "Jayson Tatum":
            assert leg["standard_point"] == pp


def test_whole_number_line_counts_a_tie_as_half_a_win():
    rows = all_rows(pp_lines={"Jalen Duren": 14.0})
    leg = legs_by_key(rows)[key("Jalen Duren", line=14.0)]
    # the model's chance at the whole number: P(win) + P(tie) / 2 for a discrete stat
    assert leg["fair_source"] == "model" and "whole-number line" in leg["fair_note"]
    assert leg["fair_prob"] == pytest.approx(over_prob(14.0, 14, 5), abs=0.01)


def test_unlisted_players_are_not_gradeable():
    rows = [r for r in all_rows() if not (r["book"] == "kalshi" and r["player"] == "Ja Morant")]
    legs = pickem.legs(rows, NOW, pickem.kalshi_listed(rows))
    assert not next(leg for leg in legs if leg["player"] == "Ja Morant")["gradeable"]
    assert "gradeable" in pickem.leg_rules(next(leg for leg in legs if leg["player"] == "Ja Morant"), NOW)


def test_leg_rules():
    leg = legs_by_key()[key("Jayson Tatum")]
    assert pickem.leg_rules(leg, NOW) == []
    assert "min_leg" in pickem.leg_rules({**leg, "fair_prob": 0.5}, NOW)
    assert "max_leg" in pickem.leg_rules({**leg, "fair_prob": 0.8}, NOW)
    assert "enough_books" in pickem.leg_rules({**leg, "books": ["pinnacle", "fanduel"]}, NOW)
    assert "fresh_line" in pickem.leg_rules(leg, NOW + timedelta(minutes=61))
    assert "lead_time" in pickem.leg_rules(leg, START_A - timedelta(minutes=20))
    assert "already_used" in pickem.leg_rules(leg, NOW, {leg["bet_key"]})


# --- pairing --------------------------------------------------------------------------------------------------

def test_pairs_only_across_games_and_never_reuse_a_player():
    legs = list(legs_by_key().values())
    pairs = pickem.pair_up(legs)
    for e in pairs:
        a, b = e["legs"]
        assert a["event_id"] != b["event_id"] and a["player"] != b["player"]
    players = [leg["player"] for e in pairs for leg in e["legs"]]
    assert len(players) == len(set(players))
    best = pairs[0]
    assert {leg["player"] for leg in best["legs"]} == {"Jayson Tatum", "Ja Morant"}
    p1, p2 = (leg["fair_prob"] for leg in best["legs"])
    assert best["hit_prob"] == pytest.approx(p1 * p2)
    assert best["ev_per_100"] == pytest.approx(100 * (3 * p1 * p2 - 1))
    assert best["commence_time"] == iso(START_A) and best["last_start"] == iso(START_B)


def test_one_game_gives_no_pairs():
    legs = [leg for leg in legs_by_key().values() if leg["event_id"] == "ev-a"]
    assert pickem.pair_up(legs) == []


def test_a_lone_game_pairs_players_from_opposite_teams(monkeypatch):
    """A one-game slate (Thursday night NFL): the tab pairs opposite teams' players, marked same_game."""
    from advantagelab import pickalt, pickemboard

    legs = [leg for leg in legs_by_key().values() if leg["event_id"] == "ev-a"]
    names = sorted({leg["player"] for leg in legs})
    assert len(names) >= 2
    team_of = {n: (legs[0]["home_team"] if i % 2 == 0 else legs[0]["away_team"]) for i, n in enumerate(names)}
    monkeypatch.setattr(pickemboard, "player_team", lambda leg, doc: team_of.get(leg["player"]))
    every, by_sport = pickemboard.board_pairs(legs, None, 40)
    sport = legs[0]["sport"]
    assert every == by_sport[sport] and every
    for e in every:
        a, b = e["legs"]
        assert e["same_game"] and team_of[a["player"]] != team_of[b["player"]]
    # unknown teams: no pairs, never a guess
    monkeypatch.setattr(pickemboard, "player_team", lambda leg, doc: None)
    assert pickemboard.board_pairs(legs, None, 40) == ([], {sport: []})
    # goblins and demons in one game pair the same way, only when a team function is given
    alt = [leg for leg in pickalt.legs(all_rows(), alt_rows(), NOW) if leg["event_id"] == "ev-a"]
    assert pickalt.pairs(alt, legs, 8) == []
    same = pickalt.pairs(alt, legs, 8, team=lambda leg: team_of.get(leg["player"]))
    assert same and all(p["same_game"] and team_of[p["legs"][0]["player"]] != team_of[p["legs"][1]["player"]] for p in same)


def test_board_sends_pairs_for_each_sport():
    from advantagelab import pickemboard

    book = quotes.QuoteBook(all_rows(), NOW)
    b = pickemboard.board(book, [], SETTINGS, NOW, {})
    assert set(b["pairs_by_sport"]) == {leg["sport"] for leg in b["legs"]}
    assert all(not p["same_game"] for p in b["pairs"])                 # two games: pairs across games only


def test_scout_logs_only_good_entries_and_reports_a_tally():
    rows = all_rows()
    rep = pickem.scout(rows, NOW, set(), pickem.kalshi_listed(rows))
    (e,) = rep["entries"]
    assert {leg["player"] for leg in e["legs"]} == {"Jayson Tatum", "Ja Morant"}
    assert e["ev_per_100"] > 100 * config.PICKEM_MIN_EV and e["stake"] > 0
    assert e["stake"] <= config.PAPER_BANKROLL * config.STAKE_CAP
    assert rep["rejections"]["min_leg"] >= 6                        # the even lines and every Under below 55%
    t = rep["tally"]
    assert t["legs"] == 8 and t["over_break_even"] == 2 and t["near_even"] >= 4
    assert t["best"]["pick"] == "Ja Morant over 17.5 points"

    # PrizePicks moved both lines to the books': nothing clears the bar
    even = all_rows(pp_lines={"Jayson Tatum": 25.5, "Ja Morant": 20.5})
    assert pickem.scout(even, NOW, set(), pickem.kalshi_listed(even))["entries"] == []


# --- the ledger -----------------------------------------------------------------------------------------------

def logged_entry(ledger):
    rows = all_rows()
    (e,) = pickem.scout(rows, NOW, set(), pickem.kalshi_listed(rows))["entries"]
    (done,), refused = pickem.log_entries([e], NOW, ledger)
    assert refused == []
    return e, done


def test_ledger_entries_refuse_late_duplicate_and_reused_legs():
    ledger = Ledger(MemoryBackend())
    e, done = logged_entry(ledger)
    assert ledger.pickem_entries()[0]["body"]["entry_key"] == e["entry_key"] and ledger.verify()["ok"]
    body = pickem.ledger_body(e, NOW)
    with pytest.raises(LedgerError, match="Already logged"):
        ledger.append_entry(body, NOW)
    other = {**body, "entry_key": "x"}
    with pytest.raises(LedgerError, match="already in a logged entry"):
        ledger.append_entry(other, NOW)
    with pytest.raises(LedgerError, match="started"):
        Ledger(MemoryBackend()).append_entry(body, START_A + timedelta(minutes=1))
    assert pickem.logged_leg_keys(ledger.entries()) == {leg["bet_key"] for leg in e["legs"]}
    # a second scout run skips legs already logged
    rows = all_rows()
    again = pickem.scout(rows, NOW, pickem.logged_leg_keys(ledger.entries()), pickem.kalshi_listed(rows))
    assert again["entries"] == [] and again["rejections"]["already_used"] == 2


# --- grading --------------------------------------------------------------------------------------------------

def test_stat_values_from_kalshi():
    assert pickem.stat_value({"expiration_value": "31"}) == ("value", 31.0)
    assert pickem.stat_value({"expiration_value": "60 rushing yards"}) == ("value", 60.0)
    assert pickem.stat_value({"expiration_value": "-2 rushing yards"}) == ("value", -2.0)
    assert pickem.stat_value({"expiration_value": "Confirmed DNP", "result": "scalar"}) == ("dnp", None)
    assert pickem.stat_value({"expiration_value": None}) == ("unknown", None)


def test_kalshi_rows_keep_the_settled_value():
    row = kalshi_src.market_row({"ticker": "T", "expiration_value": "31", "result": "yes"}, iso(NOW), NBA, "KXNBAPTS")
    assert row["expiration_value"] == "31"


def test_leg_and_entry_results_follow_prizepicks_rules():
    over = {"side": "Over", "point": 22.5}
    assert pickem.leg_result(over, "value", 23) == "win"
    assert pickem.leg_result(over, "value", 22) == "loss"
    assert pickem.leg_result({"side": "Under", "point": 14.0}, "value", 14) == "tie"
    assert pickem.leg_result(over, "dnp", None) == "dnp"
    assert pickem.leg_result(over, "unknown", None) is None
    assert pickem.entry_result(["win", "win"]) == ("win", 3.0)
    assert pickem.entry_result(["win", "loss"]) == ("loss", 0.0)
    assert pickem.entry_result(["loss", "dnp"]) == ("void", 1.0)           # a DNP refunds, even with a miss
    assert pickem.entry_result(["win", "tie"]) == ("partial", 1.5)
    assert pickem.entry_result(["loss", "tie"]) == ("loss", 0.0)
    assert pickem.entry_result(["tie", "tie"]) == ("void", 1.0)


def settled(name, game_id, value, n=25, series="KXNBAPTS", result=None):
    code = GAMES[game_id]["code"]
    if result is None:
        try:
            result = "yes" if float(value) > n - 0.5 else "no"
        except ValueError:
            result = "no"
    return {"sport": NBA, "series": series, "event_ticker": f"{series}-{code}",
            "market_ticker": f"{series}-{code}-X-{n}", "title": f"{name}: {n}+ points", "status": "finalized",
            "result": result, "expiration_value": value, "floor_strike": n - 0.5}


def test_settle_leg_matches_the_game_and_the_name():
    leg = legs_by_key()[key("Jayson Tatum")]
    index = pickem.settled_index([settled("Jayson Tatum", "ev-a", "27"), settled("Jayson Tatum", "ev-a", "31", 35),
                                  settled("Ja Morant", "ev-b", "12")])
    s = pickem.settle_leg(leg, index)
    assert s["result"] == "win" and s["value"] == 31 and s["kalshi_name"] == "Jayson Tatum"
    # Kalshi's spelling differs (accents, Jr.): still matched by code
    morant = legs_by_key()[key("Ja Morant")]
    assert pickem.settle_leg(morant, pickem.settled_index([settled("Ja Morant Jr.", "ev-b", "12")]))["result"] == "loss"
    # a "yes" rung's value is when it settled (mid-game): the final comes from a "no" rung
    assert s["value"] == 31
    # rungs that contradict each other, another game, or nothing settled: wait, never guess
    assert pickem.settle_leg(leg, pickem.settled_index([settled("Jayson Tatum", "ev-a", "31", 35),
                                                        settled("Jayson Tatum", "ev-a", "29", 40)]))["result"] is None
    assert pickem.settle_leg(leg, pickem.settled_index([settled("Jayson Tatum", "ev-a", "33", 35, result="yes"),
                                                        settled("Jayson Tatum", "ev-a", "31", 40)]))["result"] is None
    assert pickem.settle_leg(leg, pickem.settled_index([settled("Jayson Tatum", "ev-b", "31")]))["result"] is None
    assert pickem.settle_leg(leg, pickem.settled_index([]))["result"] is None


def test_spread_out_lets_games_take_turns():
    from advantagelab import pickemboard

    legs = ([{"event_id": "a", "fair_prob": 0.6 - i / 100, "bet_key": f"a{i}"} for i in range(10)]
            + [{"event_id": "b", "fair_prob": 0.555 - i / 100, "bet_key": f"b{i}"} for i in range(4)])
    legs.sort(key=lambda x: -x["fair_prob"])
    out = pickemboard.spread_out(legs, share=0.3, min_per_game=2)
    # a keeps 3 of its 10 (30%), b keeps 2 of its 4 (the minimum): they take turns, a first (it has the best line)
    assert [x["bet_key"] for x in out if x["top"]] == ["a0", "b0", "a1", "b1", "a2"]
    assert [x["fair_prob"] for x in out if not x["top"]] == sorted((x["fair_prob"] for x in out if not x["top"]), reverse=True)


def test_final_stat_reads_the_no_rungs_and_treats_yes_values_as_a_floor():
    rung = lambda n, v, res: {"status": "finalized", "result": res, "expiration_value": v, "floor_strike": n - 0.5}  # noqa: E731
    wemby = [rung(20, "24", "yes"), rung(25, "29", "yes"), rung(40, "40", "yes"), rung(45, "40", "no"), rung(50, "40", "no")]
    assert pickem.final_stat(wemby) == ("value", 40.0)
    floor = pickem.final_stat(wemby[:3])
    assert floor == ("at_least", 40.0)
    over, under = {"side": "Over", "point": 32.5}, {"side": "Under", "point": 32.5}
    assert pickem.leg_result(over, *floor) == "win" and pickem.leg_result(under, *floor) == "loss"
    assert pickem.leg_result({"side": "Over", "point": 44.5}, *floor) is None        # can't tell yet
    assert pickem.final_stat([rung(25, "Confirmed DNP", "no")]) == ("dnp", None)
    assert pickem.final_stat([]) == ("unknown", None)


def test_grade_all_end_to_end_with_closing_lines():
    ledger = Ledger(MemoryBackend())
    e, done = logged_entry(ledger)
    after = START_B + timedelta(hours=3)
    rows = [settled("Jayson Tatum", "ev-a", "27"), settled("Jayson Tatum", "ev-a", "27", 30), settled("Ja Morant", "ev-b", "18")]
    # closing pulls: PrizePicks moved Tatum up a point (toward the pick), the books moved toward Morant's Over too
    close = START_A - timedelta(minutes=15)
    closing = (pair("ev-a", "Jayson Tatum", "fanduel", 25.5, 26, 7, close) + pp_pair("ev-a", "Jayson Tatum", 23.5, close)
               + [r for b in BOOKS for r in pair("ev-a", "Jayson Tatum", b, 25.5, 26, 7, close)]
               + [r for line in (21.5, 23.5, 25.5, 27.5, 29.5) for r in pair("ev-a", "Jayson Tatum", "bovada", line, 26, 7, close)])

    def loader(leg, start, now):
        return [r for r in closing if r["player"] == leg["player"]]

    rep = pickem.grade_all(after, ledger, rows, loader)
    (g,) = rep["graded"]
    assert g["result"] == "win" and g["profit"] == pytest.approx(round(e["stake"] * 2, 2))
    grade = [x for x in ledger.entries() if x["kind"] == "grade"][0]["body"]
    assert grade["kind"] == "entry" and grade["pick_seq"] == done["seq"] and grade["multiple"] == 3.0
    tatum = next(x for x in grade["legs"] if x["pick"].startswith("Jayson"))
    assert tatum["value"] == 27 and tatum["result"] == "win"
    assert tatum["line_at_close"] == 23.5 and tatum["beat_close"] == 1
    assert tatum["fair_prob_at_close"] == pytest.approx(over_prob(22.5, 26, 7), abs=0.01)
    morant = next(x for x in grade["legs"] if x["pick"].startswith("Ja "))
    assert morant["fair_prob_at_close"] is None and grade["ev_at_close"] is None     # no closing pull for game B
    # graded once
    assert pickem.grade_all(after, ledger, rows, loader)["pending"] == 0


def test_grade_waits_then_voids():
    ledger = Ledger(MemoryBackend())
    logged_entry(ledger)
    after = START_B + timedelta(hours=3)
    rep = pickem.grade_all(after, ledger, [settled("Jayson Tatum", "ev-a", "27")], lambda *a: [])
    assert rep["waiting"] == 1 and rep["graded"] == []
    rep = pickem.grade_all(START_B + timedelta(hours=97), ledger, [], lambda *a: [])
    assert rep["voided"] and ledger.latest_grades()[1]["body"]["result"] == "void"


def test_dnp_refunds_the_entry():
    ledger = Ledger(MemoryBackend())
    logged_entry(ledger)
    rows = [settled("Jayson Tatum", "ev-a", "Confirmed DNP", result="scalar"), settled("Ja Morant", "ev-b", "9", result="no")]
    rep = pickem.grade_all(START_B + timedelta(hours=3), ledger, rows, lambda *a: [])
    assert rep["graded"][0]["result"] == "void" and rep["graded"][0]["profit"] == 0


# --- the quote book, the feed, Saved ----------------------------------------------------------------------------

SETTINGS = {"books": ["fanduel", "draftkings", "prizepicks"], "sports": [NBA], "markets": ["props"],
            "min_edge": 0.02, "show_best": True}


def test_prizepicks_is_never_quoted_as_a_single_bet():
    book = quotes.QuoteBook(all_rows(), NOW)
    assert book.quote(key("Jayson Tatum"), "prizepicks", NOW) is None
    assert book.best(key("Jayson Tatum"), None, NOW) is None or book.best(key("Jayson Tatum"), None, NOW)["venue"] != "prizepicks"
    assert len(book.pickem_legs(NOW)) == 8


def test_feed_shows_best_entries_only_to_prizepicks_users():
    book = quotes.QuoteBook(all_rows(), NOW)
    edges, best = feed.entry_cards(book, [], SETTINGS, NOW)
    assert edges == [] and best
    c = best[0]
    assert c["kind"] == "best" and c["market"] == "pickem" and c["venue"] == "prizepicks" and len(c["legs"]) == 2
    assert c["break_even"] == pytest.approx(math.sqrt(1 / 3)) and c["price_decimal"] == 3.0
    assert feed.entry_cards(book, [], {**SETTINGS, "books": ["fanduel"]}, NOW) == ([], [])
    assert feed.entry_cards(book, [], {**SETTINGS, "markets": ["h2h"]}, NOW) == ([], [])
    # PrizePicks has its own tab now: the feed never shows entries
    cards = feed.build(book, [], SETTINGS, NOW, set(), {}, [])
    assert not any(x["market"] == "pickem" for x in cards)


# --- the PrizePicks tab ---------------------------------------------------------------------------------------

def test_board_prices_every_line_once_and_pairs_across_games():
    from advantagelab import pickemboard

    book = quotes.QuoteBook(all_rows(), NOW)
    b = pickemboard.board(book, [], SETTINGS, NOW, {})
    keys = [(leg["event_id"], leg["player"], leg["point"]) for leg in b["legs"]]
    assert len(keys) == len(set(keys)) == len(PLAYERS)                 # one side per PrizePicks line
    assert all(leg["fair_prob"] >= 0.5 for leg in b["legs"])           # the side the books favor
    # mixed across games: each game's lines likeliest first, the games taking turns at the top of the list
    for ev in {leg["event_id"] for leg in b["legs"]}:
        top = [leg["fair_prob"] for leg in b["legs"] if leg["event_id"] == ev and leg["top"]]
        assert top == sorted(top, reverse=True)
    assert b["legs"][0]["event_id"] != b["legs"][1]["event_id"]
    assert {g["event_id"] for g in b["games"]} == {leg["event_id"] for leg in b["legs"]}
    assert all(p["card"]["id"] == p["id"] and p["card"]["legs"] for p in b["pairs"])      # saveable
    assert b["pairs"] and all(p["legs"][0]["event_id"] != p["legs"][1]["event_id"] for p in b["pairs"])
    p = b["pairs"][0]
    assert p["ev_per_100"] == pytest.approx(100 * (3 * p["legs"][0]["fair_prob"] * p["legs"][1]["fair_prob"] - 1))
    assert [x["ev_per_100"] for x in b["pairs"]] == sorted((x["ev_per_100"] for x in b["pairs"]), reverse=True)
    assert b["break_even"] == pytest.approx(math.sqrt(1 / 3)) and b["random_per_100"] == pytest.approx(-25)
    assert b["counts"]["lines"] == len(PLAYERS) and b["agent_entries"] == []
    # after both games start, the board is empty
    assert pickemboard.board(book, [], SETTINGS, START_B + timedelta(minutes=1), {})["legs"] == []


def test_board_shows_the_agents_entries():
    from advantagelab import pickemboard

    ledger = Ledger(MemoryBackend())
    _e, done = logged_entry(ledger)
    b = pickemboard.board(quotes.QuoteBook(all_rows(), NOW), ledger.entries(), SETTINGS, NOW, {})
    (c,) = b["agent_entries"]
    assert c["pick"]["seq"] == done["seq"] and not c["edge_gone"]


def test_board_says_when_the_next_lines_come():
    from advantagelab import pickemboard

    state = {"events": {NBA: {"games": [{"id": "g1", "commence_time": "2026-12-08T00:10:00Z"},     # 7:10 pm ET Dec 7
                                        {"id": "g2", "commence_time": "2026-12-08T03:10:00Z"}]}},
             "props": {"g1": {"early_at": "2026-12-07T16:00:00Z"}}, "credits": {"remaining": 300}}
    morning = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)          # 8 am ET: g2's morning pull is at 11 am
    n = pickemboard.next_lines(state, morning)
    assert n["at"] == "2026-12-07T16:00:00Z" and n["league"] == "NBA"
    late = datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc)
    assert pickemboard.next_lines(state, late)["at"] == "2026-12-07T23:00:00Z"   # due now: the next run pulls it
    low = {**state, "credits": {"remaining": config.PROPS_RESERVE - 1}}
    assert pickemboard.next_lines(low, morning)["paused"]


def test_feed_agent_entry_and_a_moved_line():
    ledger = Ledger(MemoryBackend())
    e, done = logged_entry(ledger)
    book = quotes.QuoteBook(all_rows(), NOW)
    edges, best = feed.entry_cards(book, ledger.entries(), SETTINGS, NOW)
    (c,) = edges
    assert c["id"] == f"entry-{done['seq']}" and not c["edge_gone"] and c["stake"] > 0 and c["pick"]["seq"] == done["seq"]
    assert all(leg["player"] not in {"Jayson Tatum", "Ja Morant"} for b in best for leg in b["legs"])
    # PrizePicks moved Tatum's line to 25.5
    moved = quotes.QuoteBook(all_rows(pp_lines={"Jayson Tatum": 25.5}), NOW)
    (c,) = feed.entry_cards(moved, ledger.entries(), SETTINGS, NOW)[0]
    assert c["edge_gone"] and "Jayson Tatum's line at PrizePicks is now 25.5" in c["edge_note"] and c["stake"] is None


def test_saved_entry_status_upcoming_and_final():
    book = quotes.QuoteBook(all_rows(), NOW)
    card = feed.entry_cards(book, [], SETTINGS, NOW)[1][0]
    swipe = users.record_swipe("u", card, "save", NOW, backend=users.MemoryBackend())
    (item,) = feed.saved_status([swipe], book, SETTINGS, NOW, {}, {})
    assert item["state"] == "upcoming" and item["now"]["ev_per_100"] == pytest.approx(card["ev_per_100"])
    players = [leg["player"] for leg in card["legs"]]
    settles = {f"t{i}": settled(p, PLAYERS[p][0], "40", n=10 + i) for i, p in enumerate(players)}
    (item,) = feed.saved_status([swipe], book, SETTINGS, START_B + timedelta(hours=3), {}, settles)
    assert item["state"] == "final" and item["result"] in ("win", "loss") and len(item["leg_results"]) == 2


# --- mock entries ---------------------------------------------------------------------------------------------

def test_mock_entry_place_and_refusals():
    backend = mockbets.MemoryBackend()
    book = quotes.QuoteBook(all_rows(), NOW)
    legs = book.pickem_legs(NOW)
    keys = [key("Jayson Tatum"), key("Ja Morant")]
    doc = mockbets.place_entry("u", keys, 10, NOW, legs, backend=backend)
    assert doc["kind"] == "entry" and doc["to_win"] == 20 and doc["price_decimal"] == 3.0
    assert doc["expected_profit"] == pytest.approx(10 * (3 * doc["fair_prob"] - 1), abs=0.01)
    # one game is fine when the players are opponents (PrizePicks needs two teams), refused when they're teammates
    team = {"Jayson Tatum": "Boston Celtics", "Jalen Duren": "Detroit Pistons", "Ja Morant": "Memphis Grizzlies",
            "Deni Avdija": "Portland Trail Blazers"}
    with_teams = [{**leg, "team": team[leg["player"]]} for leg in legs]
    same = mockbets.place_entry("u", [key("Jayson Tatum"), key("Jalen Duren", "Under")], 10, NOW, with_teams, backend=backend)
    assert same["same_game"] and same["payout"] == 3.0
    mates = [{**leg, "team": "Boston Celtics"} for leg in legs]
    with pytest.raises(mockbets.MockBetError, match="two teams"):
        mockbets.place_entry("u", [key("Jayson Tatum"), key("Jalen Duren", "Under")], 10, NOW, mates, backend=backend)
    with pytest.raises(mockbets.MockBetError, match="2 to 6"):
        mockbets.place_entry("u", [key("Jayson Tatum")], 10, NOW, legs, backend=backend)
    with pytest.raises(mockbets.MockBetError, match="now 25.5"):
        mockbets.place_entry("u", [key("Jayson Tatum", line=21.5), key("Ja Morant")], 10, NOW, legs,
                             {("ev-a", "player_points", "Jayson Tatum", "Over"): 25.5}, backend=backend)
    with pytest.raises(mockbets.MockBetError, match="started"):
        mockbets.place_entry("u", keys, 10, START_A + timedelta(minutes=1), legs, backend=backend)
    # cancel before the first game, as with any mock bet
    assert mockbets.cancel("u", doc["id"], NOW, backend)["status"] == "cancelled"


def test_lineups_of_three_or_more_and_goblins_with_the_payout_the_user_reads():
    from advantagelab import pickalt

    backend = mockbets.MemoryBackend()
    legs = quotes.QuoteBook(all_rows(), NOW).pickem_legs(NOW)
    three = [key("Jayson Tatum"), key("Ja Morant"), key("Deni Avdija", "Under")]
    doc = mockbets.place_entry("u", three, 10, NOW, legs, backend=backend)
    by = {leg["bet_key"]: leg for leg in legs}
    hit = math.prod(by[k]["fair_prob"] for k in three)
    assert doc["picks"] == 3 and doc["payout"] == 6.0 and doc["to_win"] == 50 and not doc["custom_payout"]
    assert doc["fair_prob"] == pytest.approx(hit)
    assert doc["expected_profit"] == pytest.approx(10 * (6 * hit - 1), abs=0.01)
    # a goblin in the lineup: the payout has to come from the app, and it's what the entry pays
    goblin = next(leg for leg in pickalt.legs(all_rows(), alt_rows(), NOW)
                  if leg["player"] == "Ja Morant" and leg["kind"] == "goblin")
    goblin = {**goblin, "gradeable": True}
    with pytest.raises(mockbets.MockBetError, match="payout PrizePicks shows"):
        mockbets.place_entry("u", [key("Jayson Tatum"), goblin["bet_key"]], 10, NOW, legs, backend=backend, alt_legs=[goblin])
    g = mockbets.place_entry("u", [key("Jayson Tatum"), goblin["bet_key"]], 10, NOW, legs, backend=backend,
                             alt_legs=[goblin], payout=2.25)
    assert g["custom_payout"] and g["payout"] == 2.25 and g["to_win"] == 12.5
    # the same player's standard line and goblin can't both go in
    with pytest.raises(mockbets.MockBetError, match="same player"):
        mockbets.place_entry("u", [key("Ja Morant"), goblin["bet_key"]], 10, NOW, legs, backend=backend,
                             alt_legs=[goblin], payout=2)
    with pytest.raises(mockbets.MockBetError, match="2 to 6"):
        mockbets.place_entry("u", [f"k{i}" for i in range(7)], 10, NOW, legs, backend=backend)


def test_bigger_lineups_drop_a_tie_or_a_missing_player_to_the_smaller_payout():
    assert pickem.entry_result(["win"] * 6) == ("win", 37.5)
    assert pickem.entry_result(["win", "win", "win"]) == ("win", 6.0)
    assert pickem.entry_result(["win", "win", "win", "tie"]) == ("partial", 6.0)       # paid as a 3-pick
    assert pickem.entry_result(["win", "dnp", "win"]) == ("partial", 3.0)              # paid as a 2-pick
    assert pickem.entry_result(["win", "dnp", "tie"]) == ("void", 1.0)                 # one pick left: refunded
    assert pickem.entry_result(["win", "loss", "dnp"]) == ("loss", 0.0)
    # with a goblin or demon, the smaller payout isn't published: refunded
    assert pickem.entry_result(["win", "win"], 1.8, custom=True) == ("win", 1.8)
    assert pickem.entry_result(["win", "tie", "win"], 4.5, custom=True) == ("void", 1.0)
    assert pickem.entry_result(["win", "loss"], 1.8, custom=True) == ("loss", 0.0)
    assert [pickem.power_payout(n) for n in range(2, 7)] == [3.0, 6.0, 10.0, 20.0, 37.5]


def test_mock_entries_settle_from_kalshi(monkeypatch):
    backend = mockbets.MemoryBackend()
    legs = quotes.QuoteBook(all_rows(), NOW).pickem_legs(NOW)
    doc = mockbets.place_entry("u", [key("Jayson Tatum"), key("Ja Morant")], 10, NOW, legs, backend=backend)
    rows = [settled("Jayson Tatum", "ev-a", "27"), settled("Jayson Tatum", "ev-a", "27", 30), settled("Ja Morant", "ev-b", "18")]
    monkeypatch.setattr(pickem, "load_settled", lambda legs_, now: rows)
    # the second game hasn't started: waiting
    rep = mockbets.grade_open(START_A + timedelta(hours=1), results={}, backend=backend, which="props")
    assert rep["waiting"] == 1 and backend.get(doc["id"])["status"] == "open"
    rep = mockbets.grade_open(START_B + timedelta(hours=3), results={}, backend=backend, which="props")
    got = backend.get(doc["id"])
    assert rep["settled"] == 1 and got["result"] == "win" and got["profit"] == 20.0
    summary = mockbets.summary(mockbets.list_for("u", backend))
    assert summary["wins"] == 1 and summary["profit"] == 20.0


# --- settings, Scoreboard, Ask -------------------------------------------------------------------------------

def test_settings_offer_prizepicks_and_switch_it_on_for_old_settings():
    backend = users.MemoryBackend()
    assert "prizepicks" in users.get_settings("new", backend)["books"]
    backend.put_settings("old", {"books": ["fanduel"]})                  # saved before PrizePicks existed
    assert users.get_settings("old", backend)["books"] == ["fanduel", "prizepicks"]
    users.update_settings("old", {"books": ["fanduel"]}, backend)        # then turned off on purpose
    assert users.get_settings("old", backend)["books"] == ["fanduel"]
    assert users.update_settings("x", {"books": ["prizepicks"]}, backend)["books"] == ["prizepicks"]
    with pytest.raises(users.SettingsError):
        users.update_settings("x", {"books": ["underdog"]}, backend)


def test_scoreboard_and_ask_show_entries():
    ledger = Ledger(MemoryBackend())
    logged_entry(ledger)
    pickem.grade_all(START_B + timedelta(hours=3), ledger,
                     [settled("Jayson Tatum", "ev-a", "20", result="no"), settled("Ja Morant", "ev-b", "18")], lambda *a: [])
    v = scoreboard.view(ledger.entries(), None, [], [], NOW, None, {"runs": 3, "legs": 24})["pickem"]
    assert v["entries"] == 1 and v["graded"] == 1 and v["losses"] == 1 and v["return_per_100"]["mean"] == -100
    assert v["legs"]["n"] == 2 and v["legs"]["hit_rate"] == 0.5 and v["random_per_100"] == pytest.approx(-25)
    assert v["tally"]["legs"] == 24
    rows = ask.pickem_rows(ledger.entries())
    assert rows[0]["result"] == "loss" and {rows[0]["leg1_result"], rows[0]["leg2_result"]} == {"win", "loss"}
    db = ask.AskDB({"entries": ledger.entries()})
    assert db.scalar("SELECT count(*) FROM pickem_entries WHERE result = 'loss'") == 1


def test_tally_accumulates(tmp_path):
    rows = all_rows()
    rep = pickem.scout(rows, NOW, set(), pickem.kalshi_listed(rows))
    pickem.record(rep, 1, NOW)
    doc = pickem.record(rep, 0, NOW + timedelta(hours=1))
    assert doc["runs"] == 2 and doc["legs"] == 16 and doc["entries"] == 1
    assert doc["best"]["pick"] == "Ja Morant over 17.5 points" and pickem.load()["runs"] == 2
