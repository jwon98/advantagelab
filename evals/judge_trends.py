"""Model-as-judge: does each trend sentence say what its SQL actually computed?

    uv run python -m evals.judge_trends

Code already proves a trend's numbers come from its query (the query is re-run and code fills the blanks).
It can't tell whether the words match the query: "home games" with no home filter, "this season" over
three seasons, the wrong team. A judge model reads the SQL, the result and the sentence against a rubric.

1. Calibration: the judge first grades GOLDEN, hand-labeled examples (half faithful, half with a planted
   mistake). Its accuracy there says how far to trust it.
2. The live trends: every verified trend the card builder has stored (Firestore, read-only), plus the
   saved prompt-v1 trends (evals/data/trends_v1_2026-12-04.json).
Judge rubric v2 (after its first run flagged "before today" date filters, a false alarm) says such a
filter is not a mismatch, and the golden set has an example of it. Writes evals/results/judge_trends_<date>.json. The judge runs at "medium" reasoning (it's the careful
step), the card writers at "low".
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from advantagelab import llm, stats

HERE = Path(__file__).parent
RESULTS = HERE / "results"
V1_FILE = HERE / "data" / "trends_v1_2026-12-04.json"

RUBRIC = """You check whether a one-sentence sports stat matches the SQL query that produced it.
The table is team_games (described below). The sentence's numbers were filled in by code from the result,
so don't check arithmetic. Check the WORDS against the query:
1. Subject: the team (or teams) in the sentence is the one the query filters on.
2. Filters: every condition the sentence states (home/road, season, opponent, rest days, favorite/underdog,
   a line or threshold) is in the WHERE clause, and no WHERE condition that changes the meaning is left
   unsaid. "This season" means the current season only.
3. Statistic: the sentence describes what the SELECT computes (wins vs covers vs overs, an average vs a count).
4. No overclaiming: it describes the past only, no prediction or advice.
A game_date filter before today only limits the sample to games already played. That is what "this
season" means, so it is not a mismatch. Minor wording differences are fine. Judge "unfaithful" only for a real mismatch a reader would be misled by."""

SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["faithful", "unfaithful"]},
        "issues": {"type": "array", "items": {"type": "string", "enum": ["subject", "filter", "statistic", "overclaim"]}},
        "reason": {"type": "string", "description": "One sentence."},
    },
    "required": ["verdict", "issues", "reason"],
}

T = "FROM team_games WHERE sport = 'basketball_nba' AND season = 2026"
GOLDEN = [
    {"label": "faithful", "sentence": "The Miami Heat have won 8 of their 12 home games this season.",
     "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {T} AND team = 'Miami Heat' AND is_home", "row": [12, 8]},
    {"label": "unfaithful", "why": "filter: says home, query has no home filter",
     "sentence": "The Miami Heat have won 14 of their 22 home games this season.",
     "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {T} AND team = 'Miami Heat'", "row": [22, 14]},
    {"label": "faithful", "sentence": "Boston Celtics games have averaged 224.5 total points this season (21 games).",
     "sql": f"SELECT COUNT(*) AS n, ROUND(AVG(total_points), 1) AS avg_total {T} AND team = 'Boston Celtics'", "row": [21, 224.5]},
    {"label": "unfaithful", "why": "subject: query is about the Knicks",
     "sentence": "The Boston Celtics have won 9 of their 11 road games this season.",
     "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {T} AND team = 'New York Knicks' AND NOT is_home", "row": [11, 9]},
    {"label": "faithful", "sentence": "The Denver Nuggets are 6-3 on the second night of back-to-backs this season.",
     "sql": f"SELECT SUM(won) AS wins, COUNT(*) - SUM(won) AS losses {T} AND team = 'Denver Nuggets' AND rest_days = 1", "row": [6, 3]},
    {"label": "unfaithful", "why": "statistic: counts overs, sentence says wins",
     "sentence": "The Phoenix Suns have won 13 of their 20 games this season.",
     "sql": f"SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE total_points > 225.5) AS hits {T} AND team = 'Phoenix Suns'", "row": [20, 13]},
    {"label": "faithful", "sentence": "The Kansas City Chiefs have covered the spread in 7 of 10 games as favorites this season.",
     "sql": "SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE ats = 'cover') AS hits FROM team_games WHERE sport = 'americanfootball_nfl' "
            "AND season = 2026 AND team = 'Kansas City Chiefs' AND team_line < 0", "row": [10, 7]},
    {"label": "unfaithful", "why": "filter: 'this season' but the query covers 2024-2026",
     "sentence": "The Buffalo Bills have won 31 of their 40 games this season.",
     "sql": "SELECT COUNT(*) AS n, SUM(won) AS hits FROM team_games WHERE sport = 'americanfootball_nfl' AND season >= 2024 "
            "AND team = 'Buffalo Bills'", "row": [40, 31]},
    {"label": "unfaithful", "why": "overclaim: predicts tonight",
     "sentence": "The Atlanta Hawks have won 7 of 9 at home this season, so they should win tonight.",
     "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {T} AND team = 'Atlanta Hawks' AND is_home", "row": [9, 7]},
    {"label": "faithful", "why": "a date filter before today is just 'games played so far'",
     "sentence": "The Detroit Pistons have won 6 of their 10 home games this season.",
     "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {T} AND team = 'Detroit Pistons' AND is_home AND game_date < '2026-12-05'",
     "row": [10, 6]},
    {"label": "unfaithful", "why": "filter: the query keeps only games against one opponent",
     "sentence": "The Chicago Bulls have won 5 of their 8 road games this season.",
     "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {T} AND team = 'Chicago Bulls' AND NOT is_home AND opponent = 'Boston Celtics'",
     "row": [8, 5]},
    {"label": "faithful", "sentence": "The total has gone over 226.5 in 6 of the Atlanta Hawks' 9 home games this season.",
     "sql": f"SELECT COUNT(*) AS n, SUM(CASE WHEN total_points > 226.5 THEN 1 ELSE 0 END) AS hits {T} AND team = 'Atlanta Hawks' AND is_home = true",
     "row": [9, 6]},
]


def judge(item: dict) -> dict:
    prompt = (f"{stats.SCHEMA_DOC}\n\nThe current season is 2026 for both leagues.\n\nSQL:\n{item['sql']}\n\n"
              f"Result row: {item.get('row')}\n\nSentence: {item['sentence']}")
    try:
        out, usage = llm.generate_json(prompt, SCHEMA, system=RUBRIC, thinking="medium")
        return {**item, "judge": out["verdict"], "issues": out.get("issues", []), "reason": out.get("reason"),
                "tokens": {k: usage.get(k, 0) for k in ("input", "output", "thinking")}}
    except llm.LLMError as exc:
        return {**item, "judge": None, "reason": str(exc)}


def live_trends() -> list[dict]:
    from advantagelab import cardbuilder

    out = []
    for d in cardbuilder.FirestoreStore().trends.stream():
        for v in (d.to_dict().get("verified") or []):
            out.append({"source": "live", "event_id": d.id, "sentence": v["sentence"], "sql": v["sql"], "row": v.get("row")})
    saved = json.loads(V1_FILE.read_text(encoding="utf-8"))
    for g in saved["games"].values():
        for v in g.get("verified") or []:
            out.append({"source": "prompt v1", "sentence": v["sentence"], "sql": v["sql"], "row": v.get("row")})
    return out


def fresh_trends(max_games: int = 6) -> list[dict]:
    """Trends written NOW with the current prompt and checks for the upcoming games (real Gemini, nothing
    saved). This is how a prompt change is measured before it ships."""
    from collections import defaultdict

    from advantagelab import cardbuilder
    from advantagelab.timeutil import now_utc, parse

    cards, _book = cardbuilder.targets(now_utc())
    by_event = defaultdict(list)
    for c in cards:
        by_event[c["event_id"]].append(c)
    dbs, out = {}, []
    for event_id, event_cards in list(by_event.items())[:max_games]:
        first = event_cards[0]
        db = dbs.setdefault(first["sport"], stats.StatsDB.from_saved(first["sport"]))
        season = stats.current_season(first["sport"], parse(first["commence_time"]).astimezone(cardbuilder.ET).date())
        built = cardbuilder.build_trends(cardbuilder._event_info(first), event_cards, db, season)
        src = f"fresh (card v{cardbuilder.CARD_VERSION})"
        out += [{"source": src, "event_id": event_id, "sentence": v["sentence"], "sql": v["sql"], "row": v.get("row")}
                for v in built["verified"]]
        out += [{"source": "fresh dropped", "why": d.get("why"), "sentence": d.get("sentence")} for d in built["dropped"]]
    return out


def summarize(golden: list[dict], live: list[dict]) -> dict:
    scored = [g for g in golden if g["judge"]]
    right = [g for g in scored if g["judge"] == g["label"]]
    caught = [g for g in scored if g["label"] == "unfaithful" and g["judge"] == "unfaithful"]
    false_alarm = [g for g in scored if g["label"] == "faithful" and g["judge"] == "unfaithful"]
    by_src: dict[str, dict] = {}
    for t in live:
        s = by_src.setdefault(t["source"], {"judged": 0, "faithful": 0, "flagged": []})
        if t["judge"]:
            s["judged"] += 1
            s["faithful"] += t["judge"] == "faithful"
            if t["judge"] == "unfaithful":
                s["flagged"].append({"sentence": t["sentence"], "sql": t["sql"], "issues": t["issues"], "reason": t["reason"]})
    return {"calibration": {"examples": len(golden), "judged": len(scored), "accuracy": round(len(right) / len(scored), 3) if scored else None,
                            "mistakes_caught": f"{len(caught)}/{sum(1 for g in golden if g['label'] == 'unfaithful')}",
                            "false_alarms": f"{len(false_alarm)}/{sum(1 for g in golden if g['label'] == 'faithful')}",
                            "wrong": [{"sentence": g["sentence"], "label": g["label"], "judge": g["judge"], "reason": g["reason"]}
                                      for g in scored if g["judge"] != g["label"]]},
            "trends": by_src}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="also write and judge new trends with the current prompt")
    args = ap.parse_args(argv)
    live = live_trends()
    dropped = []
    if args.fresh:
        fresh = fresh_trends()
        dropped = [t for t in fresh if t["source"] == "fresh dropped"]
        live += [t for t in fresh if t["source"] != "fresh dropped"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        golden = list(pool.map(judge, GOLDEN))
        judged = list(pool.map(judge, live))
    out = {"date": date.today().isoformat(), "model": llm.config.GEMINI_MODEL, "summary": summarize(golden, judged),
           "golden": golden, "live": judged, "fresh_dropped_by_checks": dropped}
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"judge_trends_{out['date']}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out["summary"], indent=1))
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
