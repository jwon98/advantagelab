"""Card faithfulness on the live cards: what the number checks caught, and an independent re-check.

    uv run python -m evals.card_faithfulness

Reads every card and trend the collector job has written (Firestore, read-only). Reports:
  - how many points each agent (Advocate, Skeptic, Editor) had dropped, and why
  - how often the Editor's output failed and the card fell back to the checked points
  - a re-check: every pro, con and summary shown on a stored card is checked again against the card's own
    stored facts, with the same rules. A shown point that fails would mean the guardrail leaked.
  - trends: how many SQL trend candidates were verified (re-run, numbers filled by code) or dropped, and why
  - tokens and seconds per card, for the cost estimate
Writes evals/results/card_faithfulness_<date>.json.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from statistics import mean, median

from advantagelab import cardbuilder

RESULTS = Path(__file__).parent / "results"


def reason_kind(why: str) -> str:
    """Group drop reasons: 'the number 61 isn't in the cited facts (F3)' → 'number not in the cited facts'."""
    why = why or ""
    for pattern, kind in [(r"isn't in the (cited )?facts", "number not in the cited facts"),
                          (r"banned wording", "banned wording"), (r"cites no fact", "cites no fact"),
                          (r"too long", "too long"), (r"^empty", "empty"), (r"literal number|number in the template", "number written into a trend"),
                          (r"read-only|not allowed|refused", "SQL refused (not read-only)"), (r"too few|sample", "sample too small"),
                          (r"failed", "model call failed"), (r"predict", "predicts the game")]:
        if re.search(pattern, why, re.I):
            return kind
    return why[:60] or "unknown"


def recheck(card: dict) -> list[str]:
    """Problems with what the card shows, using the card's own stored facts."""
    facts = {f["id"]: f for f in card.get("facts") or []}
    problems = []
    for side in ("pros", "cons"):
        for p in card.get(side) or []:
            why = cardbuilder.check_point(p, facts)
            if why:
                problems.append(f"{side}: {p.get('text')!r}: {why}")
    if card.get("summary"):
        why = cardbuilder.check_summary(card["summary"], facts)
        if why:
            problems.append(f"summary: {card['summary']!r}: {why}")
    return problems


def analyze(cards: list[dict], trends: list[dict]) -> dict:
    dropped = defaultdict(Counter)
    shown = Counter()
    leaks = []
    for c in cards:
        for d in c.get("dropped") or []:
            dropped[d.get("agent", "?")][reason_kind(d.get("why"))] += 1
        shown["pros"] += len(c.get("pros") or [])
        shown["cons"] += len(c.get("cons") or [])
        shown["summaries"] += 1 if c.get("summary") else 0
        leaks += [f"{c.get('bet')}: {p}" for p in recheck(c)]
    t_ver, t_drop, rerun = 0, Counter(), Counter()
    for t in trends:
        t_ver += len(t.get("verified") or [])
        for v in t.get("verified") or []:
            rerun[bool(v.get("rerun_matched"))] += 1
        for d in t.get("dropped") or []:
            t_drop[reason_kind(d.get("why"))] += 1
    debate = [{k: sum((a or {}).get(k, 0) for name, a in (c.get("usage") or {}).items() if name != "trend")
               for k in ("input", "output", "thinking")} for c in cards]
    trend_runs = [c["usage"]["trend"] for c in cards if (c.get("usage") or {}).get("trend")]
    per_card = {k: round(mean(u[k] for u in debate)) for k in ("input", "output", "thinking")} if debate else {}
    per_trend = {k: round(mean((t or {}).get(k, 0) for t in trend_runs)) for k in ("input", "output", "thinking")}         if trend_runs else {}
    seconds = [c["seconds"] for c in cards if c.get("seconds") is not None]
    return {
        "cards": len(cards), "by_kind": dict(Counter(c.get("kind") for c in cards)),
        "points_shown": dict(shown), "points_dropped": {a: dict(v) for a, v in dropped.items()},
        "points_dropped_total": sum(sum(v.values()) for v in dropped.values()),
        "editor_fallbacks": sum(1 for c in cards if not c.get("editor_used")),
        "recheck_problems": leaks,
        "trends": {"events": len(trends), "verified": t_ver, "dropped": dict(t_drop),
                   "dropped_total": sum(t_drop.values()), "rerun_matched": dict(rerun)},
        "tokens_per_card_debate": per_card, "tokens_per_game_trends": per_trend,
        "seconds_per_card": {"median": median(seconds), "max": max(seconds)} if seconds else {},
    }


def main() -> int:
    store = cardbuilder.FirestoreStore()
    cards = [d.to_dict() for d in store.cards.stream()]
    trends = [d.to_dict() for d in store.trends.stream()]
    out = {"date": date.today().isoformat(), **analyze(cards, trends)}
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"card_faithfulness_{out['date']}.json"
    path.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps(out, indent=1, default=str))
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
