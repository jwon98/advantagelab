"""Props Scout results split at the Dec 6 model fix, with a check of what the fix would have changed.

The first props model gave players without their own ladder of lines a width borrowed from other players
(a fixed share of their average). For low-count stats that width was too narrow, so it saw edges that
weren't there. On Dec 6 (evals/hillclimb.md, round 6) the borrowed width became k·sqrt(average), and a model price
that disagrees with a sportsbook on the exact line by more than 5 points gives no fair chance at all.

The ledger is append-only, so the picks the first model made stay in it and are graded like any other. The first
model is retired (scoreboard.RETIRED): its picks don't count in the agents' record. This module shows them apart:

  before    picks priced before FIX_AT, by the first model
  after     picks priced from FIX_AT on, by the fixed model

and re-prices every "before" pick with the fixed model, on the same stored sportsbook pull the pick used, at
the same Kalshi price. A pick the fixed model would also have made (estimated edge between MIN_EDGE and
MAX_EDGE) is "kept", any other is "dropped". If the dropped picks did worse than the kept ones, the fix
removed the right picks. The before picks are a closed set, so the re-pricing runs once and is saved as
derived/props_refit.json. Every number here comes from stored prices and Kalshi's settlements.
"""

from __future__ import annotations

import logging

from advantagelab import config, oddsmath, props, snapshots
from advantagelab.candidates import bet_key
from advantagelab.timeutil import iso, parse

log = logging.getLogger("advantagelab.propsfix")
REFIT_REL = "derived/props_refit.json"
REFIT_VERSION = 1
FIX_AT = "2026-12-06T21:10:00Z"          # the first collector run on the fixed model
FIX_DAY = "Dec 6"


def period(pick: dict) -> str:
    """'before' or 'after' the fix, by when the pick was priced."""
    return "after" if parse(pick["priced_at"]) >= parse(FIX_AT) else "before"


def _pull_rows(pick: dict, cache: dict) -> list[dict] | None:
    """The sportsbook prop rows of the newest prop pull for this game at or before the pick's price time."""
    day = pick["priced_at"][:10]
    key = (day, pick["sport"])
    if key not in cache:
        cache[key] = snapshots.list_rows("odds_api", day, pick["sport"], label_prefix="props_")
    hms = parse(pick["priced_at"]).strftime("%H%M%S")
    files = [f for f in cache[key] if f["label"].endswith(pick["event_id"]) and f["hms"] <= hms]
    return snapshots.read_rows(files[-1]["rel"]) if files else None


def reprice(pick: dict, rows: list[dict]) -> dict:
    """The fixed model's view of one earlier pick, at the pick's own Kalshi price."""
    venue = {"event_id": pick["event_id"], "market": pick["market"], "player": pick["player"],
             "side": pick["side"], "point": pick["point"], "book": "kalshi", "sport": pick["sport"]}
    info = props.fairs([*rows, venue]).get(bet_key(pick["event_id"], pick["market"], pick["side"],
                                                   pick["point"], pick["player"]))
    if not info:
        return {"verdict": "dropped", "fixed_fair": None, "fixed_ev_per_100": None,
                "why": "no fair chance: the model disagreed with a sportsbook on this exact line, or the line "
                       "was outside the range the books cover"}
    ev = oddsmath.ev_per_100(info["fair"], pick["price_decimal"])
    if ev < 100 * config.MIN_EDGE:
        why = f"estimated edge {ev:+.2f} per $100, under the minimum"
    elif ev > 100 * config.MAX_EDGE:
        why = f"estimated edge {ev:+.2f} per $100, too big to trust"
    else:
        why = f"estimated edge {ev:+.2f} per $100"
    kept = 100 * config.MIN_EDGE <= ev <= 100 * config.MAX_EDGE
    return {"verdict": "kept" if kept else "dropped", "fixed_fair": round(info["fair"], 4),
            "fixed_ev_per_100": round(ev, 2), "why": why}


def rebuild(entries: list[dict], now) -> dict:
    """Re-price every props pick from before the fix and save the result."""
    cache: dict = {}
    picks = {}
    for e in entries:
        p = e["body"]
        if e["kind"] != "pick" or p["scout"] != "props" or period(p) != "before":
            continue
        rows = _pull_rows(p, cache)
        if rows is None:
            picks[str(e["seq"])] = {"verdict": "unknown", "why": "the price pull for this pick wasn't found"}
            continue
        picks[str(e["seq"])] = {**reprice(p, rows), "old_fair": p["fair_prob"], "old_ev_per_100": p["ev_per_100"]}
    doc = {"version": REFIT_VERSION, "built_at": iso(now), "fix_at": FIX_AT, "picks": picks}
    snapshots.save_json(REFIT_REL, doc)
    return doc


def rebuild_safely(state: dict, now) -> dict | None:
    """Once (the before picks never change), or again when REFIT_VERSION changes. Called by the collector."""
    if (state.get("props_refit") or {}).get("version") == REFIT_VERSION:
        return None
    from advantagelab import feed

    try:
        doc = rebuild(feed.ledger_entries(), now)
    except Exception as exc:                          # never let this stop a collector run
        log.exception("props refit failed")
        return {"error": str(exc)}
    counts = {v: sum(1 for p in doc["picks"].values() if p["verdict"] == v) for v in ("kept", "dropped", "unknown")}
    state["props_refit"] = {"version": REFIT_VERSION, "built_at": doc["built_at"], **counts}
    return counts


def load() -> dict | None:
    doc = snapshots.load_json(REFIT_REL)
    return doc if doc and doc.get("version") == REFIT_VERSION else None


def view(items: list[dict], refit: dict | None, summarize) -> dict | None:
    """The Scoreboard's props section. items: scoreboard.agent_items for one sport filter.
    summarize: scoreboard.summarize (passed in to avoid a circular import)."""
    mine = [i for i in items if i["scout"] == "props"]
    if not mine:
        return None
    verdicts = (refit or {}).get("picks", {})
    groups = {
        "before": [i for i in mine if i["period"] == "before"],
        "kept": [i for i in mine if (verdicts.get(str(i["seq"])) or {}).get("verdict") == "kept"],
        "dropped": [i for i in mine if (verdicts.get(str(i["seq"])) or {}).get("verdict") == "dropped"],
        "after": [i for i in mine if i["period"] == "after"],
    }
    labels = {"before": f"First model, retired {FIX_DAY}", "kept": "First model, and the fixed one agrees",
              "dropped": "First model, and the fixed one drops it", "after": f"Fixed model ({FIX_DAY} on)"}
    rows = []
    for key, group in groups.items():
        graded = [i for i in group if i["status"] == "graded"]
        row = summarize(graded, f"props:{key}", labels[key], "agent")
        row["open"] = sum(1 for i in group if i["status"] == "open")
        row["picks"] = len(group)
        row["profit"] = round(sum(i["profit"] for i in graded), 2)
        rows.append(row)
    dropped = [{"seq": i["seq"], "bet": i["bet"], "result": i["result"], **verdicts[str(i["seq"])]}
               for i in groups["dropped"]]
    return {"fix_at": FIX_AT, "refit_ready": refit is not None, "rows": rows,
            "dropped": sorted(dropped, key=lambda d: d["seq"])}


def main() -> int:
    """Rebuild now (reads the bucket and the ledger): uv run python -m advantagelab.propsfix"""
    from advantagelab import feed

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    doc = rebuild(feed.ledger_entries(), snapshots.now_utc())
    for seq, p in sorted(doc["picks"].items(), key=lambda kv: int(kv[0])):
        print(f"#{seq} {p['verdict']}: {p['why']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
