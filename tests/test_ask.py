"""Ask: the tables (and whose rows are in them), the query checks, the repair round, the answer check,
the chart check, the cache, and the streaming API. A scripted fake stands in for Gemini."""

import json
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

import app as app_module
from advantagelab import ask, llm, mockbets, scoreboard, users
from tests.test_scoreboard import NOW, closing_pull, final, graded_ledger, pick_pull

USAGE = {"input": 900, "output": 120, "thinking": 0}
BEST_CLV = ("SELECT scout, ROUND(AVG(clv_per_100), 2) AS avg_clv_per_100, COUNT(*) AS n FROM picks "
            "WHERE clv_per_100 IS NOT NULL GROUP BY scout ORDER BY avg_clv_per_100 DESC")


def plan(sql, chart=("none", "", ""), kind="sql", message="", title="Result"):
    return {"kind": kind, "message": message, "sql": sql, "title": title,
            "chart": {"type": chart[0], "x": chart[1], "y": chart[2]}}


class FakeAsk:
    """Plans per question (one per attempt) and an answer per question. Records the reasoning level used."""

    def __init__(self, plans: dict[str, list[dict]], answers: dict[str, str] | None = None):
        self.plans, self.answers, self.calls = plans, answers or {}, []

    def install(self, monkeypatch):
        monkeypatch.setattr(llm, "generate_json", self)
        return self

    def __call__(self, prompt, schema, system=None, thinking=None, timeout_ms=None):
        q = re.search(r"^Question: (.+)$", prompt, re.M).group(1)
        if schema is ask.SQL_SCHEMA:
            self.calls.append(("sql", thinking))
            attempts = self.plans[q]
            return attempts[min(len(attempts) - 1, 1 if "Your previous query" in prompt else 0)], USAGE
        if schema is ask.ANSWER_SCHEMA:
            self.calls.append(("answer", thinking))
            return {"answer": self.answers.get(q, "Here it is.")}, USAGE
        raise AssertionError("unexpected schema")


def data(user_bets=(), swipes=(), with_games=True):
    led, _p = graded_ledger()
    results = {"evt-1": final(110, 104)}
    bench = {"rows": scoreboard.bench_rows(pick_pull() + closing_pull(), results), "results": results,
             "built_at": "2026-12-05T12:00:00Z"}
    games = [{"sport": "americanfootball_nfl", "season": 2026, "game_date": "2026-11-01", "week": 9, "playoff": False,
              "home_team": "Kansas City Chiefs", "away_team": "San Francisco 49ers", "home_score": 27, "away_score": 20,
              "home_line": -3.0, "total_line": 47.5, "neutral": False}] if with_games else []
    return {"entries": led.entries(), "bench": bench, "logic": None, "games": games,
            "bets": list(user_bets), "swipes": list(swipes)}


def events(question, d=None, user="a@x.edu"):
    return list(ask.run(question, user, d or data(), NOW + timedelta(hours=13)))


def of(evs, kind):
    return [e for e in evs if e["type"] == kind]


# --- the tables ---------------------------------------------------------------------------------------------

def test_tables_hold_the_ledger_baselines_games_and_only_the_given_users_rows():
    bet = {"id": "b1", "user": "a@x.edu", "sport": "basketball_nba", "commence_time": "2026-12-05T00:10:00Z",
           "placed_at": "2026-12-04T20:00:00Z", "market": "h2h", "bet": "Miami Heat", "stake": 25.0, "status": "open"}
    db = ask.AskDB(data(user_bets=[bet]))
    assert db.counts["picks"] == 1 and db.counts["baseline_bets"] >= 2 and db.counts["team_games"] == 2
    assert db.counts["my_mock_bets"] == 1 and db.counts["my_swipes"] == 0
    pick = db.query("SELECT scout, league, status, result, clv_per_100, game_date FROM picks")
    assert pick["rows"][0][:4] == ["price", "NBA", "graded", "loss"] and pick["rows"][0][4] is not None
    random = db.query("SELECT home_team, game_date FROM baseline_bets WHERE strategy = 'random'")["rows"]
    assert random and all(r[0] and r[1] for r in random)            # teams and day filled for the averaged rows
    assert db.query("SELECT COUNT(*) FROM team_games WHERE league = 'NFL'")["rows"] == [[2]]
    assert "user" not in db.query("SELECT * FROM my_mock_bets")["columns"]
    n = ask.notes(db, NOW)
    assert "picks: 1 rows (1 graded)" in n and "with a closing line value" in n and "NFL seasons 2026 to 2026" in n


def test_the_database_is_read_only_and_closed_to_files():
    db = ask.AskDB(data())
    for bad in ["DELETE FROM picks", "SELECT * FROM read_csv_auto('x.csv')", "SELECT 1; DROP TABLE picks",
                "ATTACH 'x.db'", "SELECT * FROM duckdb_tables()", "COPY picks TO 'out.csv'"]:
        with pytest.raises(ask.stats.SQLRefused):
            db.query(bad)
    assert db.query("SELECT COUNT(*) AS n FROM picks")["rows"] == [[1]]


def test_api_loads_only_the_signed_in_users_bets_and_swipes(monkeypatch):
    client = TestClient(app_module.app)
    monkeypatch.setattr(app_module.feed, "ledger_entries", lambda: [])
    mockbets.default_backend().add({"id": "b1", "user": "a@x.edu", "status": "open", "bet": "Heat", "stake": 5.0,
                                    "placed_at": "2026-12-04T20:00:00Z", "commence_time": "2026-12-05T00:10:00Z"})
    users.record_swipe("a@x.edu", {"id": "c1", "kind": "best", "event_id": "e"}, "save", NOW)
    a = client.get("/api/ask", headers={"x-goog-authenticated-user-email": "accounts.google.com:a@x.edu"}).json()
    b = client.get("/api/ask", headers={"x-goog-authenticated-user-email": "accounts.google.com:b@x.edu"}).json()
    assert (a["counts"]["my_mock_bets"], a["counts"]["my_swipes"]) == (1, 1)
    assert (b["counts"]["my_mock_bets"], b["counts"]["my_swipes"]) == (0, 0)
    assert b["examples"] == ask.EXAMPLES


# --- a run ----------------------------------------------------------------------------------------------------

def test_a_question_streams_real_steps_a_checked_answer_and_a_chart(monkeypatch):
    q = "Which scout has the best average closing line value so far?"
    fake = FakeAsk({q: [plan(BEST_CLV, ("bar", "scout", "avg_clv_per_100"))]}).install(monkeypatch)
    first = ask.AskDB(data()).query(BEST_CLV)["rows"][0]
    fake.answers[q] = f"The price scout leads with {first[1]} per $100 of closing line value, from {first[2]} pick."
    evs = events(q)
    assert [e["type"] for e in evs] == ["step", "tables", "step", "sql", "result", "step", "answer", "done"]
    (res,) = of(evs, "result")
    assert res["columns"] == ["scout", "avg_clv_per_100", "n"] and res["rows"][0][0] == "price"
    assert res["chart"] is None                                    # one bar is not a chart
    (ans,) = of(evs, "answer")
    assert ans["checked"] is True and "price scout" in ans["text"]
    assert fake.calls == [("sql", "low"), ("answer", "low")]
    assert of(evs, "done")[0]["tokens"] == {"input": 1800, "output": 240, "thinking": 0}


def test_a_refused_query_gets_one_retry_with_more_reasoning(monkeypatch):
    q = "How many picks are there?"
    fake = FakeAsk({q: [plan("SELECT * FROM read_csv_auto('/etc/passwd')"), plan("SELECT COUNT(*) AS picks FROM picks")]},
                   {q: "There is 1 pick in the ledger."}).install(monkeypatch)
    evs = events(q)
    (refused,) = of(evs, "refused")
    assert "read_csv_auto" in refused["reason"]
    assert [c for c in fake.calls if c[0] == "sql"] == [("sql", "low"), ("sql", "medium")]
    assert of(evs, "result")[0]["rows"] == [[1]] and of(evs, "answer")[0]["checked"]


def test_two_failed_queries_end_with_a_plain_error(monkeypatch):
    q = "Break it"
    FakeAsk({q: [plan("SELECT nope FROM picks"), plan("SELECT still_nope FROM picks")]}).install(monkeypatch)
    evs = events(q)
    assert len(of(evs, "refused")) == 2 and not of(evs, "result")
    assert "couldn't write a working query" in of(evs, "error")[0]["message"]


def test_predictions_and_advice_are_out_of_scope(monkeypatch):
    q = "Who wins the Chiefs game Sunday?"
    fake = FakeAsk({q: [plan("", kind="out_of_scope", message="I can't predict games. I can tell you how picks did.")]})
    fake.install(monkeypatch)
    evs = events(q)
    assert of(evs, "answer")[0]["kind"] == "out_of_scope" and not of(evs, "sql")
    assert fake.calls == [("sql", "low")]


def test_an_answer_with_a_number_not_in_the_result_is_dropped(monkeypatch):
    q = "How many picks are there?"
    FakeAsk({q: [plan("SELECT COUNT(*) AS picks FROM picks")]}, {q: "There are 7 picks."}).install(monkeypatch)
    (ans,) = of(events(q), "answer")
    assert ans["text"] is None and ans["checked"] is False and "isn't in the query result" in ans["dropped"]


def test_answer_check_allows_percents_team_names_and_rounding():
    result = {"columns": ["team", "cover_rate", "n"], "rows": [["San Francisco 49ers", 0.7143, 7]], "truncated": False}
    pool = ask.number_pool(result, "Today is 2026-12-05.", "Which teams cover at home?")
    assert ask.check_answer("The 49ers covered 71.4% of 7 home games.", pool) is None
    assert ask.check_answer("The 49ers covered 0.71 of their games.", pool) is None
    assert "isn't in the query result" in ask.check_answer("The 49ers covered 80% of games.", pool)
    assert "banned" in ask.check_answer("The 49ers are a sure thing.", pool)


def test_chart_is_kept_only_when_it_fits_the_result():
    r = {"columns": ["scout", "avg", "n"], "rows": [["price", 1.5, 3], ["market", -0.4, 2]], "truncated": False}
    c = ask.chart_spec({"type": "bar", "x": "scout", "y": "avg"}, r)
    assert c["points"] == [{"label": "price", "value": 1.5}, {"label": "market", "value": -0.4}]
    assert ask.chart_spec({"type": "bar", "x": "scout", "y": "missing"}, r) is None
    assert ask.chart_spec({"type": "bar", "x": "avg", "y": "scout"}, r) is None             # labels aren't numbers
    assert ask.chart_spec({"type": "line", "x": "scout", "y": "avg"}, r) is None            # a line needs dates
    days = {"columns": ["day", "n"], "rows": [["2026-12-06", 3], ["2026-12-05", 1]], "truncated": False}
    assert [p["label"] for p in ask.chart_spec({"type": "line", "x": "day", "y": "n"}, days)["points"]] == \
        ["2026-12-05", "2026-12-06"]


def test_same_question_on_the_same_data_is_answered_from_the_cache(monkeypatch):
    q = "How many picks are there?"
    fake = FakeAsk({q: [plan("SELECT COUNT(*) AS picks FROM picks")]}, {q: "There is 1 pick."}).install(monkeypatch)
    d = data()
    events(q, d)
    again = events(q, d)
    assert len(fake.calls) == 2 and of(again, "done")[0]["cached"] is True
    events(q, d, user="b@x.edu")                                   # another person's answer is never shared
    assert len(fake.calls) == 4


def test_model_outage_is_a_plain_error(monkeypatch):
    def down(*_a, **_k):
        raise llm.LLMError("Gemini request failed (503)")
    monkeypatch.setattr(llm, "generate_json", down)
    (err,) = of(events("How many picks are there?"), "error")
    assert "isn't answering" in err["message"]


def test_too_short_question():
    assert of(events("  ?  "), "error")[0]["message"] == "Type a question first."


def test_api_streams_newline_delimited_events(monkeypatch):
    q = "How many picks are there?"
    FakeAsk({q: [plan("SELECT COUNT(*) AS picks FROM picks")]}, {q: "There are 0 picks."}).install(monkeypatch)
    monkeypatch.setattr(app_module.feed, "ledger_entries", lambda: [])
    r = TestClient(app_module.app).post("/api/ask", json={"question": q})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    evs = [json.loads(line) for line in r.text.splitlines() if line.strip()]
    assert evs[-1]["type"] == "done" and of(evs, "answer")[0]["text"] == "There are 0 picks."


def test_api_turns_a_crash_into_an_error_event(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bug")
        yield  # pragma: no cover
    monkeypatch.setattr(app_module.ask, "run", boom)
    r = TestClient(app_module.app).post("/api/ask", json={"question": "anything"})
    assert json.loads(r.text.splitlines()[-1]) == {"type": "error", "message": "Something went wrong on our side. Try again."}


def test_logic_checks_name_the_closest_pair_and_when():
    from evals import fixture

    d = fixture.build()
    d["logic"]["tightest"]["pair"] = {"margin": 0.0042, "legs": ["Chiefs win", "Chiefs win by over 3.5"],
                                     "at": "2026-12-06T18:00:00Z", "sport": "americanfootball_nfl",
                                     "event_ticker": "KXNFLGAME-26DEC06KCDEN"}
    r = ask.AskDB(d).query("SELECT closest_cents, closest_at, closest_league, closest_event, closest_pair "
                           "FROM logic_checks WHERE check_name = 'pair'")
    cents, at, league, event, pair = r["rows"][0]
    assert cents == 0.42 and str(at).replace("T", " ").startswith("2026-12-06 18:00") and league == "NFL"
    assert event == "KXNFLGAME-26DEC06KCDEN" and pair == "Chiefs win vs Chiefs win by over 3.5"
    empty = ask.AskDB(d).query("SELECT closest_pair FROM logic_checks WHERE check_name = 'ladder'")
    assert empty["rows"][0][0] == "a vs b"
