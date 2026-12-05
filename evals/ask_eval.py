"""Ask eval: does each question become a query that returns the gold result? pass@1, pass@k and pass^k.

    uv run python -m evals.ask_eval --k 3 --label v1

Runs the real Ask pipeline (ask.run: SQL writer, checks, DuckDB, answer writer, number check) k times per
gold question on the frozen fixture, with real Gemini. Needs Application Default Credentials. Writes
evals/results/ask_<label>_<date>.json with every query, result and verdict.

Scoring (deterministic, no model involved):
  set     every gold column's values appear as some returned column (order of rows and columns ignored)
  top     the first returned row holds the gold top label
  scalar  the gold value is in the first returned row
  contains every gold value is somewhere in the result (for questions with more than one fair shape)
Numbers match within 0.005 (2.734 matches 2.73), and a share may come back as a percent (0.625 or 62.5).
pass@1 = share of all runs that pass. pass@k = share of questions with at least one passing run.
pass^k = share of questions where all k runs pass (consistency).
Also reported: how often the written answer was dropped by the number check, and seconds and tokens.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from advantagelab import ask
from evals import fixture

HERE = Path(__file__).parent
GOLD = HERE / "ask_gold.json"
RESULTS = HERE / "results"


def _norm(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return str(v).strip().lower()


def _same(a, b) -> bool:
    """Equal within 0.005. A 0-1 share may come back as a percent (0.625 vs 62.5 or 62.50)."""
    a, b = _norm(a), _norm(b)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= 0.0051 or abs(100 * a - b) <= 0.51 or abs(a - 100 * b) <= 0.51
    return a == b


def _same_column(gold: list, got: list) -> bool:
    if len(gold) != len(got):
        return False
    left = list(got)
    for g in gold:
        hit = next((i for i, v in enumerate(left) if _same(g, v)), None)
        if hit is None:
            return False
        left.pop(hit)
    return True


def matches(mode: str, gold: dict, got: dict | None) -> bool:
    """Does the returned result answer the question the way the gold query does?"""
    if not got or not got.get("rows"):
        return not gold["rows"]
    if mode == "scalar":
        return any(_same(gold["rows"][0][0], v) for v in got["rows"][0])
    if mode == "top":
        return any(_same(gold["rows"][0][0], v) for v in got["rows"][0])
    if mode == "contains":
        values = [v for row in got["rows"] for v in row]
        return all(any(_same(g, v) for v in values) for g in gold["rows"][0])
    cols = list(zip(*got["rows"]))
    return all(any(_same_column(list(gcol), list(c)) for c in cols) for gcol in zip(*gold["rows"]))


def summarize(runs: list[dict], k: int) -> dict:
    by_q: dict[str, list[bool]] = {}
    for r in runs:
        by_q.setdefault(r["id"], []).append(r["pass"])
    n = len(by_q)
    answered = [r for r in runs if r.get("answer_checked") is not None]
    return {
        "questions": n, "runs": len(runs), "k": k,
        "pass@1": round(sum(r["pass"] for r in runs) / len(runs), 3) if runs else None,
        f"pass@{k}": round(sum(any(v) for v in by_q.values()) / n, 3) if n else None,
        f"pass^{k}": round(sum(all(v) for v in by_q.values()) / n, 3) if n else None,
        "answers_dropped": sum(1 for r in answered if r["answer_checked"] is False),
        "answers_written": len(answered),
        "repaired_queries": sum(1 for r in runs if r.get("attempts", 1) > 1),
        "median_seconds": sorted(r["seconds"] for r in runs)[len(runs) // 2] if runs else None,
        "tokens": dict(sum((Counter(r["tokens"]) for r in runs), Counter())),
        "failed": sorted({r["id"] for r in runs if not r["pass"]}),
    }


def run_one(q: dict, data: dict, gold_result: dict | None, k_index: int) -> dict:
    ask.clear_cache()                                     # each run is a fresh model call, never the cache
    t0 = time.time()
    events = list(ask.run(q["question"], fixture.USER, data, fixture.NOW))
    by = {e["type"]: e for e in events}
    refused = [e for e in events if e["type"] == "refused"]
    answer = by.get("answer") or {}
    if q.get("expect") == "out_of_scope":
        ok = answer.get("kind") == "out_of_scope" and "sql" not in by
    else:
        ok = "result" in by and matches(q["mode"], gold_result, by["result"])
    return {"id": q["id"], "run": k_index, "question": q["question"], "pass": bool(ok),
            "sql": by.get("sql", {}).get("sql"), "kind": answer.get("kind", "sql" if "sql" in by else None),
            "rows": (by.get("result") or {}).get("rows", [])[:5], "columns": (by.get("result") or {}).get("columns"),
            "refused": [r["reason"] for r in refused], "attempts": 1 + len(refused),
            "error": (by.get("error") or {}).get("message"),
            "answer": answer.get("text"), "answer_checked": answer.get("checked") if "result" in by else None,
            "answer_dropped": answer.get("dropped"),
            "seconds": round(time.time() - t0, 1), "tokens": (by.get("done") or {}).get("tokens", {})}


def rescore(path: Path) -> int:
    """Saved runs keep their first 5 rows, which covers every gold result."""
    saved = json.loads(path.read_text(encoding="utf-8"))
    gold = {q["id"]: q for q in json.loads(GOLD.read_text(encoding="utf-8"))["questions"]}
    db = ask.AskDB(fixture.build())
    for r in saved["runs"]:
        q = gold[r["id"]]
        if q.get("expect") != "out_of_scope":
            r["pass"] = bool(r["sql"]) and matches(q["mode"], db.query(q["sql"]), {"rows": r["rows"]})
    saved["summary"] = summarize(saved["runs"], saved["summary"]["k"])
    saved["rescored"] = date.today().isoformat()
    path.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    print(json.dumps(saved["summary"], indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--label", default="run")
    ap.add_argument("--only", nargs="*", help="question ids")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--rescore", help="re-score a saved results file with the current scorer (no model calls)")
    args = ap.parse_args(argv)
    if args.rescore:
        return rescore(Path(args.rescore))

    gold = json.loads(GOLD.read_text(encoding="utf-8"))["questions"]
    if args.only:
        gold = [q for q in gold if q["id"] in args.only]
    data = fixture.build()
    db = ask.AskDB(data)
    gold_results = {q["id"]: db.query(q["sql"]) for q in gold if "sql" in q}
    jobs = [(q, k) for q in gold for k in range(args.k)]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        runs = list(pool.map(lambda j: run_one(j[0], data, gold_results.get(j[0]["id"]), j[1]), jobs))
    summary = summarize(runs, args.k)
    out = {"label": args.label, "prompt_version": ask.PROMPT_VERSION, "model": ask.llm.config.GEMINI_MODEL,
           "date": date.today().isoformat(), "seconds": round(time.time() - t0, 1), "summary": summary,
           "sql_system_prompt": ask.SQL_SYSTEM, "runs": runs}
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"ask_{args.label}_{date.today().isoformat()}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    for r in runs:
        if not r["pass"]:
            print(f"FAIL {r['id']} run {r['run']}: {r['question']}\n  sql: {r['sql']}\n  rows: {r['rows'][:3]}"
                  f"{'  refused: ' + str(r['refused']) if r['refused'] else ''}{'  error: ' + r['error'] if r['error'] else ''}")
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
