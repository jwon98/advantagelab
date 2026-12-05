"""Ladder model calibration: are the Market Scout's fair chances right on Kalshi rungs that have settled?

    uv run python -m evals.ladder_calibration

The Market Scout prices Kalshi ladder rungs ("wins by over 7.5", "over 231.5") that no sportsbook offers,
with a normal model around the books' main line (advantagelab/ladder.py). This replays every recorded
sportsbook pull: for each game, the last pull before the start, the Kalshi snapshot taken at the same time,
and the model's fair chance for every rung. Then it scores those against how each rung settled.

  Brier score of the model vs Kalshi's own mid price (the market's view) on the same contracts
  calibration of the model in bins
  the Market Scout rule replayed: buy every rung at 50 cents or more that the model rates positive after
  the fee, and what that would have returned per $1 (with how many games that rests on)

Read-only: snapshots from the bucket. Writes evals/results/ladder_calibration_<date>.json.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from advantagelab import config, kalshi_venue, ladder, oddsmath, snapshots
from advantagelab.candidates import bet_key
from advantagelab.scouts.price import NOT_IN_CONSENSUS
from advantagelab.timeutil import parse

RESULTS = Path(__file__).parent / "results"
FIRST_DAY = date(2026, 12, 4)


def _days(today: date) -> list[str]:
    return [(FIRST_DAY + timedelta(days=k)).isoformat() for k in range((today - FIRST_DAY).days + 1)]


def settled_results(days: list[str], sport: str) -> dict[str, str]:
    out = {}
    for day in days:
        for f in snapshots.list_rows("kalshi", day, sport):
            if f["label"].endswith("_settled"):
                for r in snapshots.read_rows(f["rel"]):
                    if r.get("result") in ("yes", "no"):
                        out[r["market_ticker"]] = r["result"]
    return out


def kalshi_at(day_files: list[dict], hms: str) -> list[dict]:
    """The newest open-market snapshot of each series taken at or before `hms` on that day."""
    latest = {}
    for f in day_files:
        if f["label"].endswith("_settled") or f["hms"] > hms:
            continue
        latest[f["label"]] = f
    rows = []
    for f in latest.values():
        rows += snapshots.read_rows(f["rel"])
    return rows


def samples(today: date) -> list[dict]:
    days = _days(today)
    out = {}
    for sport in config.SPORTS:
        results = settled_results(days, sport)
        if not results:
            continue
        for day in days:
            k_files = snapshots.list_rows("kalshi", day, sport)
            for f in snapshots.list_rows("odds_api", day, sport, "odds_"):
                odds = snapshots.read_rows(f["rel"])
                if not odds:
                    continue
                pulled = parse(odds[0]["ts"])
                krows = kalshi_at(k_files, f["hms"])
                mid = {r["market_ticker"]: (r["yes_bid"] + r["yes_ask"]) / 2 for r in krows
                       if r.get("yes_bid") is not None and r.get("yes_ask") is not None}
                venue = kalshi_venue.venue_rows(odds, krows)
                direct = {bet_key(r["event_id"], r["market"], r["side"], r.get("point"))
                          for r in odds if r["book"] not in NOT_IN_CONSENSUS}
                fairs = ladder.model_fairs(odds + venue, skip=direct)
                for v in venue:
                    if v["market"] not in ("spreads", "totals") or parse(v["commence_time"]) <= pulled:
                        continue
                    key = bet_key(v["event_id"], v["market"], v["side"], v.get("point"))
                    ref = v["venue_ref"]
                    if key not in fairs or ref["ticker"] not in results or ref["ticker"] not in mid:
                        continue
                    yes_mid = mid[ref["ticker"]]
                    sample = {"sport": sport, "event_id": v["event_id"], "ticker": ref["ticker"], "contract": ref["contract"],
                              "bet": key, "pulled_at": odds[0]["ts"], "model": round(fairs[key][0], 4),
                              "kalshi_mid": round(yes_mid if ref["contract"] == "yes" else 1 - yes_mid, 4),
                              "ask": ref["ask"], "fee": ref["fee_per_100"] / 100,
                              "won": int(results[ref["ticker"]] == ref["contract"])}
                    prev = out.get((ref["ticker"], ref["contract"]))
                    if prev is None or prev["pulled_at"] < sample["pulled_at"]:   # the last pull before the start
                        out[(ref["ticker"], ref["contract"])] = sample
    return list(out.values())


def brier(pairs) -> float | None:
    pairs = list(pairs)
    return round(sum((p - y) ** 2 for p, y in pairs) / len(pairs), 4) if pairs else None


def analyze(rows: list[dict]) -> dict:
    yes_side = [r for r in rows if r["contract"] == "yes"]        # each rung once (its NO side mirrors it)
    bins = defaultdict(list)
    for r in yes_side:
        bins[min(9, int(r["model"] * 10))].append(r)
    rule = [r for r in rows if r["ask"] >= config.MARKET_MIN_PRICE
            and oddsmath.ev_per_100(r["model"], oddsmath.kalshi_effective_decimal(r["ask"], 100)) > 0]
    ret = [r["won"] - r["ask"] - r["fee"] for r in rule]
    return {
        "rungs": len(yes_side), "games": len({r["event_id"] for r in rows}),
        "by_sport": {s: len([r for r in yes_side if r["sport"] == s]) for s in sorted({r["sport"] for r in rows})},
        "brier_model": brier((r["model"], r["won"]) for r in yes_side),
        "brier_kalshi_mid": brier((r["kalshi_mid"], r["won"]) for r in yes_side),
        "calibration": [{"bin": f"{b / 10:.1f}-{(b + 1) / 10:.1f}", "n": len(v),
                         "model_avg": round(sum(r["model"] for r in v) / len(v), 3),
                         "kalshi_avg": round(sum(r["kalshi_mid"] for r in v) / len(v), 3),
                         "won_share": round(sum(r["won"] for r in v) / len(v), 3)} for b, v in sorted(bins.items())],
        "market_scout_rule": {"contracts": len(rule), "games": len({r["event_id"] for r in rule}),
                              "won": sum(r["won"] for r in rule),
                              "avg_return_per_dollar": round(sum(ret) / len(ret), 4) if ret else None,
                              "note": "Every qualifying rung, not one per ladder as the Risk Manager picks, so rungs of one "
                                      "game move together. Read the game count, not the contract count, as the sample size."},
    }


def main() -> int:
    rows = samples(date.today())
    out = {"date": date.today().isoformat(), "sd": ladder.SD, **analyze(rows), "samples": rows}
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"ladder_calibration_{out['date']}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "samples"}, indent=1))
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
