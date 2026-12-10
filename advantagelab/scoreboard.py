"""The scoreboard: how the agents' picks did, next to simple ways of betting. All graded by code.

Three parts:
1. Agents. Every ledger pick with its latest grade, by scout and sport: record, return per $100 with a
   95% interval, closing line value (CLV), and a Brier check of the fair chance against the picked price.
2. Baselines. Built from every finished game we recorded, whether or not an agent picked anything. For each
   game and bet type we take the main line at the last pick-window pull before the start, the consensus
   fair chance (no-vig, averaged across books), and the best price at the US sportsbooks we track. Then:
     random side    a coin flip between the two sides (the average of both sides' returns)
     favorite       the moneyline side with the higher fair chance
     best price card  the side with the better expected value: what the feed's "Best price" card shows
   The same rows give the calibration check: does the fair chance match how often things happen?
3. You. A user's saves vs passes (flat $100 at the price on the card) and their mock bets.
4. Pick'em. The Pick'em Scout's PrizePicks 2-pick entries (pickem.view): record, return per $100, and whether
   its legs hit as often as their fair chances said, against the 57.7% each leg needs.
5. Props before and after the Dec 6 model fix (propsfix.view). The main table shows the Props Scout as two
   rows, its first model and the fixed one, so the picks of a model we know was wrong don't pass for the
   current scout's record.

The baselines need every odds file and every final score, so the collector job rebuilds them after new
final scores arrive and saves derived/benchmark.json. The app only reads that file. Every number here comes
from recorded prices and final scores. None is written by a language model.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from math import sqrt
from statistics import mean, stdev

from advantagelab import config, oddsmath, propsfix, snapshots
from advantagelab.candidates import describe_bet
from advantagelab.ledger import verify_entries
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines
from advantagelab.timeutil import iso, parse

log = logging.getLogger("advantagelab.scoreboard")
BENCH_REL = "derived/benchmark.json"
BENCH_VERSION = 1
FIRST_DAY = date(2026, 12, 4)           # the first day with sportsbook prices
Z95 = 1.96
MIN_BOOKS = 2                            # books behind a fair chance (the same floor as the feed's best cards)
CAL_BINS = [(0.0, 0.3), (0.3, 0.45), (0.45, 0.55), (0.55, 0.7), (0.7, 1.0)]
STRATEGIES = {
    "best_card": "Best price card side",
    "favorite": "Always the favorite",
    "random": "Random side",
}
SCOUT_NAMES = {"price": "Price agent (outlier prices)", "market": "Market agent (longshot bias)",
               "logic": "Logic agent (linked markets)", "forecaster": "Forecaster (model)",
               "props": "Props agent (player props)", "pickem": "Pick'em agent (PrizePicks 2-pick)",
               "props_v1": "Props agent, first model (retired Dec 6)"}
# Models taken out of service. The props agent's first model saw edges that weren't there (evals/hillclimb.md,
# round 6). Its picks stay in the ledger (it can't be edited) and in its own Scoreboard section, but not in the
# agents' record: the picks came from a known bug, not from the strategy. They broke about even, so leaving them
# out makes the record look worse, not better.
RETIRED = {"props_v1"}


# --- small statistics ------------------------------------------------------------------------------------

def interval(values: list[float]) -> dict:
    """Mean with a normal-approximation 95% interval. No interval below 2 values."""
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": None, "low": None, "high": None}
    m = mean(values)
    if n < 2:
        return {"n": 1, "mean": m, "low": None, "high": None}
    half = Z95 * stdev(values) / sqrt(n)
    return {"n": n, "mean": m, "low": m - half, "high": m + half}


def summarize(items: list[dict], key: str, label: str, kind: str) -> dict:
    """One scoreboard row. items: {return_per_100, clv_prob (or None), result (or None)}."""
    clvs = [100 * i["clv_prob"] for i in items if i.get("clv_prob") is not None]
    results = Counter(i.get("result") for i in items)
    return {
        "key": key, "label": label, "kind": kind, "n": len(items),
        "wins": results["win"], "losses": results["loss"], "pushes": results["push"],
        "roi": interval([i["return_per_100"] for i in items]),
        "clv": interval(clvs),
        "beat_close": (sum(1 for c in clvs if c > 0) / len(clvs)) if clvs else None,
    }


def calibration(rows: list[dict]) -> dict:
    """Fair chance vs how often it happened, in bins. Each market counts once in the Brier score."""
    scored = [r for r in rows if r.get("outcome") is not None and r.get("fair_prob") is not None]
    bins = []
    for lo, hi in CAL_BINS:
        inside = [r for r in scored if lo <= r["fair_prob"] < hi or (hi == 1.0 and r["fair_prob"] == 1.0)]
        bins.append({"low": lo, "high": hi, "n": len(inside),
                     "predicted": mean(r["fair_prob"] for r in inside) if inside else None,
                     "actual": mean(r["outcome"] for r in inside) if inside else None})
    seen, one_side = set(), []
    for r in sorted(scored, key=lambda r: (r["event_id"], r["market"], r["side"])):
        if (r["event_id"], r["market"]) not in seen:          # the other side has the same Brier score
            seen.add((r["event_id"], r["market"]))
            one_side.append(r)
    return {"bins": bins, "markets": len(one_side),
            "brier": oddsmath.brier([r["fair_prob"] for r in one_side], [r["outcome"] for r in one_side])
            if one_side else None,
            "brier_coin_flip": 0.25}


# --- baselines from recorded prices -------------------------------------------------------------------------

def _start(rows: list[dict], result: dict) -> datetime:
    start = parse(rows[0]["commence_time"])
    if result.get("commence_time"):
        start = min(start, parse(result["commence_time"]))
    return start


def _pick_snapshot(rows: list[dict], start: datetime) -> tuple[str | None, list[dict]]:
    """The last pick-window pull before the start (any pull if there was no pick-window one)."""
    pre = [r for r in rows if parse(r["ts"]) < start]
    picks = [r for r in pre if r.get("pull") == "pick"] or pre
    if not picks:
        return None, []
    last = max(r["ts"] for r in picks)
    return last, [r for r in picks if r["ts"] == last]


def bench_rows(odds_rows: list[dict], results: dict[str, dict]) -> list[dict]:
    """One row per side of the main line, for every finished game and bet type we have prices for."""
    from advantagelab import referee

    by_event: dict[str, list[dict]] = defaultdict(list)
    for r in odds_rows:
        if r["event_id"] in results and r.get("book") != "kalshi":
            by_event[r["event_id"]].append(r)
    out = []
    for event_id, rows in by_event.items():
        res = results[event_id]
        try:
            referee.scores_for_pick(rows[0], res)          # the score row must be for these two teams
        except ValueError as exc:
            log.warning("Skipping %s in the baselines: %s", event_id, exc)
            continue
        start = _start(rows, res)
        at, snap = _pick_snapshot(rows, start)
        if not snap:
            continue
        lines_by_market: dict[str, list] = defaultdict(list)
        for (_e, market, line), books in group_lines(snap).items():
            consensus = {b: s for b, s in books.items() if b not in NOT_IN_CONSENSUS and len(s) == 2}
            bettable = sum(1 for b in books if b in config.BETTABLE_BOOKS)
            lines_by_market[market].append(((len(consensus), bettable), line, books, consensus))
        for market, options in lines_by_market.items():
            (n_cons, _n_bet), line, books, consensus = max(options, key=lambda o: o[0])
            if n_cons < MIN_BOOKS:
                continue
            fair: dict[str, list[float]] = defaultdict(list)
            for sides in consensus.values():
                names = sorted(sides)
                for name, p in zip(names, oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])):
                    fair[name].append(p)
            for side, probs in sorted(fair.items()):
                offers = [(s[side], b) for b, s in books.items() if b in config.BETTABLE_BOOKS and side in s]
                if not offers:
                    continue
                row, venue = max(offers, key=lambda o: (o[0]["price_decimal"], o[1]))
                bet = {"event_id": event_id, "market": market, "side": side, "point": row.get("point"),
                       "home_team": row["home_team"], "away_team": row["away_team"], "venue": venue,
                       "bet": describe_bet(market, side, row.get("point"))}
                result, home_score, away_score = referee.settle(bet, res)
                d, f = row["price_decimal"], mean(probs)
                close = referee.closing_line(rows, bet, start, after=parse(at))
                won = {"win": 1, "loss": 0, "push": None}[result]
                out.append({
                    **bet, "sport": row["sport"], "commence_time": row["commence_time"], "line": line,
                    "priced_at": at, "price_decimal": d, "price_american": round(oddsmath.decimal_to_american(d)),
                    "books": len(consensus), "fair_prob": f, "implied_prob": 1 / d,
                    "ev_per_100": oddsmath.ev_per_100(f, d), "result": result, "outcome": won,
                    "return_per_100": {"win": 100 * (d - 1), "loss": -100.0, "push": 0.0}[result],
                    "home_score": home_score, "away_score": away_score,
                    "close_fair_prob": close.get("fair_prob"),
                    "clv_prob": close["fair_prob"] * d - 1 if close.get("fair_prob") else None,
                })
    return out


def strategies(rows: list[dict]) -> dict[str, list[dict]]:
    """The baseline bets, one per game and bet type (favorite: moneylines only)."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["event_id"], r["market"])].append(r)
    out = {k: [] for k in STRATEGIES}
    for (event_id, market), sides in sorted(groups.items()):
        if len(sides) != 2:
            continue
        clvs = [s["clv_prob"] for s in sides]
        out["random"].append({"event_id": event_id, "market": market, "sport": sides[0]["sport"], "result": None,
                              "return_per_100": mean(s["return_per_100"] for s in sides),
                              "clv_prob": mean(clvs) if None not in clvs else None})
        out["best_card"].append(max(sides, key=lambda s: (s["ev_per_100"], s["side"])))
        if market == "h2h":
            out["favorite"].append(max(sides, key=lambda s: (s["fair_prob"], s["side"])))
    return out


# --- building the baselines file (collector job) -----------------------------------------------------------

def _days(now: datetime) -> list[str]:
    n = (now.date() - FIRST_DAY).days
    return [(FIRST_DAY + timedelta(days=k)).isoformat() for k in range(max(0, n) + 1)]


def rebuild(now: datetime) -> dict:
    """Read every odds pull, final score and pipeline review we saved, and write derived/benchmark.json."""
    odds, results = [], {}
    pulls, prices = 0, 0
    reviews = []
    for day in _days(now):
        for sport in config.SPORTS:
            for f in snapshots.list_rows("odds_api", day, sport, "scores"):
                for r in snapshots.read_rows(f["rel"]):
                    if r.get("completed") and r.get("home_score") is not None and r.get("away_score") is not None:
                        results[r["event_id"]] = {**r, "sport": r.get("sport") or sport}
            for f in snapshots.list_rows("odds_api", day, sport, "odds_"):
                rows = snapshots.read_rows(f["rel"])
                odds += rows
                if f["label"] == "odds_pick":
                    pulls += 1
                    prices += len(rows)
            for f in snapshots.list_rows("pipeline", day, sport):
                reviews += snapshots.read_rows(f["rel"])
    rows = bench_rows(odds, results)
    rules = Counter(rule for r in reviews if r.get("outcome") == "rejected" for rule in r.get("rules_failed", []))
    doc = {
        "version": BENCH_VERSION, "built_at": iso(now), "first_day": FIRST_DAY.isoformat(),
        "rows": rows,
        "results": {eid: {k: r.get(k) for k in ("sport", "commence_time", "home_team", "away_team", "home_score",
                                                "away_score", "completed")}
                    for eid, r in results.items()},
        "activity": {"pick_pulls": pulls, "prices_checked": prices,
                     "candidates": sum(1 for r in reviews if r.get("outcome") in ("rejected", "pick")),
                     "passed": sum(1 for r in reviews if r.get("outcome") == "pick"),
                     "rejected_by_rule": dict(rules.most_common())},
    }
    snapshots.save_json(BENCH_REL, doc)
    games = len({r["event_id"] for r in rows})
    return {"games": games, "rows": len(rows), "finals": len(results), "pick_pulls": pulls}


def rebuild_safely(now: datetime) -> dict:
    try:
        return rebuild(now)
    except Exception as exc:  # noqa: BLE001  the collector must never fail because of the scoreboard
        log.exception("Rebuilding the baselines failed")
        return {"error": f"{exc.__class__.__name__}: {exc}"[:300]}


def load() -> dict | None:
    doc = snapshots.load_json(BENCH_REL)
    return doc if doc and doc.get("version") == BENCH_VERSION else None


# --- the page ---------------------------------------------------------------------------------------------

def agent_items(entries: list[dict]) -> list[dict]:
    """Every pick with its latest grade (None while the game is pending)."""
    grades = {}
    for e in entries:
        if e["kind"] == "grade":
            grades[e["body"]["pick_seq"]] = e["body"]
    out = []
    for e in entries:
        if e["kind"] != "pick":
            continue
        p, g = e["body"], grades.get(e["seq"])
        is_props = p["scout"] == "props"
        status = "open" if g is None else "void" if g["result"] == "void" else "graded"
        group = "props_v1" if is_props and propsfix.period(p) == "before" else p["scout"]
        out.append({
            "seq": e["seq"], "logged_at": e["logged_at"], "hash": e["hash"][:12], "status": status,
            "scout": p["scout"], "period": propsfix.period(p) if is_props else None,
            "group": group, "retired": group in RETIRED,
            "sport": p["sport"], "market": p["market"], "bet": p["bet"],
            "player": p.get("player"), "venue": p["venue"], "venue_name": config.BOOK_NAMES.get(p["venue"], p["venue"]),
            "price_american": p["price_american"], "price_decimal": p["price_decimal"],
            "commence_time": p["commence_time"], "home_team": p["home_team"], "away_team": p["away_team"],
            "ev_per_100": p["ev_per_100"], "fair_prob": p["fair_prob"], "stake": p["stake"],
            "result": g["result"] if g else None, "outcome": g.get("outcome") if g else None,
            "return_per_100": g["return_per_100"] if g else None, "profit": g["profit"] if g else None,
            "clv_prob": g.get("clv_prob") if g else None,
            "close_note": (g.get("close") or {}).get("note") if g else None,
        })
    return out


def _agent_rows(items: list[dict]) -> list[dict]:
    """One row per live agent plus their total. A retired model's picks stay in the ledger and on the page, but
    they don't count toward the agents' record (their own section shows them)."""
    items = [i for i in items if not i["retired"]]
    graded = [i for i in items if i["status"] == "graded"]
    rows = []
    groups = sorted({i["group"] for i in items})
    for s in groups:
        mine = [i for i in graded if i["group"] == s]
        row = summarize(mine, f"scout:{s}", SCOUT_NAMES.get(s, s), "agent")
        row["open"] = sum(1 for i in items if i["group"] == s and i["status"] == "open")
        row["profit"] = round(sum(i["profit"] for i in mine), 2)
        rows.append(row)
    if len(groups) != 1:
        row = summarize(graded, "agents", "All agent picks", "agent")
        row["open"] = sum(1 for i in items if i["status"] == "open")
        row["profit"] = round(sum(i["profit"] for i in graded), 2)
        rows.insert(0, row)
    return rows


def _agent_brier(items: list[dict]) -> dict | None:
    scored = [i for i in items if i["status"] == "graded" and i["outcome"] is not None and not i["retired"]]
    if not scored:
        return None
    outcomes = [i["outcome"] for i in scored]
    return {"n": len(scored),
            "fair": oddsmath.brier([i["fair_prob"] for i in scored], outcomes),
            "price": oddsmath.brier([1 / i["price_decimal"] for i in scored], outcomes)}


def _you(swipes: list[dict], bets: list[dict], results: dict[str, dict]) -> dict:
    from advantagelab import mockbets, referee

    graded = {"save": [], "pass": []}
    for s in swipes:
        c = s.get("card") or {}
        r = results.get(c.get("event_id"))
        if not r or s.get("action") not in graded:
            continue
        try:
            res, _h, _a = referee.settle({**c, "venue_ref": None}, r)
        except (ValueError, KeyError):
            continue
        d = c["price_decimal"]
        graded[s["action"]].append({"result": res, "clv_prob": None,
                                    "return_per_100": {"win": 100 * (d - 1), "loss": -100.0, "push": 0.0}[res]})
    settled = [b for b in bets if b.get("status") == "settled" and b.get("result") != "void"]
    return {
        "saves": summarize(graded["save"], "saves", "Cards you saved", "you"),
        "passes": summarize(graded["pass"], "passes", "Cards you passed", "you"),
        "swipes": len(swipes), "waiting": sum(1 for s in swipes if (s.get("card") or {}).get("event_id") not in results),
        "mock_bets": mockbets.summary(bets),
        "mock_roi": summarize([{"result": b["result"], "clv_prob": None,
                                "return_per_100": 100 * b["profit"] / b["stake"]} for b in settled],
                              "mock", "Your mock bets (per $100)", "you"),
    }


LOGIC_CHECKS = {"ladder": "A line and a harder line", "game_spread": "Wins vs wins by more",
                "pair": "The two teams"}


def logic_view(doc: dict | None, entries: list[dict]) -> dict | None:
    """The Logic Scout's tally (derived/logic.json) and every contradiction it logged to the ledger."""
    arbs = [{"seq": e["seq"], "logged_at": e["logged_at"], "hash": e["hash"][:12], "sport": e["body"].get("sport"),
             "check": e["body"]["check"], "legs": e["body"]["legs"], "cost": e["body"]["cost"],
             "profit": e["body"]["profit"], "contracts": e["body"].get("contracts")}
            for e in entries if e["kind"] == "arb"]
    if not doc and not arbs:
        return None
    doc = doc or {}
    last = (doc.get("last_by_source") or {}).get("sweep") or doc.get("last") or {}
    stats = last.get("stats") or {}
    checks = [{"check": c, "label": label, "pairs": stats.get(c, {}).get("pairs", 0),
               "crossed": stats.get(c, {}).get("crossed", 0), "arbs": stats.get(c, {}).get("arbs", 0),
               "tightest": (doc.get("tightest") or {}).get(c)} for c, label in LOGIC_CHECKS.items()]
    closest = min((c["tightest"] for c in checks if c["tightest"]), key=lambda t: t["margin"], default=None)
    return {
        "since": doc.get("since"), "runs": doc.get("runs", 0), "by_source": doc.get("by_source", {}),
        "pair_checks": sum((doc.get("pairs") or {}).values()),
        "crossed": sum((doc.get("crossed") or {}).values()), "found": sum((doc.get("arbs") or {}).values()),
        "last": {"at": last.get("at"), "source": last.get("source"), "markets": last.get("markets", 0),
                 "ladders": last.get("ladders", 0), "pairs": sum(c["pairs"] for c in checks),
                 "crossed": sum(c["crossed"] for c in checks), "arbs": sum(c["arbs"] for c in checks)},
        "checks": checks, "closest": closest, "logged": arbs,
    }


def view(entries: list[dict], bench: dict | None, swipes: list[dict], bets: list[dict], now: datetime,
         logic: dict | None = None, pickem_tally: dict | None = None, props_refit: dict | None = None) -> dict:
    """Everything the Scoreboard tab shows, for "all" and for each sport."""
    from advantagelab import forecaster, pickem

    items = agent_items(entries)
    rows = (bench or {}).get("rows", [])
    strat = strategies(rows)
    by_sport = {}
    for sport in ["all", *config.SPORTS]:
        keep = (lambda x: True) if sport == "all" else (lambda x, s=sport: x["sport"] == s)
        mine = [i for i in items if keep(i)]
        table = _agent_rows(mine) if mine else [{**summarize([], "agents", "Agent picks", "agent"), "open": 0, "profit": 0.0}]
        for key, label in STRATEGIES.items():
            table.append(summarize([x for x in strat[key] if keep(x)], key, label, "baseline"))
        by_sport[sport] = {"rows": table, "calibration": calibration([r for r in rows if keep(r)]),
                           "agent_brier": _agent_brier(mine),
                           "forecaster": forecaster.view(entries, (bench or {}).get("results", {}), sport),
                           "games": len({r["event_id"] for r in rows if keep(r)}),
                           "props_fix": propsfix.view(mine, props_refit, summarize)}
    check = verify_entries(entries)
    recent = sorted(items, key=lambda i: -i["seq"])      # every pick: the page groups them by game day
    return {
        "generated_at": iso(now),
        "sports": [{"key": "all", "name": "All sports"}] + [{"key": k, "name": v["label"]} for k, v in config.SPORTS.items()],
        "by_sport": by_sport,
        "ledger": {"ok": check["ok"], "entries": check["entries"], "head": (check["head"] or "")[:12],
                   "problem": check["problem"], "picks": len(items),
                   "open": sum(1 for i in items if i["status"] == "open")},
        "picks": recent,
        "baselines": {"built_at": (bench or {}).get("built_at"), "first_day": (bench or {}).get("first_day"),
                      "activity": (bench or {}).get("activity")},
        "you": _you(swipes, bets, (bench or {}).get("results", {})),
        "logic": logic_view(logic, entries),
        "pickem": pickem.view(entries, pickem_tally),
    }


def main() -> int:
    """Rebuild the baselines now (reads the bucket when SNAPSHOT_BUCKET is set): uv run python -m advantagelab.scoreboard"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print(rebuild(snapshots.now_utc()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
