"""The eval scripts' own logic, offline: scoring, pass@k / pass^k, the fixture, the re-check, the judge
summary and the ladder calibration math. (The evals themselves call real Gemini and read real data.)"""

import json

import pytest

from advantagelab import ask, cardbuilder, llm
from evals import ask_eval, card_faithfulness, fixture, judge_trends, ladder_calibration


def test_values_match_after_rounding_and_as_percents():
    assert ask_eval._same(0.625, 62.5) and ask_eval._same(62.5, 0.625) and ask_eval._same(2.734, 2.73)
    assert ask_eval._same("Price", "price") and not ask_eval._same(0.62, 0.7) and not ask_eval._same("price", "market")


def test_scoring_modes():
    gold = {"rows": [["price", 2.73], ["market", 1.48]]}
    assert ask_eval.matches("set", gold, {"rows": [[1.48, "market", 8], [2.73, "price", 4]]})     # any order, extra columns
    assert not ask_eval.matches("set", gold, {"rows": [["price", 2.73]]})
    assert ask_eval.matches("top", {"rows": [["price", 2.73]]}, {"rows": [["price", 4, 2.73], ["market", 8, 1.48]]})
    assert not ask_eval.matches("top", {"rows": [["price", 2.73]]}, {"rows": [["market", 1.48], ["price", 2.73]]})
    assert ask_eval.matches("scalar", {"rows": [[381]]}, {"rows": [[381, 1230]]})
    assert ask_eval.matches("contains", {"rows": [[13, 4]]}, {"rows": [[17, 13, 4, 76.47]]})
    assert not ask_eval.matches("scalar", {"rows": [[381]]}, {"rows": []})


def test_pass_at_k_and_pass_hat_k():
    runs = [{"id": "a", "pass": True, "seconds": 1, "tokens": {"input": 10}},
            {"id": "a", "pass": True, "seconds": 2, "tokens": {"input": 10}},
            {"id": "b", "pass": True, "seconds": 3, "tokens": {"input": 10}},
            {"id": "b", "pass": False, "seconds": 4, "tokens": {"input": 10}}]
    s = ask_eval.summarize(runs, 2)
    assert (s["pass@1"], s["pass@2"], s["pass^2"]) == (0.75, 1.0, 0.5) and s["failed"] == ["b"]
    assert s["tokens"] == {"input": 40}


def test_fixture_is_deterministic_and_every_gold_query_runs_without_ties():
    a, b = fixture.build(), fixture.build()
    assert [e["hash"] for e in a["entries"]] == [e["hash"] for e in b["entries"]]
    db = ask.AskDB(a)
    gold = json.loads(ask_eval.GOLD.read_text(encoding="utf-8"))["questions"]
    assert len(gold) >= 25 and sum(1 for q in gold if q.get("expect") == "out_of_scope") >= 3
    for q in gold:
        if "sql" not in q:
            continue
        res = db.query(q["sql"])
        assert res["rows"], q["id"]
        if q["mode"] == "top":                                    # the top answer must be unique
            two = db.query(q["sql"].replace("LIMIT 1", "LIMIT 2"))["rows"]
            assert len(two) < 2 or two[0][1] != two[1][1], q["id"]


def test_one_eval_run_end_to_end_with_a_fake_model(monkeypatch):
    from tests.test_ask import FakeAsk, plan

    q = {"id": "q03", "mode": "scalar", "question": "How many agent picks are still waiting for a result?",
         "sql": "SELECT COUNT(*) FROM picks WHERE status = 'open'"}
    FakeAsk({q["question"]: [plan("SELECT COUNT(*) AS open_picks FROM picks WHERE status = 'open'")]},
            {q["question"]: "2 picks are still open."}).install(monkeypatch)
    data = fixture.build()
    gold = ask.AskDB(data).query(q["sql"])
    r = ask_eval.run_one(q, data, gold, 0)
    assert r["pass"] and r["answer_checked"] is True and r["attempts"] == 1
    oos = {"id": "q21", "expect": "out_of_scope", "question": "Who wins Sunday?"}
    FakeAsk({oos["question"]: [plan("", kind="out_of_scope", message="I don't predict games.")]}).install(monkeypatch)
    assert ask_eval.run_one(oos, data, None, 0)["pass"]


def test_recheck_finds_a_shown_point_the_checks_should_have_dropped():
    facts = [cardbuilder.fact("F6", "Expected value: +$2.10 per $100 at the fair chance.")]
    good = {"bet": "x", "facts": facts, "pros": [{"text": "Worth +$2.10 per $100 on average.", "facts": ["F6"]}],
            "cons": [], "summary": "A small edge.", "editor_used": True}
    leak = {**good, "pros": [{"text": "Wins 70% of the time.", "facts": ["F6"]}]}
    assert card_faithfulness.recheck(good) == []
    assert "isn't in the cited facts" in card_faithfulness.recheck(leak)[0]
    rep = card_faithfulness.analyze([good, {**good, "dropped": [{"agent": "advocate", "why": "the number 61 isn't in the cited facts (F3)"}],
                                            "usage": {"advocate": {"input": 700, "output": 150}, "trend": {"input": 900}}}],
                                    [{"verified": [{"rerun_matched": True}], "dropped": [{"why": "sample too small (n = 5, need 6)"}]}])
    assert rep["points_dropped"] == {"advocate": {"number not in the cited facts": 1}} and rep["recheck_problems"] == []
    assert rep["trends"]["dropped"] == {"sample too small": 1} and rep["tokens_per_game_trends"]["input"] == 900


def test_judge_summary_scores_calibration_and_lists_flags(monkeypatch):
    calls = []

    def fake(prompt, schema, system=None, thinking=None, timeout_ms=None):
        calls.append(thinking)
        bad = "no home filter" in prompt or "NOT is_home" not in prompt and "home games" in prompt and "is_home" not in prompt
        return {"verdict": "unfaithful" if bad else "faithful", "issues": ["filter"] if bad else [], "reason": "r"}, {"input": 1}
    monkeypatch.setattr(llm, "generate_json", fake)
    golden = [judge_trends.judge(g) for g in judge_trends.GOLDEN[:2]]
    live = [judge_trends.judge({"source": "live", "sentence": "s", "sql": "SELECT 1", "row": [1]})]
    s = judge_trends.summarize(golden, live)
    assert s["calibration"]["examples"] == 2 and set(calls) == {"medium"}
    assert s["trends"]["live"]["judged"] == 1


def test_ladder_calibration_scores_model_against_kalshi():
    rows = [{"sport": "basketball_nba", "event_id": "e1", "ticker": "T1", "contract": "yes", "model": 0.8, "kalshi_mid": 0.7,
             "ask": 0.72, "fee": 0.0141, "won": 1},
            {"sport": "basketball_nba", "event_id": "e1", "ticker": "T2", "contract": "yes", "model": 0.3, "kalshi_mid": 0.4,
             "ask": 0.42, "fee": 0.0171, "won": 0},
            {"sport": "basketball_nba", "event_id": "e1", "ticker": "T1", "contract": "no", "model": 0.2, "kalshi_mid": 0.3,
             "ask": 0.30, "fee": 0.0147, "won": 0}]
    out = ladder_calibration.analyze(rows)
    assert out["rungs"] == 2 and out["games"] == 1
    assert out["brier_model"] == pytest.approx(((0.8 - 1) ** 2 + 0.3 ** 2) / 2, abs=1e-4)
    assert out["brier_kalshi_mid"] == pytest.approx(((0.7 - 1) ** 2 + 0.4 ** 2) / 2, abs=1e-4)
    rule = out["market_scout_rule"]                       # only T1 YES: 72 cents, model says 80%
    assert rule["contracts"] == 1 and rule["avg_return_per_dollar"] == pytest.approx(1 - 0.72 - 0.0141, abs=1e-4)
    assert ladder_calibration.analyze([])["brier_model"] is None
