"""The Forecaster: code facts, code checks on the model's numbers, the market's view, candidates, the ledger,
the Risk Manager's higher bar, grading against the market, and where it shows (feed, Ask, API)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import ask, config, feed, forecaster, llm, quotes, stats, users
from advantagelab.candidates import bet_key
from advantagelab.ledger import Ledger, LedgerError
from advantagelab.risk import review
from tests.oddsrows import AWAY, HOME, NOW, h2h, spread, total

START = NOW + timedelta(hours=8)          # Dec 5, 7 pm ET
NBA = "basketball_nba"


def g(day, home, away, hs, as_):
    return {"sport": NBA, "season": 2026, "game_date": day, "home_team": home, "away_team": away,
            "home_score": hs, "away_score": as_}


GAMES = [
    g("2026-11-20", HOME, "Boston Celtics", 110, 100), g("2026-11-24", HOME, "New York Knicks", 105, 108),
    g("2026-11-28", HOME, AWAY, 120, 101), g("2026-12-01", "Orlando Magic", HOME, 104, 99),
    g("2026-12-03", "Charlotte Hornets", HOME, 112, 115),
    g("2026-11-22", AWAY, "Chicago Bulls", 101, 99), g("2026-11-25", AWAY, "Brooklyn Nets", 90, 100),
    g("2026-12-02", "Detroit Pistons", AWAY, 110, 95), g("2026-12-04", "Chicago Bulls", AWAY, 100, 104),
    g("2026-12-05", HOME, AWAY, None, None),                                   # tonight: not played yet
]
GAME = {"sport": NBA, "event_id": "evt-1", "commence_time": START.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "home_team": HOME, "away_team": AWAY}


def market(home=1.80, away=2.10, fanduel_away=None):
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers", "fanduel"]:
        a = fanduel_away if b == "fanduel" and fanduel_away else away
        rows += h2h(b, home, a, start=START) + spread(b, -3.5, 1.91, 1.91, start=START) + total(b, 221.5, 1.91, 1.91, start=START)
    return rows


class FakeForecast:
    """Stands in for Gemini: a forecast for the JSON call, a few lines of news for the grounded call."""

    def __init__(self, p=0.62, margin=3.6, total=223.0, reasons=None):
        self.out = {"home_win_prob": p, "home_margin": margin, "total_points": total, "confidence": "medium",
                    "reasons": reasons if reasons is not None else [
                        {"text": "Miami is 2-1 at home with an average margin of +8.7.", "facts": ["F3"]}]}
        self.calls = []

    def install(self, monkeypatch):
        monkeypatch.setattr(llm, "generate_json", self.json)
        monkeypatch.setattr(llm, "grounded_text", self.news)
        return self

    def json(self, prompt, schema, system=None, thinking=None, timeout_ms=None):
        assert schema is forecaster.SCHEMA and "odds" not in prompt.lower().replace("never sees the odds", "")
        self.calls.append(("forecast", thinking))
        return dict(self.out), {"input": 1000, "output": 200, "thinking": 1500, "model": "fake"}

    def news(self, prompt, system=None, thinking=None, timeout_ms=None):
        self.calls.append(("news", thinking))
        return ("Washington: one starter questionable.", [{"title": "example.com", "url": "https://example.com/x"}],
                {"input": 50, "output": 30, "thinking": 0, "search_queries": 2, "search_html": "<div>chip</div>"})


def db():
    return stats.StatsDB(GAMES)


def test_fact_sheet_is_code_numbers_before_the_game():
    facts = {f["id"]: f["text"] for f in forecaster.fact_sheet(db().con, GAME, 2026)}
    assert facts["F1"].startswith(f"Game: {AWAY} (away) at {HOME} (home), NBA, Sat Dec 5, 7:00 PM ET")
    assert facts["F2"] == f"{HOME} this season: 3-2 in 5 games, average margin +4.8, 109.8 points scored and 105.0 allowed per game"
    assert facts["F3"] == f"{HOME} at home this season: 2-1 in 3 games, average margin +8.7"
    assert facts["F5"] == f"{HOME} last played Dec 3, 2 days before this game"
    assert facts["F9"] == f"{AWAY} on the road this season: 1-2 in 3 games, average margin -10.0"
    assert facts["F11"] == f"{AWAY} last played Dec 4, 1 day before this game"
    assert facts["F15"] == f"Head to head since the 2025 season: {HOME} 1-0 against {AWAY} (1 game)"
    assert "12 points" in facts["F16"]
    with pytest.raises(ValueError, match="too few games"):
        forecaster.fact_sheet(db().con, {**GAME, "away_team": "Boston Celtics"}, 2026)


def test_validate_checks_ranges_consistency_and_every_number_in_the_reasons():
    facts = {f["id"]: f for f in forecaster.fact_sheet(db().con, GAME, 2026)}
    facts["N1"] = {"id": "N1", "text": "news", "values": []}
    ok, problems = forecaster.validate(FakeForecast().out, NBA, facts)
    assert ok["consistent"] and not problems and len(ok["reasons"]) == 1
    bad = {**FakeForecast().out, "reasons": [{"text": "Miami wins 70% of home games.", "facts": ["F3"]},
                                             {"text": "Their center is out for 3 weeks.", "facts": ["N1"]},
                                             {"text": "This is a lock.", "facts": ["F2"]}]}
    out, _ = forecaster.validate(bad, NBA, facts)
    assert out["reasons"] == [] and len(out["dropped"]) == 3              # 70 not in F3, N1 holds no numbers, banned word
    split, problems = forecaster.validate({**FakeForecast().out, "home_win_prob": 0.8, "home_margin": -2}, NBA, facts)
    assert not split["consistent"] and "disagree" in problems[0]
    assert forecaster.validate({**FakeForecast().out, "home_win_prob": 0.999}, NBA, facts)[0]["home_win_prob"] == 0.97
    for wild in ({"home_margin": 55}, {"total_points": 90}, {"home_win_prob": 1.5}, {"home_win_prob": "x"}):
        with pytest.raises(ValueError):
            forecaster.validate({**FakeForecast().out, **wild}, NBA, facts)


def test_market_view_from_the_books_only():
    rows = market()
    mv = forecaster.market_view(rows + [{**r, "book": "kalshi"} for r in h2h("x", 1.5, 3.0, start=START)], "evt-1", HOME)
    assert mv["home_win_prob"] == pytest.approx(2.10 / 3.90, abs=1e-4) and mv["books"] == 5
    assert mv["spread_line"] == -3.5 and mv["home_margin"] == pytest.approx(3.5, abs=0.01)
    assert mv["total_points"] == pytest.approx(221.5, abs=0.01)


def test_make_forecast_runs_news_then_a_high_effort_forecast(monkeypatch):
    fake = FakeForecast().install(monkeypatch)
    fc = forecaster.make_forecast(GAME, market(), db(), NOW)
    assert fake.calls == [("news", "low"), ("forecast", "high")]
    assert fc["home_win_prob"] == 0.62 and fc["consistent"] and fc["market"]["books"] == 5
    assert fc["news"]["sources"][0]["url"] == "https://example.com/x" and fc["news"]["search_html"] == "<div>chip</div>"
    assert fc["tokens"] == {"input": 1050, "output": 230, "thinking": 1500} and fc["search_queries"] == 2


def test_candidates_price_every_venue_with_its_own_chance():
    fc = {**GAME, "version": 1, "home_win_prob": 0.62, "home_margin": 3.6, "total_points": 223.0, "consistent": True,
          "forecast_at": "2026-12-05T15:00:00Z", "news": {}}
    cands = forecaster.candidates(fc, market())
    home = [c for c in cands if c.market == "h2h"]
    assert {c.side for c in home} == {HOME} and all(c.fair_prob == 0.62 for c in home)
    assert home[0].ev_per_100 == pytest.approx(0.62 * 1.80 * 100 - 100, abs=0.01)
    assert all(c.scout == "forecaster" and c.venue_ref["fair_source"] == "forecaster" for c in cands)
    over = [c for c in cands if c.market == "totals"]
    assert [c.side for c in over][:1] == ["Over"]                         # 223 expected vs 221.5
    assert forecaster.candidates({**fc, "consistent": False}, market()) == []


def test_risk_manager_asks_more_of_the_forecaster():
    fc = {**GAME, "version": 1, "home_win_prob": 0.585, "home_margin": 2.6, "total_points": 221.5, "consistent": True,
          "forecast_at": "2026-12-05T15:00:00Z", "news": {}}
    cands = [c for c in forecaster.candidates(fc, market()) if c.market == "h2h"]   # edge 5.3% at 1.80
    rev = review(cands, NOW)
    assert len(rev.picks) == 1 and rev.picks[0]["scout"] == "forecaster"
    lower = [c for c in forecaster.candidates({**fc, "home_win_prob": 0.57}, market()) if c.market == "h2h"]  # 2.6%
    rev = review(lower, NOW)
    assert not rev.picks and any("for the Forecaster" in r for x in rev.rejections for r in x["reasons"])


def test_scout_forecasts_once_logs_before_the_start_and_reuses_it(monkeypatch):
    fake = FakeForecast().install(monkeypatch)
    led = Ledger()
    rep = forecaster.scout(market(), NOW, ledger=led, db_for=lambda s: db())
    assert rep["forecasts_new"] == 1 and rep["forecasts_used"] == 1 and rep["candidates"]
    (entry,) = led.forecasts()
    assert entry["body"]["event_id"] == "evt-1" and entry["logged_at"] < entry["body"]["commence_time"]
    again = forecaster.scout(market(), NOW + timedelta(hours=1), ledger=led, db_for=lambda s: db())
    assert again["forecasts_new"] == 0 and len(fake.calls) == 2 and again["forecasts_used"] == 1
    with pytest.raises(LedgerError):
        led.append_forecast(entry["body"], NOW)                          # one forecast per game
    with pytest.raises(LedgerError):
        led.append_forecast({**entry["body"], "event_id": "evt-2"}, START + timedelta(minutes=1))
    assert led.verify()["ok"]


def test_scout_makes_no_new_forecasts_when_off_or_in_dry_runs(monkeypatch):
    fake = FakeForecast().install(monkeypatch)
    led = Ledger()
    assert forecaster.scout(market(), NOW, ledger=led, allow_new=False, db_for=lambda s: db())["forecasts_new"] == 0
    monkeypatch.setattr(config, "FORECASTER", "off")
    assert forecaster.scout(market(), NOW, ledger=led, db_for=lambda s: db())["forecasts_new"] == 0
    assert fake.calls == [] and led.forecasts() == []


def test_a_failed_forecast_is_reported_and_never_stops_the_scout(monkeypatch):
    FakeForecast(margin=99).install(monkeypatch)
    rep = forecaster.scout(market(), NOW, ledger=Ledger(), db_for=lambda s: db())
    assert rep["forecasts_new"] == 0 and "implausible" in rep["failed"][0]["why"] and rep["candidates"] == []


def logged(monkeypatch, **kw):
    FakeForecast(**kw).install(monkeypatch)
    led = Ledger()
    forecaster.scout(market(), NOW, ledger=led, db_for=lambda s: db())
    return led


def test_grading_against_the_market(monkeypatch):
    led = logged(monkeypatch)
    results = {"evt-1": {"home_team": HOME, "away_team": AWAY, "home_score": 110, "away_score": 104, "completed": True}}
    v = forecaster.view(led.entries(), results)
    mk = 2.10 / 3.90
    assert v["forecasts"] == v["graded"] == v["compared"] == 1 and v["open"] == 0
    assert v["brier"] == pytest.approx((0.62 - 1) ** 2, abs=1e-4) and v["market_brier"] == pytest.approx((mk - 1) ** 2, abs=1e-3)
    assert v["closer_win"] == 1                                           # home won: 62% beat the market's 54%
    assert v["margin_error"] == pytest.approx(2.4) and v["market_margin_error"] == pytest.approx(2.5, abs=0.01)
    assert v["total_error"] == pytest.approx(9.0) and v["recent"][0]["result"]["margin"] == 6
    swapped = {"evt-1": {"home_team": AWAY, "away_team": HOME, "home_score": 104, "away_score": 110}}
    assert forecaster.view(led.entries(), swapped)["recent"][0]["result"]["margin"] == 6
    assert forecaster.grade(forecaster.stored(led.entries())["evt-1"], {"home_team": "X", "away_team": "Y"}) is None


def test_feed_card_from_a_forecaster_pick_uses_its_own_chance(monkeypatch):
    led = logged(monkeypatch, p=0.60, margin=3.0)
    cands = [c for c in forecaster.candidates(forecaster.stored(led.entries())["evt-1"], market()) if c.market == "h2h"]
    (pick,) = review(cands, NOW).picks
    led.append_pick(pick, NOW)
    cards = feed.build(quotes.QuoteBook(market(), NOW), led.picks(), {**users.DEFAULT_SETTINGS}, NOW, set())
    edge = next(c for c in cards if c["kind"] == "edge")
    assert edge["tag"] == "Forecaster" and edge["fair_source"] == "forecaster" and edge["fair_prob"] == 0.60
    assert edge["market_fair_prob"] == pytest.approx(2.10 / 3.90, abs=1e-4) and edge["ev_per_100"] == pytest.approx(8.0)
    assert not edge["edge_gone"] and "Forecaster's own estimate" in edge["fair_note"]
    feed.attach_forecasts(cards, led.entries())
    assert all(c["forecast"]["event_id"] == "evt-1" for c in cards)
    sp = next(c for c in cards if c["market"] == "spreads")
    assert 0 < sp["forecast"]["bet_chance"] < 1


def test_ask_has_a_forecasts_table(monkeypatch):
    led = logged(monkeypatch)
    bench = {"results": {"evt-1": {"home_team": HOME, "away_team": AWAY, "home_score": 99, "away_score": 104}}}
    adb = ask.AskDB({"entries": led.entries(), "bench": bench})
    assert adb.counts["forecasts"] == 1
    r = adb.query("SELECT home_team, home_win_prob, status, home_won, brier FROM forecasts")
    assert r["rows"] == [[HOME, 0.62, "final", 0, pytest.approx(0.3844)]]
    assert "forecasts: 1 rows, 1 final" in ask.notes(adb, NOW)
    assert ask.table_summary({"entries": led.entries(), "bench": bench})["counts"]["forecasts"] == 1


def test_forecast_api(monkeypatch):
    led = logged(monkeypatch)
    monkeypatch.setattr(feed, "ledger_entries", led.entries)
    client = TestClient(app_module.app)
    assert client.get("/api/forecasts/nope").status_code == 404
    d = client.get("/api/forecasts/evt-1").json()
    assert d["home_win_prob"] == 0.62 and d["news"]["search_html"] == "<div>chip</div>" and d["result"] is None
    assert d["market"]["home_win_prob"] == pytest.approx(2.10 / 3.90, abs=1e-4) and d["reasons"]


def test_bet_keys_line_up_with_the_books():
    fc = {**GAME, "version": 1, "home_win_prob": 0.5, "home_margin": 0.0, "total_points": 221.5, "consistent": True,
          "forecast_at": "x", "news": {}}
    assert forecaster.chance(fc, "spreads", HOME, -3.5) == pytest.approx(1 - forecaster.N.cdf(3.5 / 12), abs=1e-6)
    assert forecaster.chance(fc, "totals", "Over", 221.5) == pytest.approx(0.5)
    assert bet_key("evt-1", "h2h", HOME, None) in {c.bet_key for c in forecaster.candidates({**fc, "home_win_prob": 0.7}, market())}


def test_card_fact_sheet_names_the_forecasters_chance(monkeypatch):
    from advantagelab import cardbuilder

    card = {"bet": "Miami Heat win", "away_team": AWAY, "home_team": HOME, "market": "h2h",
            "commence_time": GAME["commence_time"], "venue": "draftkings", "venue_name": "DraftKings",
            "price_american": -125, "fair_prob": 0.6, "market_fair_prob": 0.5385, "fair_source": "forecaster",
            "prob_lose": 0.4, "implied_prob": 0.5556, "ev_per_100": 8.0, "books": [], "history": []}
    facts = {f["id"]: f for f in cardbuilder.fact_sheet(card, None, NOW)}
    assert facts["F3"]["text"].startswith("The Forecaster's own chance") and "53.8%" in facts["F3"]["text"]
    assert "Forecaster's chance: 40.0%" in facts["F4"]["text"]
    plain = {f["id"]: f for f in cardbuilder.fact_sheet({**card, "fair_source": "consensus"}, None, NOW)}
    assert plain["F3"]["text"].startswith("Fair chance (each sportsbook") and "fair chance: 40.0%" in plain["F4"]["text"]
