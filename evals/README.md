# Evals

These scripts measure the agents with real Gemini (`gemini-3.8-flash` on Vertex AI) and real data. They
need Application Default Credentials (`gcloud auth application-default login`), and some read the
Cloud Storage bucket or Firestore (read-only). The offline tests in `tests/` are separate and need no
keys: `uv run pytest -q`.

Each script writes its full output (every query, verdict and token count) to
`evals/results/<name>_<date>.json` and prints a summary. The results are committed, and
DESIGN.md section 3 sums them up, and [hillclimb.md](hillclimb.md) has the eight
before-and-after rounds.

| Script | Question it answers | Data | Cost per run |
|---|---|---|---|
| `ask_eval.py` | Does each Ask question become a query that returns the right result, every time? | Synthetic record (`fixture.py`) + real game results | ~$0.17 (k = 3) |
| `card_faithfulness.py` | What did the number checks drop on the live cards, and did anything wrong get shown? | Live cards in Firestore | Free (no model calls) |
| `judge_trends.py` | Does each trend sentence say what its SQL computed? | Golden examples + live trends (+ fresh ones) | ~$0.10, ~$0.17 with `--fresh` |
| `ladder_calibration.py` | Are the Market agent's fair chances right on Kalshi rungs that settled? | Snapshots in the bucket | Free (no model calls) |

## Ask eval: gold set, pass@1, pass@k, pass^k

```powershell
uv run python -m evals.ask_eval --k 3 --label v2                  # all 32 questions, 3 runs each
uv run python -m evals.ask_eval --k 3 --label try --only q01 h3   # a few questions
uv run python -m evals.ask_eval --rescore evals\results\ask_v1_2026-12-04.json   # re-score, no model calls
```

- `ask_gold.json` has 32 questions: 20 standard, 6 harder (joins, date filters, your own table, empty
  results), 3 on who played (made-up players, p1–p3) and 3 the agent must decline (a prediction, betting advice, someone else's bets). Each
  answerable question has hand-written gold SQL and a scoring mode (`set`, `top`, `scalar`, `contains`).
- `fixture.py` builds the database the questions run on: real NBA and NFL results
  (`data/team_games_2025_2026.json`) plus a seeded, made-up record of picks, baselines, mock bets and
  swipes for a test user, and three made-up players in `player_games`. It's synthetic and deterministic, so the gold answers never change.
- The real Ask pipeline runs (`advantagelab/ask.py`). Scoring is code, not a model: the agent's result
  must hold the gold values. Numbers match within 0.005, and a share may come back as a percent.
- pass@1 is the share of runs that pass. pass@k is the share of questions with at least one passing run.
  pass^k is the share of questions where all k runs pass (consistency).

## Card faithfulness

```powershell
uv run python -m evals.card_faithfulness
```

Counts the points each agent had dropped by the number checks, and why. Then it re-checks every pro,
con and summary that was shown against the card's own stored facts. A shown point that fails would mean
the guardrail leaked. Also reports trend checks and tokens per card.

## Trend judge (model as a judge)

```powershell
uv run python -m evals.judge_trends            # golden examples + stored trends
uv run python -m evals.judge_trends --fresh    # also writes new trends with the current prompt (nothing saved)
```

The judge reads the SQL, the result row and the sentence against a written rubric (subject, filters,
statistic, no overclaiming). It first grades 12 hand-labeled golden examples, 6 with a planted mistake,
so its accuracy there shows how far to trust it. It runs at "medium" reasoning.

## Ladder calibration

```powershell
uv run python -m evals.ladder_calibration
```

For every Kalshi ladder rung that settled, it takes the model's fair chance at the last sportsbook pull
before the start and compares it with how the rung settled: Brier score of the model vs Kalshi's own mid
price, calibration bins, and the Market agent rule replayed. It reports nothing until games have settled
after a recorded pull. Dec 11 run (`results/ladder_calibration_2026-12-11.json`): 2,431 rungs in 44 games,
Brier 0.1598 for the model vs 0.1595 for Kalshi's mid price. The rule replayed on every qualifying rung
(not one per ladder) lost 3.0% per dollar over 513 contracts in 42 games.
