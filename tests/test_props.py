"""Player props: name matching, the props model, Kalshi prop rows, the Props Scout, the collector's prop pulls,
grading from Kalshi's settlement, mock bets, quotes and the feed. Synthetic prices around a known normal
curve (center 25, width 7), so the model's answers can be checked against the truth."""

from datetime import datetime, timedelta, timezone
from statistics import NormalDist

import pytest

from advantagelab import collector, config, feed, kalshi_venue, mockbets, props, quotes, referee, risk, users
from advantagelab.candidates import Candidate, bet_key, describe_bet
from advantagelab.ledger import Ledger, MemoryBackend
from advantagelab.scouts import props as props_scout
from advantagelab.timeutil import iso

N = NormalDist()
NBA = "basketball_nba"
EV = "ev-bos-det"
HOME, AWAY = "Detroit Pistons", "Boston Celtics"
START = datetime(2026, 12, 6, 0, 40, tzinfo=timezone.utc)      # 7:40 pm ET Dec 5
T_PICK = START - timedelta(hours=3)
T_CLOSE = START - timedelta(minutes=15)
CODE = "26DEC05BOSDET"
MU, SD = 25.0, 7.0
BOOKS = ["pinnacle", "draftkings", "fanduel", "betmgm", "espnbet"]
TATUM = "Jayson Tatum"


def over_prob(line, mu=MU, sd=SD):
    return 1 - N.cdf((line - mu) / sd)


def prop_pair(book, line, ts=T_PICK, player=TATUM, market="player_points", mu=MU, sd=SD, vig=1.045):
    p = over_prob(line, mu, sd)
    base = {"ts": iso(ts), "source": "odds_api", "pull": "props_pick", "sport": NBA, "event_id": EV,
            "commence_time": iso(START), "home_team": HOME, "away_team": AWAY, "book": book,
            "market": market, "point": line, "player": player, "book_last_update": iso(ts),
            "market_last_update": iso(ts)}
    return [{**base, "side": "Over", "price_decimal": 1 / (p * vig), "price_american": 0},
            {**base, "side": "Under", "price_decimal": 1 / ((1 - p) * vig), "price_american": 0}]


def book_rows(ts=T_PICK, ladder=True, **kw):
    rows = []
    for b in BOOKS:
        rows += prop_pair(b, 25.5, ts, **kw)
    if ladder:                                     # Bovada's ladder of lines
        for line in (21.5, 23.5, 25.5, 27.5, 29.5):
            rows += prop_pair("bovada", line, ts, **kw)
    return rows


def kalshi_row(n, yes_ask, no_ask, ts=T_PICK, name="Jayson Tatum", size=500, series="KXNBAPTS"):
    return {"ts": iso(ts), "source": "kalshi", "sport": NBA, "series": series, "event_ticker": f"{series}-{CODE}",
            "market_ticker": f"{series}-{CODE}-BOSJTATUM0-{n}", "title": f"{name}: {n}+ points",
            "strike_type": "greater", "floor_strike": n - 0.5, "status": "active",
            "yes_ask": yes_ask, "no_ask": no_ask, "yes_bid": yes_ask - 0.02, "no_bid": no_ask - 0.02,
            "yes_ask_size": size, "yes_bid_size": size}


# --- names ---------------------------------------------------------------------------------------------------

def test_names_match_by_code_and_never_guess():
    assert props.norm_name("Luka Dončić Jr.") == "luka doncic"
    assert props.match_name("Michael Porter Jr.", {"Michael Porter", "Jamal Murray"}) == "Michael Porter"
    assert props.match_name("Cam Johnson", {"Cameron Johnson", "Mikal Bridges"}) == "Cameron Johnson"
    # two candidates share the last name and initial: no guess
    assert props.match_name("J. Williams", {"Jalen Williams", "Jaylin Williams"}) is None
    assert props.match_name("Nobody Here", {"Jayson Tatum"}) is None


# --- the model -----------------------------------------------------------------------------------------------

def test_ladder_fit_recovers_the_width_and_center():
    fit = props.fits(book_rows())[(EV, "player_points", TATUM)]
    assert fit.sd == pytest.approx(SD, rel=0.03)
    assert fit.mu == pytest.approx(MU, abs=0.3)
    assert fit.books == tuple(sorted(BOOKS + ["bovada"])) and fit.main_line == 25.5
    assert "ladder of lines at bovada" in fit.sd_source
    assert (fit.lo, fit.hi) == (21.5, 29.5)


def test_without_a_ladder_the_width_is_borrowed_or_assumed():
    rows = book_rows() + [r for b in BOOKS for r in prop_pair(b, 18.5, player="Cade Cunningham", mu=18, sd=5)]
    fit = props.fits(rows)[(EV, "player_points", "Cade Cunningham")]
    assert "typical spread for points" in fit.sd_source and "scaled to this player's average" in fit.sd_source
    # the width per square root of the center comes from Tatum's ladder: about 7 / sqrt(25), so a smaller
    # center gets a relatively wider curve (counts spread like that), not 18.5 * 7 / 25
    assert fit.sd == pytest.approx(SD * (18.5 / MU) ** 0.5, rel=0.1)
    alone = props.fits(book_rows(ladder=False))[(EV, "player_points", TATUM)]
    assert alone.sd_source.startswith("assumed") and alone.sd == pytest.approx(25.5 * props.DEFAULT_RATIO["player_points"])


def test_fair_chances_exact_line_consensus_model_inside_and_nothing_far_outside():
    rows = book_rows()
    venue = [{"event_id": EV, "market": "player_points", "player": TATUM, "side": s, "point": x, "book": "kalshi"}
             for x in (24.5, 25.5, 29.5, 44.5) for s in ("Over", "Under")]
    fs = props.fairs(rows + venue)
    k = lambda x, s="Over": bet_key(EV, "player_points", s, x, TATUM)
    # 25.5: six books price it exactly → their no-vig average, which is the truth here
    assert fs[k(25.5)]["source"] == "consensus" and fs[k(25.5)]["fair"] == pytest.approx(over_prob(25.5))
    # 24.5: no book has it → model, close to the true curve
    assert fs[k(24.5)]["source"] == "model" and fs[k(24.5)]["fair"] == pytest.approx(over_prob(24.5), abs=0.01)
    assert fs[k(24.5, "Under")]["fair"] == pytest.approx(1 - fs[k(24.5)]["fair"])
    assert "only prices lines near the ones the books offer (21.5 to 29.5)" in fs[k(24.5)]["note"]
    # 44.5 is far outside the books' lines: no fair chance at all
    assert k(44.5) not in fs


def test_no_fair_chance_when_the_model_disagrees_with_a_book_on_the_exact_line():
    # Cade's width is borrowed. One book prices his 21.5 line at the truth for a much wider curve (sd 9):
    # the model (sd about 6) disagrees by more than MAX_DISAGREE there, so that line gets no fair chance.
    cade = "Cade Cunningham"
    rows = book_rows() + [r for b in BOOKS for r in prop_pair(b, 18.5, player=cade, mu=18, sd=5)]
    venue = [{"event_id": EV, "market": "player_points", "player": cade, "side": s, "point": x, "book": "kalshi"}
             for x in (19.5, 21.5) for s in ("Over", "Under")]
    k = lambda x: bet_key(EV, "player_points", "Over", x, cade)
    fit = props.fits(rows)[(EV, "player_points", cade)]
    far = over_prob(21.5, mu=18, sd=9)
    assert abs(props.model_over(fit, 21.5) - far) > props.MAX_DISAGREE
    fs = props.fairs(rows + prop_pair("bovada", 21.5, player=cade, mu=18, sd=9) + venue)
    assert k(21.5) not in fs
    # a line no book prices on its own is still priced by the model
    assert fs[k(19.5)]["source"] == "model"
    # and when the one book agrees with the model, the model's chance stands
    agree = prop_pair("bovada", 21.5, player=cade, mu=fit.mu, sd=fit.sd)
    assert props.fairs(rows + agree + venue)[k(21.5)]["source"] == "model"


# --- Kalshi prop rows ------------------------------------------------------------------------------------------

def test_kalshi_prop_rows_match_game_and_player_and_map_yes_no():
    krows = [kalshi_row(25, 0.50, 0.52), kalshi_row(30, 0.24, 0.78, name="Someone Else")]
    rows, rep = kalshi_venue.prop_rows(book_rows(), krows)
    assert rep == {"players": 2, "matched": 1, "unmatched": ["Someone Else (player_points)"]}
    over, under = sorted(rows, key=lambda r: r["side"])
    assert (over["side"], over["point"], over["player"], over["event_id"]) == ("Over", 24.5, TATUM, EV)
    assert over["venue_ref"]["contract"] == "yes" and under["venue_ref"]["contract"] == "no"
    assert over["venue_ref"]["kalshi_name"] == TATUM and over["book"] == "kalshi"
    assert over["price_decimal"] < 2.0      # 50 cents plus the fee pays less than even money


def test_prop_series_follow_the_configured_markets(monkeypatch):
    monkeypatch.setitem(config.PROP_MARKETS, NBA, ["player_points", "player_rebounds"])
    assert kalshi_venue.prop_series(NBA) == ["KXNBAPTS", "KXNBAREB"]


def test_describe_prop_bets_the_kalshi_way():
    assert describe_bet("player_points", "Over", 24.5, TATUM) == "Jayson Tatum 25+ points"
    assert describe_bet("player_points", "Under", 24.5, TATUM) == "Jayson Tatum under 25 points"
    assert describe_bet("player_rush_yds", "Over", 79.5, "Jahmyr Gibbs") == "Jahmyr Gibbs 80+ rushing yards"
    assert bet_key(EV, "player_points", "Over", 24.5, TATUM) == f"{EV}|player_points|{TATUM}|Over|24.5"
    assert bet_key(EV, "h2h", HOME, None) == f"{EV}|h2h|{HOME}|"


def test_candidate_refuses_unknown_markets():
    with pytest.raises(Exception):
        Candidate(candidate_id="x", scout="props", sport=NBA, event_id=EV, commence_time=iso(START), home_team=HOME,
                  away_team=AWAY, market="player_dunks", side="Over", point=1.5, bet="b", venue="kalshi",
                  price_decimal=2.0, price_american=100, priced_at=iso(T_PICK), fair_prob=0.5, implied_prob=0.5,
                  edge=0.0, ev_per_100=0.0, consensus_books=[])


# --- the scout and the Risk Manager ------------------------------------------------------------------------------

def scout_rows(yes23=0.58, yes30=0.30, size=500):
    # true chance of 23+ (Over 22.5) is about 0.64, of 30+ (Over 29.5) about 0.26
    krows = [kalshi_row(23, yes23, round(1 - yes23 + 0.02, 2), size=size),
             kalshi_row(30, yes30, round(1 - yes30 + 0.02, 2), size=size)]
    venue, _ = kalshi_venue.prop_rows(book_rows(), krows)
    return book_rows() + venue


def test_props_scout_finds_a_cheap_rung_and_skips_the_longshot_side():
    cands = {c.bet: c for c in props_scout.scout(scout_rows())}
    c = cands["Jayson Tatum 23+ points"]
    assert c.scout == "props" and c.venue == "kalshi" and c.player == TATUM and c.market == "player_points"
    assert c.fair_prob == pytest.approx(over_prob(22.5), abs=0.01) and 2 < c.ev_per_100 < 12
    assert c.venue_ref["fair_source"] == "model" and c.venue_ref["model_sd"] == pytest.approx(SD, rel=0.05)
    # the other side of each rung is cheap (under 50 cents): never bought, whatever the model says
    assert "Jayson Tatum under 23 points" not in cands and "Jayson Tatum 30+ points" not in cands
    assert all(c.venue_ref["ask"] >= config.MARKET_MIN_PRICE for c in cands.values())


def test_fairly_priced_rungs_give_no_candidates():
    assert props_scout.scout(scout_rows(yes23=0.64, yes30=0.26)) == []


def test_risk_keeps_one_rung_per_player_and_stat():
    rows = scout_rows()
    rows += kalshi_venue.prop_rows(book_rows(), [kalshi_row(22, 0.61, 0.41)])[0]   # 22+ at 61 cents: cheap too
    cands = props_scout.scout(rows)
    assert {"Jayson Tatum 22+ points", "Jayson Tatum 23+ points"} <= {c.bet for c in cands}
    rv = risk.review(cands, T_PICK)
    assert len(rv.picks) == 1
    assert ["one_per_ladder"] in [r["rules_failed"] for r in rv.rejections]
    thin = risk.review(props_scout.scout(scout_rows(size=20)), T_PICK)
    assert thin.picks == [] and all("liquidity" in r["rules_failed"] for r in thin.rejections)


# --- the collector -------------------------------------------------------------------------------------------

def games(start=START):
    return {NBA: [{"id": EV, "commence_time": iso(start)}], "americanfootball_nfl": []}


def test_prop_pick_pull_once_within_three_hours(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    monkeypatch.setattr(config, "PROPS_EARLY", "off")
    assert collector.plan_props(START - timedelta(hours=4), games(), {})[0] == []
    (pull,), _ = collector.plan_props(START - timedelta(minutes=170), games(), {})
    assert (pull["stage"], pull["event_id"], pull["cost"]) == ("pick", EV, len(collector._prop_markets(NBA, "pick")))
    done = {"props": {EV: {"start": iso(START), "pick_at": "x"}}}
    assert collector.plan_props(START - timedelta(minutes=100), games(), done)[0] == []


def test_prop_closing_pull_only_for_games_with_a_prop_pick(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    near = START - timedelta(minutes=15)
    no_pick = {"props": {EV: {"start": iso(START), "pick_at": "x"}}}
    assert collector.plan_props(near, games(), no_pick)[0] == []
    with_pick = {"props": {EV: {"start": iso(START), "pick_at": "x", "picks": 1}}}
    (pull,), _ = collector.plan_props(near, games(), with_pick)
    assert pull["stage"] == "closing"
    closed = {"props": {EV: {**with_pick["props"][EV], "close_at": "y"}}}
    assert collector.plan_props(near, games(), closed)[0] == []


def test_prop_budget_has_its_own_cap_and_reserve(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    now = START - timedelta(minutes=170)
    day = collector.et_day(now)
    capped = {"props_spent": {day: config.PROPS_DAILY_CAP}}
    pulls, skipped = collector.plan_props(now, games(), capped)
    assert pulls == [] and "props daily cap" in skipped[0]["why"]
    low = {"credits": {"remaining": config.PROPS_RESERVE + 1}}
    pulls, skipped = collector.plan_props(now, games(), low)
    assert pulls == [] and "props reserve" in skipped[0]["why"]
    # game-line spending doesn't count against props
    assert collector.plan_props(now, games(), {"spent": {day: 999}})[0]
    monkeypatch.setattr(config, "PROPS", "off")
    assert collector.plan_props(now, games(), {}) == ([], [])


def test_soon_event_keeps_today_and_tomorrow_only():
    now = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert collector.soon_event("KXNBAPTS-26DEC05BOSDET", now)
    assert collector.soon_event("KXNFLRSHYDS-26DEC06CINCLE", now)
    assert not collector.soon_event("KXNFLRSHYDS-26DEC08NYGNE", now)
    assert not collector.soon_event("nonsense", now)


class FakeAPI:
    def __init__(self, payload):
        self.payload, self.credits, self.calls = payload, {}, []

    def event_odds(self, sport, event_id, markets, bookmakers=None):
        self.calls.append((sport, event_id, tuple(markets)))
        self.credits = {"remaining": 400, "used": 100, "last": len(markets)}
        return self.payload


def odds_payload():
    """The Odds API's event-odds shape for book_rows()."""
    books = {}
    for r in book_rows():
        b = books.setdefault(r["book"], {"key": r["book"], "last_update": iso(T_PICK), "markets": {}})
        m = b["markets"].setdefault(r["market"], {"key": r["market"], "last_update": iso(T_PICK), "outcomes": []})
        m["outcomes"].append({"name": r["side"], "description": r["player"], "point": r["point"],
                              "price": round(r["price_decimal"], 3)})
    return {"id": EV, "sport_key": NBA, "commence_time": iso(START), "home_team": HOME, "away_team": AWAY,
            "bookmakers": [{**b, "markets": list(b["markets"].values())} for b in books.values()]}


def test_pull_props_saves_marks_and_runs_the_props_scout(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    ledger = Ledger()            # the default in-memory ledger the pipeline uses (fresh for each test)
    api = FakeAPI(odds_payload())
    state = {}
    now = T_PICK
    pulls, _ = collector.plan_props(now, games(), state)
    kalshi_open = [kalshi_row(23, 0.58, 0.44)]
    out = collector.pull_props(api, state, now, pulls, collector.Budget(), kalshi_open)
    done, scout, pk = out
    assert pk["stage"] == "pickem" and "error" not in pk["pickem"] and pk["pickem"]["logged"] == []
    assert done["done"] and done["players"] == 1 and done["credits_spent"] == len(collector._prop_markets(NBA, "pick"))
    assert state["props"][EV]["pick_at"] == iso(now) and state["props_spent"][collector.et_day(now)] == done["credits_spent"]
    assert "spent" not in state
    assert scout["stage"] == "scout" and scout["picks"]["matching"]["matched"] == 1
    assert [e["bet"] for e in scout["picks"]["logged"]] == ["Jayson Tatum 23+ points"]
    assert state["props"][EV]["picks"] == 1
    (entry,) = ledger.picks()
    assert entry["body"]["player"] == TATUM and entry["body"]["bet_key"].endswith("|Over|22.5")


def test_morning_prop_pull_is_display_only_and_leaves_room_for_the_pick_pull(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    monkeypatch.setattr(config, "PROPS_EARLY", "on")
    monkeypatch.setattr(config, "PROPS_EARLY_HOUR_ET", 11)
    nine_am = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)
    assert collector.plan_props(nine_am, games(), {})[0] == []                    # before 11 am ET
    eleven = datetime(2026, 12, 5, 16, 5, tzinfo=timezone.utc)
    (pull,), _ = collector.plan_props(eleven, games(), {})
    assert pull["stage"] == "early"
    # tomorrow's games wait for their own morning
    assert collector.plan_props(eleven, games(START + timedelta(days=1)), {})[0] == []
    # done once: nothing more until the pick pull 3 hours before the start
    state = {"props": {EV: {"start": iso(START), "early_at": iso(eleven)}}}
    assert collector.plan_props(eleven + timedelta(minutes=5), games(), state)[0] == []
    (pick,), _ = collector.plan_props(START - timedelta(minutes=170), games(), state)
    assert pick["stage"] == "pick"
    # the morning pull never takes credits today's pick pull still needs
    cost = len(collector._prop_markets(NBA, "pick"))
    tight = {"props_spent": {"2026-12-05": config.PROPS_DAILY_CAP - cost - 1}}
    pulls, skipped = collector.plan_props(eleven, games(), tight)
    assert pulls == [] and "too little" in skipped[0]["why"]

    # pulling it records early_at and runs no scout (the graded picks keep their timing)
    api = FakeAPI(odds_payload())
    st = {}
    out = collector.pull_props(api, st, eleven, [pull], collector.Budget(), [kalshi_row(23, 0.58, 0.44)])
    assert [o.get("stage") for o in out] == ["early"] and out[0]["done"]
    assert st["props"][EV]["early_at"] == iso(eleven) and "pick_at" not in st["props"][EV]


def test_evening_pull_brings_tomorrows_props_while_credits_last(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    monkeypatch.setattr(config, "PROPS_EARLY", "on")
    monkeypatch.setattr(config, "PROPS_NEXT_DAY", "on")
    monkeypatch.setattr(config, "PROPS_NEXT_HOUR_ET", 18)
    monkeypatch.setattr(config, "PROPS_NEXT_MIN_CREDITS", 150)
    tomorrow = games(START + timedelta(days=1))
    evening = datetime(2026, 12, 5, 23, 5, tzinfo=timezone.utc)                  # 6:05 pm ET
    assert collector.plan_props(evening - timedelta(hours=2), tomorrow, {"credits": {"remaining": 400}})[0] == []
    (pull,), _ = collector.plan_props(evening, tomorrow, {"credits": {"remaining": 400}})
    assert pull["stage"] == "early"                       # the same display-only pull: no scout runs on it
    # done tonight, so the morning doesn't buy it again
    state = {"credits": {"remaining": 400}, "props": {EV: {"start": iso(START + timedelta(days=1)), "early_at": iso(evening)}}}
    assert collector.plan_props(evening + timedelta(hours=17), tomorrow, state)[0] == []
    # only while credits are plentiful
    cost = len(collector._prop_markets(NBA, "early"))
    pulls, skipped = collector.plan_props(evening, tomorrow, {"credits": {"remaining": 150 + cost - 1}})
    assert pulls == [] and "tonight" in skipped[0]["why"]


# --- grading from Kalshi's settlement ----------------------------------------------------------------------------

def logged_prop_pick(ledger):
    (pick,) = risk.review(props_scout.scout(scout_rows()), T_PICK).picks
    return ledger.append_pick(pick, T_PICK)


def settled_row(result, ticker=f"KXNBAPTS-{CODE}-BOSJTATUM0-23"):
    return {"market_ticker": ticker, "status": "finalized", "result": result, "settlement_ts": "2026-12-06T04:00:00Z"}


def test_settle_prop_yes_no_void_and_sportsbook_side():
    kal = {"venue": "kalshi", "venue_ref": {"contract": "yes", "ticker": "T"}, "side": "Over"}
    assert referee.settle_prop(kal, settled_row("yes")) == "win"
    assert referee.settle_prop(kal, settled_row("no")) == "loss"
    assert referee.settle_prop({**kal, "venue_ref": {"contract": "no"}}, settled_row("no")) == "win"
    assert referee.settle_prop(kal, {"status": "finalized", "result": "void"}) == "void"
    assert referee.settle_prop(kal, None) is None
    book = {"venue": "fanduel", "side": "Under", "settle_ticker": "T"}
    assert referee.prop_ticker(book) == "T" and referee.settle_prop(book, settled_row("no")) == "win"


def test_prop_pick_graded_with_kalshi_close_and_sportsbook_close():
    ledger = Ledger(MemoryBackend())
    entry = logged_prop_pick(ledger)
    ticker = entry["body"]["venue_ref"]["ticker"]
    # by the close Kalshi moved to 63 cents and the books moved Tatum's center up to 26
    close_k = [kalshi_row(23, 0.63, 0.39, ts=T_CLOSE)]
    close_b = book_rows(ts=T_CLOSE, mu=26.0)

    rep = referee.run(START + timedelta(hours=4), ledger=ledger, which="props",
                      settlements={ticker: settled_row("yes")}, prop_prices=lambda p, s, n: (close_b, close_k))
    assert [(g["bet"], g["result"]) for g in rep["graded"]] == [("Jayson Tatum 23+ points", "win")]
    g = ledger.latest_grades()[entry["seq"]]["body"]
    assert g["outcome"] == 1 and g["home_score"] is None and g["kalshi_result"] == "yes"
    assert g["clv_price"] > 0               # bought at 58 cents, closed at 63
    assert g["fair_prob_at_close"] == pytest.approx(over_prob(22.5, mu=26.0), abs=0.01)
    assert g["clv_prob"] == pytest.approx(g["fair_prob_at_close"] * entry["body"]["price_decimal"] - 1)
    assert "sportsbooks' prop lines" in g["close"]["note"]


def test_prop_picks_wait_then_void_and_games_are_left_alone():
    ledger = Ledger(MemoryBackend())
    entry = logged_prop_pick(ledger)
    after = START + timedelta(hours=2)
    rep = referee.run(after, ledger=ledger, which="props", settlements={}, prop_prices=lambda *a: ([], []))
    assert rep["waiting"] == 1 and not rep["graded"]
    assert referee.run(after, ledger=ledger, which="games", results={})["pending"] == 0
    late = START + timedelta(hours=referee.VOID_AFTER_HOURS + 1)
    rep = referee.run(late, ledger=ledger, which="props", settlements={}, prop_prices=lambda *a: ([], []))
    assert rep["voided"] and ledger.latest_grades()[entry["seq"]]["body"]["result"] == "void"


def test_prop_mock_bets_settle_from_kalshi():
    backend = mockbets.MemoryBackend()
    q = quotes.QuoteBook(scout_rows(), T_PICK + timedelta(minutes=5))
    key = bet_key(EV, "player_points", "Over", 22.5, TATUM)
    quote = q.quote(key, "kalshi")
    assert quote["player"] == TATUM and quote["bet"] == "Jayson Tatum 23+ points"
    assert quote["fair_source"] == "model" and quote["ev_per_100"] > 0
    bet = mockbets.place("a@columbia.edu", quote, 10, quote["price_decimal"], T_PICK + timedelta(minutes=6), backend=backend)
    assert bet["player"] == TATUM
    rep = mockbets.grade_open(START + timedelta(hours=4), backend=backend, which="props",
                              settlements={quote["venue_ref"]["ticker"]: settled_row("no")})
    assert rep["settled"] == 1
    (b,) = backend.by_user("a@columbia.edu")
    assert b["result"] == "loss" and b["profit"] == -10.0
    # game-line grading leaves prop bets alone
    assert mockbets.grade_open(START + timedelta(hours=4), backend=backend, which="games", results={})["settled"] == 0


def test_sportsbook_prop_quote_carries_the_kalshi_ticker_to_settle_it():
    rows = scout_rows() + prop_pair("draftkings", 22.5)        # DraftKings also lists 22.5
    q = quotes.QuoteBook(rows, T_PICK).quote(bet_key(EV, "player_points", "Over", 22.5, TATUM), "draftkings")
    assert q["settle_ticker"] == f"KXNBAPTS-{CODE}-BOSJTATUM0-23"


def test_quotes_build_reads_the_newest_prop_pull_per_game():
    from advantagelab import snapshots

    snapshots.save("odds_api", NBA, f"props_pick_{EV}", T_PICK, {}, book_rows())
    snapshots.save("kalshi", NBA, "KXNBAPTS_open", T_PICK + timedelta(minutes=1), [], [kalshi_row(23, 0.58, 0.44)])
    book = quotes.build(T_PICK + timedelta(minutes=3))
    q = book.quote(bet_key(EV, "player_points", "Over", 22.5, TATUM), "kalshi")
    assert q and q["fair_prob"] == pytest.approx(over_prob(22.5), abs=0.01)


# --- settings and the feed ---------------------------------------------------------------------------------------

def test_props_switch_on_for_settings_saved_before_props_existed():
    backend = users.MemoryBackend()
    backend.put_settings("old@columbia.edu", {"markets": ["h2h", "totals"]})       # saved before props
    assert users.get_settings("old@columbia.edu", backend)["markets"] == ["h2h", "totals", "props"]
    users.update_settings("new@columbia.edu", {"markets": ["h2h"]}, backend)       # turned props off on purpose
    assert users.get_settings("new@columbia.edu", backend)["markets"] == ["h2h"]
    assert users.get_settings("fresh@columbia.edu", backend)["markets"] == users.MARKETS


def test_prop_pick_becomes_an_edge_card_under_the_props_switch():
    ledger = Ledger(MemoryBackend())
    logged_prop_pick(ledger)
    book = quotes.QuoteBook(scout_rows(), T_PICK + timedelta(minutes=5))
    settings = {**users.DEFAULT_SETTINGS, "min_edge": 0.0}
    (card,) = feed.edge_cards(book, ledger.picks(), settings, T_PICK + timedelta(minutes=6))
    assert card["tag"] == "Player prop" and card["player"] == TATUM and card["bet"] == "Jayson Tatum 23+ points"
    assert card["fair_note"] and "model" in card["fair_note"]
    assert feed.edge_cards(book, ledger.picks(), {**settings, "markets": ["h2h", "spreads", "totals"]},
                           T_PICK + timedelta(minutes=6)) == []
    # props best cards only under the props switch, one per player and stat, at the line most books offer
    no_props = {**settings, "markets": ["h2h", "spreads", "totals"]}
    assert all(not c["market"].startswith("player_") for c in feed.best_cards(book, no_props, T_PICK, set()))
    props_cards = [c for c in feed.best_cards(book, settings, T_PICK, set()) if c["market"].startswith("player_")]
    assert props_cards and len({(c["event_id"], c["market"], c["player"]) for c in props_cards}) == len(props_cards)
    assert all(c["ev_per_100"] is not None and c["kind"] == "best" for c in props_cards)


def test_alternate_markets_ride_on_the_morning_and_pick_pulls_only(monkeypatch):
    monkeypatch.setattr(config, "PROPS_ALT", "on")
    base, alt = config.PROP_MARKETS[NBA], config.PROP_ALT_MARKETS[NBA]
    assert collector._prop_markets(NBA, "pick") == base + alt
    assert collector._prop_markets(NBA, "early") == base + alt
    assert collector._prop_markets(NBA, "closing") == base                 # 3 credits, not 6
    nfl = "americanfootball_nfl"                                            # NFL goblins and demons too
    assert collector._prop_markets(nfl, "pick") == config.PROP_MARKETS[nfl] + config.PROP_ALT_MARKETS[nfl]
    assert collector._prop_markets(nfl, "closing") == config.PROP_MARKETS[nfl]
    monkeypatch.setattr(config, "PROPS_ALT", "off")
    assert collector._prop_markets(NBA, "pick") == base


def test_alternate_rows_are_saved_apart_from_the_props_file(monkeypatch):
    monkeypatch.setattr(config, "PROPS", "on")
    monkeypatch.setattr(config, "PROPS_ALT", "on")
    Ledger()
    payload = odds_payload()
    for b in payload["bookmakers"]:
        b["markets"].append({"key": "player_points_alternate", "last_update": iso(T_PICK),
                             "outcomes": [{"name": "Over", "description": TATUM, "point": 17.5, "price": 1.25}]})
    saved = []
    real_save = collector.snapshots.save
    monkeypatch.setattr(collector.snapshots, "save", lambda *a, **k: saved.append(a[2]) or real_save(*a, **k))
    pulls, _ = collector.plan_props(T_PICK, games(), {})
    out = collector.pull_props(FakeAPI(payload), {}, T_PICK, pulls, collector.Budget(), [kalshi_row(23, 0.58, 0.44)])
    assert out[0]["alt_rows"] == len(payload["bookmakers"])
    assert f"altprops_pick_{EV}" in saved and f"props_pick_{EV}" in saved
