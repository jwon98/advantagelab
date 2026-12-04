"""Mock bets: placing (with the price check), cancelling, grading with real scores, and the API."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import mockbets, quotes, snapshots
from advantagelab.sources import odds_api
from advantagelab.timeutil import iso
from tests.oddsrows import AWAY, HOME, h2h, spread
from tests.test_referee import HEAT_GAME, START, T_GRADE, real_scores

NBA = "basketball_nba"
T_QUOTE = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)
BOOKS = ["pinnacle", "draftkings", "betmgm", "betrivers", "fanduel"]


def pull_rows(ts=T_QUOTE):
    rows = []
    for b in BOOKS:
        rows += h2h(b, 1.80 if b != "fanduel" else 1.62, 2.10 if b != "fanduel" else 2.40, ts=ts, start=START, event=HEAT_GAME)
        rows += spread(b, -5.5, 1.91, 1.91, ts=ts, start=START, event=HEAT_GAME)
    return rows


def book(ts=T_QUOTE):
    return quotes.QuoteBook(pull_rows(ts), ts + timedelta(minutes=12))


WIZ = f"{HEAT_GAME}|h2h|{AWAY}|"


# --- quotes ---------------------------------------------------------------------------------------------------

def test_quote_has_price_age_and_fair_chance():
    q = book().quote(WIZ, "fanduel")
    assert (q["price_decimal"], q["price_american"], q["age_minutes"]) == (2.40, 140, 12.0)
    assert q["bet"] == f"{AWAY} win" and q["venue_name"] == "FanDuel"
    # fair = mean no-vig over the 5 sportsbooks: (4 x 1.8/3.9 + 1.62/4.02) / 5
    assert q["fair_prob"] == pytest.approx((4 * 1.8 / 3.9 + 1.62 / 4.02) / 5)
    assert book().quote(WIZ, "bovada") is None
    assert book().best(WIZ, ["draftkings", "fanduel"])["venue"] == "fanduel"
    assert book().best(WIZ, ["draftkings"])["price_decimal"] == 2.10


def test_quotes_build_from_the_newest_saved_pull():
    snapshots.save("odds_api", NBA, "odds_pick", T_QUOTE - timedelta(hours=4), [], pull_rows(T_QUOTE - timedelta(hours=4)))
    newer = [dict(r, price_decimal=2.30, price_american=130) if r["book"] == "fanduel" and r["side"] == AWAY
             and r["market"] == "h2h" else r for r in pull_rows()]
    snapshots.save("odds_api", NBA, "odds_pick", T_QUOTE, [], newer)
    q = quotes.build(T_QUOTE + timedelta(minutes=5)).quote(WIZ, "fanduel")
    assert q["price_decimal"] == 2.30 and q["priced_at"] == iso(T_QUOTE)


# --- placing and cancelling -----------------------------------------------------------------------------------

def place(stake=25, seen=2.40, now=None, user="a@columbia.edu"):
    return mockbets.place(user, book().quote(WIZ, "fanduel"), stake, seen, now or T_QUOTE + timedelta(minutes=12))


def test_place_records_price_payout_and_risk():
    b = place(25)
    assert b["status"] == "open" and b["stake"] == 25.0 and b["to_win"] == 35.0      # 25 x 1.40
    assert b["price_american"] == 140 and b["priced_at"] == iso(T_QUOTE) and b["price_age_minutes"] == 12.0
    fair = (4 * 1.8 / 3.9 + 1.62 / 4.02) / 5
    assert b["prob_lose"] == pytest.approx(1 - fair)
    assert b["expected_profit"] == pytest.approx(round(25 * (fair * 2.4 - 1), 2))


@pytest.mark.parametrize("stake,msg", [(0, "at least"), (-5, "at least"), ("abc", "Enter an amount"),
                                       (float("nan"), "at least"), (1e9, "most")])
def test_bad_stakes(stake, msg):
    with pytest.raises(mockbets.MockBetError, match=msg):
        place(stake)


def test_stake_rounds_down_to_cents():
    assert place(10.019)["stake"] == 10.01


def test_price_changed_asks_again():
    with pytest.raises(mockbets.PriceChanged) as exc:
        place(seen=2.50)
    assert exc.value.quote["price_decimal"] == 2.40 and "+140" in str(exc.value)
    assert mockbets.list_for("a@columbia.edu") == []


def test_no_mock_bets_after_the_start_or_without_a_price():
    with pytest.raises(mockbets.MockBetError, match="started"):
        place(now=START)
    with pytest.raises(mockbets.MockBetError, match="isn't available"):
        mockbets.place("a@columbia.edu", None, 10, 2.4, T_QUOTE)
    with pytest.raises(mockbets.MockBetError, match="Sign in"):
        mockbets.place("", book().quote(WIZ, "fanduel"), 10, 2.4, T_QUOTE)


def test_cancel_only_your_own_open_bet_before_the_start():
    b = place()
    with pytest.raises(mockbets.MockBetError, match="not found"):
        mockbets.cancel("someone-else@columbia.edu", b["id"], T_QUOTE)
    with pytest.raises(mockbets.MockBetError, match="stands"):
        mockbets.cancel("a@columbia.edu", b["id"], START + timedelta(minutes=1))
    assert mockbets.cancel("a@columbia.edu", b["id"], T_QUOTE)["status"] == "cancelled"
    with pytest.raises(mockbets.MockBetError, match="Only open"):
        mockbets.cancel("a@columbia.edu", b["id"], T_QUOTE)


# --- grading with the real Dec 4 result (Heat 125, Wizards 121) ---------------------------------------------

def heat_results():
    rows = odds_api.normalize_scores(real_scores(), iso(T_GRADE))
    return {r["event_id"]: r for r in rows}


def test_grade_open_settles_with_real_scores_and_summary():
    lose = place(25)                                                   # Wizards win: lost
    heat = mockbets.place("a@columbia.edu", book().quote(f"{HEAT_GAME}|spreads|{HOME}|-3.5", "fanduel"), 10, 1.91,
                          T_QUOTE) if book().quote(f"{HEAT_GAME}|spreads|{HOME}|-3.5", "fanduel") else None
    assert heat is None                                                # -3.5 isn't offered; only -5.5
    cover = mockbets.place("a@columbia.edu", book().quote(f"{HEAT_GAME}|spreads|{AWAY}|5.5", "fanduel"), 10, 1.91, T_QUOTE)
    other_user = place(5, user="b@columbia.edu")
    waiting = mockbets.grade_open(START - timedelta(minutes=1), heat_results())
    assert waiting == {"settled": 0, "voided": 0, "waiting": 0, "errors": []}     # not started: not even looked at

    rep = mockbets.grade_open(T_GRADE, heat_results())
    assert rep["settled"] == 3
    mine = {b["id"]: b for b in mockbets.list_for("a@columbia.edu")}
    assert (mine[lose["id"]]["result"], mine[lose["id"]]["profit"]) == ("loss", -25.0)
    assert (mine[cover["id"]]["result"], mine[cover["id"]]["profit"]) == ("win", 9.1)   # lost by 4 with +5.5
    s = mockbets.summary(list(mine.values()))
    assert (s["wins"], s["losses"], s["staked"], s["profit"]) == (1, 1, 35.0, -15.9)
    assert s["roi"] == pytest.approx(-15.9 / 35)
    assert mockbets.list_for("b@columbia.edu")[0]["result"] == "loss"
    assert mockbets.grade_open(T_GRADE + timedelta(hours=1), heat_results())["settled"] == 0   # never re-settled


def test_no_score_for_four_days_is_void():
    b = place()
    rep = mockbets.grade_open(START + timedelta(hours=97), {})
    assert rep["voided"] == 1
    (got,) = mockbets.list_for("a@columbia.edu")
    assert (got["id"], got["result"], got["profit"]) == (b["id"], "void", 0.0)
    assert mockbets.summary([got])["settled"] == 0


# --- the API --------------------------------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    qb = book()
    monkeypatch.setattr(quotes, "current", lambda now: qb)
    monkeypatch.setattr(app_module, "now_utc", lambda: T_QUOTE + timedelta(minutes=12))
    return TestClient(app_module.app)


HDR = {"x-goog-authenticated-user-email": "accounts.google.com:Tester@Columbia.edu"}


def test_api_quote_place_list_cancel(client):
    q = client.get("/api/quote", params={"bet_key": WIZ, "venue": "fanduel"}).json()
    assert q["price_american"] == 140
    assert client.get("/api/quote", params={"bet_key": WIZ, "venue": "bovada"}).status_code == 404

    r = client.post("/api/mock-bets", json={"bet_key": WIZ, "venue": "fanduel", "stake": 20,
                                            "price_decimal": 2.40, "pick_seq": 7}, headers=HDR)
    assert r.status_code == 201
    bet = r.json()
    assert bet["user"] == "tester@columbia.edu" and bet["card"] == {"pick_seq": 7}

    changed = client.post("/api/mock-bets", json={"bet_key": WIZ, "venue": "fanduel", "stake": 20,
                                                  "price_decimal": 2.30}, headers=HDR)
    assert changed.status_code == 409 and changed.json()["quote"]["price_decimal"] == 2.40

    bad = client.post("/api/mock-bets", json={"bet_key": WIZ, "venue": "fanduel", "stake": 0,
                                              "price_decimal": 2.40}, headers=HDR)
    assert bad.status_code == 400 and "at least" in bad.json()["error"]

    mine = client.get("/api/mock-bets", headers=HDR).json()
    assert [b["id"] for b in mine["bets"]] == [bet["id"]] and mine["summary"]["open"] == 1
    assert client.get("/api/mock-bets").json()["bets"] == []           # another user sees nothing

    assert client.post(f"/api/mock-bets/{bet['id']}/cancel").status_code == 400      # not yours
    assert client.post(f"/api/mock-bets/{bet['id']}/cancel", headers=HDR).json()["status"] == "cancelled"
