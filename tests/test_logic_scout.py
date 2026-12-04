"""Logic Scout: contradictions between linked Kalshi markets, after fees; the sweep and its tally."""

from datetime import timedelta

import pytest

from advantagelab import config, logicwatch, oddsmath, pipeline, scoreboard
from advantagelab.ledger import Ledger, LedgerError, MemoryBackend
from advantagelab.scouts import ScoutInput, logic, run_all
from advantagelab.timeutil import iso
from tests.oddsrows import NOW

CLOSE = iso(NOW + timedelta(hours=10))
EV = "KXNBATOTAL-26DEC05WASMIA"


def k(series, ticker, title, yes_bid, yes_ask, strike=None, event=EV, size=500, sport="basketball_nba"):
    return {"ts": iso(NOW), "series": series, "sport": sport, "event_ticker": event, "market_ticker": ticker,
            "title": title, "strike_type": "greater" if strike is not None else None, "floor_strike": strike,
            "status": "active", "yes_bid": yes_bid, "yes_ask": yes_ask, "no_bid": round(1 - yes_ask, 2),
            "no_ask": round(1 - yes_bid, 2), "yes_bid_size": size, "yes_ask_size": size, "close_time": CLOSE}


def fee(p):
    return oddsmath.kalshi_fee(100, p) / 100


def totals(hi_bid=0.28):
    """Over 210.5 asks 30 cents. Over 215.5 bids `hi_bid`: above 30 cents is a contradiction."""
    return [k("KXNBATOTAL", f"{EV}-210", "Over 210.5", 0.28, 0.30, 210.5),
            k("KXNBATOTAL", f"{EV}-215", "Over 215.5", hi_bid, hi_bid + 0.02, 215.5)]


def test_consistent_ladder_has_no_finding_but_a_tightest_gap():
    out = logic.check(totals())
    s = out["stats"]["ladder"]
    assert (s["pairs"], s["crossed"], s["arbs"]) == (1, 0, 0) and not out["findings"]
    assert s["tightest"]["margin"] == pytest.approx(0.30 + fee(0.30) + 0.72 + fee(0.72) - 1)


def test_crossed_ladder_is_an_arbitrage_after_fees():
    out = logic.check(totals(hi_bid=0.40))
    (f,) = out["findings"]
    assert [(l.title, l.contract, l.price) for l in f.legs] == [("Over 210.5", "yes", 0.30), ("Over 215.5", "no", 0.60)]
    assert fee(0.30) == pytest.approx(0.0147) and fee(0.60) == pytest.approx(0.0168)     # 0.07 x P x (1-P), rounded up
    assert f.cost == pytest.approx(0.9315) and f.profit == pytest.approx(0.0685) and f.contracts == 500


def test_a_one_cent_crossing_does_not_cover_the_fees():
    out = logic.check(totals(hi_bid=0.31))
    s = out["stats"]["ladder"]
    assert (s["crossed"], s["arbs"]) == (1, 0) and not out["findings"]


def test_player_props_ladders_are_per_player():
    ev = "KXNBAPTS-26DEC05BOSDET"
    rows = [k("KXNBAPTS", f"{ev}-DETPREED7-5", "Paul Reed: 5+ points", 0.79, 0.86, 4.5, event=ev),
            k("KXNBAPTS", f"{ev}-DETPREED7-10", "Paul Reed: 10+ points", 0.40, 0.45, 9.5, event=ev),
            k("KXNBAPTS", f"{ev}-BOSJBROWN7-25", "Jaylen Brown: 25+ points", 0.90, 0.92, 24.5, event=ev)]
    assert logic.check(rows)["stats"]["ladder"]["pairs"] == 1        # Brown's 25+ is never compared with Reed's


def test_game_versus_spread_and_the_two_teams():
    g = "KXNBAGAME-26DEC05WASMIA"
    rows = [k("KXNBAGAME", f"{g}-MIA", "Miami wins", 0.48, 0.50, event=g),
            k("KXNBAGAME", f"{g}-WAS", "Washington wins", 0.44, 0.45, event=g),
            k("KXNBASPREAD", "KXNBASPREAD-26DEC05WASMIA-MIA3", "Miami wins by over 3.5", 0.56, 0.58, 3.5,
              event="KXNBASPREAD-26DEC05WASMIA")]
    out = logic.check(rows)
    assert out["stats"]["game_spread"]["arbs"] == 1 and out["stats"]["pair"]["pairs"] == 2
    gs = next(f for f in out["findings"] if f.check == "game_spread")
    assert [l.title for l in gs.legs] == ["Miami wins", "Miami wins by over 3.5"]
    pair = next(f for f in out["findings"] if f.check == "pair")      # YES + YES = 95 cents + fees < $1
    assert pair.cost == pytest.approx(0.50 + fee(0.50) + 0.45 + fee(0.45))


def test_no_pair_check_when_a_tie_is_possible():
    g = "KXNFLGAME-26DEC06JACKC"
    rows = [k("KXNFLGAME", f"{g}-KC", "Kansas City wins", 0.40, 0.42, event=g, sport="americanfootball_nfl"),
            k("KXNFLGAME", f"{g}-JAC", "Jacksonville wins", 0.40, 0.42, event=g, sport="americanfootball_nfl")]
    assert logic.check(rows)["stats"]["pair"]["pairs"] == 0


def test_fan_out_reports_the_logic_scout():
    _cands, rep = run_all(ScoutInput(now=NOW, odds_rows=[], kalshi_rows=totals(hi_bid=0.40)))
    assert rep["logic"]["candidates"] == 0 and rep["logic"]["stats"]["ladder"]["arbs"] == 1
    assert rep["logic"]["findings"][0]["key"] and isinstance(rep["logic"]["findings"][0], dict)


def test_record_logs_each_arbitrage_once_and_keeps_a_tally():
    led = Ledger(MemoryBackend())
    first = logicwatch.record(logic.check(totals(hi_bid=0.40)), "sweep", NOW, led)
    assert first["arbs"] == 1 and len(first["logged"]) == 1 and led.arbs()[0]["body"]["profit"] == pytest.approx(0.0685)
    second = logicwatch.record(logic.check(totals(hi_bid=0.40)), "sweep", NOW + timedelta(minutes=30), led)
    assert second["logged"] == [] and len(led.arbs()) == 1 and led.verify()["ok"]
    logicwatch.record(logic.check(totals()), "pick pull", NOW + timedelta(hours=1), led)
    doc = logicwatch.load()
    assert doc["runs"] == 3 and doc["by_source"] == {"sweep": 2, "pick pull": 1}
    assert doc["pairs"]["ladder"] == 3 and doc["arbs"]["ladder"] == 2 and doc["tightest"]["ladder"]["margin"] < 0
    with pytest.raises(LedgerError):
        led.append_arb({**led.arbs()[0]["body"], "key": "other"}, NOW + timedelta(hours=11))   # markets closed


class FakeKalshi:
    def __init__(self):
        self.asked = []

    def open_markets(self, series):
        self.asked.append(series)
        raw = {"KXNBATOTAL": [{"ticker": f"{EV}-210", "event_ticker": EV, "title": "Over 210.5", "strike_type": "greater",
                               "floor_strike": 210.5, "status": "active", "yes_bid_dollars": "0.28",
                               "yes_ask_dollars": "0.30", "no_ask_dollars": "0.72", "close_time": CLOSE}]}
        return raw.get(series, [])


def test_sweep_runs_on_a_timer_and_never_raises(monkeypatch):
    state, fake = {}, FakeKalshi()
    out = logicwatch.sweep_safely(state, NOW, fake)
    assert out["markets"] == 1 and len(fake.asked) == len(config.LOGIC_SERIES) and "KXNBAPTS" in fake.asked
    assert logicwatch.sweep_safely(state, NOW + timedelta(minutes=10), fake) is None
    monkeypatch.setattr(FakeKalshi, "open_markets", lambda self, s: (_ for _ in ()).throw(RuntimeError("down")))
    assert "error" in logicwatch.sweep_safely(state, NOW + timedelta(minutes=31), fake)


def test_pipeline_records_the_logic_checks():
    led = Ledger(MemoryBackend())
    rep = pipeline.process_pull([], NOW, "basketball_nba", ledger=led, kalshi_rows=totals(hi_bid=0.40))
    assert rep["scouts"]["logic"]["recorded"]["arbs"] == 1 and len(led.arbs()) == 1


def test_scoreboard_shows_the_latest_sweep_and_logged_contradictions():
    led = Ledger(MemoryBackend())
    assert scoreboard.logic_view(None, led.entries()) is None
    logicwatch.record(logic.check(totals(hi_bid=0.40)), "sweep", NOW, led)
    logicwatch.record(logic.check(totals()[:1]), "pick pull", NOW + timedelta(minutes=5), led)   # smaller run
    v = scoreboard.logic_view(logicwatch.load(), led.entries())
    assert v["runs"] == 2 and v["found"] == 1 and v["last"]["source"] == "sweep" and v["last"]["pairs"] == 1
    assert v["closest"]["margin"] < 0 and v["closest"]["sport"] == "basketball_nba"
    (arb,) = v["logged"]
    assert arb["profit"] == pytest.approx(0.0685) and [l["contract"] for l in arb["legs"]] == ["yes", "no"]
    full = scoreboard.view(led.entries(), None, [], [], NOW, logicwatch.load())
    assert full["logic"]["found"] == 1 and full["ledger"]["ok"] and full["ledger"]["picks"] == 0
