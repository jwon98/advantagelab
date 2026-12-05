"""The referee: grades every agent pick after its game, with plain code. No LLM touches a grade.

For each pick in the ledger without a current grade:
1. Result: the final score (The Odds API /scores) → win, loss or push for the bet as logged.
2. Closing line: the last prices we recorded BEFORE the game started. The cutoff is the earlier of the
   scheduled start on the pick and the start time the scores report, so a closing price can never come
   from after tip-off. From those prices:
     clv_price  pick odds vs the same book's closing odds at the same line (pick / close - 1)
     clv_prob   expected return of the pick price using the closing consensus fair chance
   If no book offered the pick's line at close (the line moved), CLV is left empty and the grade says
   so. It is never estimated.
3. Money: flat-stake return per $100 (for ROI) and the profit on the logged paper stake.
4. Calibration inputs: the fair chance at pick time and at close, and the 0/1 outcome (None for a push).

Player props (Props Scout picks, all on Kalshi) are graded from Kalshi's own settlement of the contract,
since we have no free box scores. Their closing line has two parts: clv_price compares the pick price with
Kalshi's last price for the same contract before the start, and clv_prob uses the props model on the
sportsbooks' closing prop pull (only made for games with a prop pick).

Each grade is appended to the ledger (hash-chained like the picks). Raising GRADER_VERSION re-grades
everything with new entries; the old grades stay visible.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timedelta
from statistics import mean

from advantagelab import config, ladder, oddsmath, props, snapshots
from advantagelab.candidates import is_prop
from advantagelab.ledger import Ledger
from advantagelab.scouts.price import SHARP_BOOK, group_lines, line_key
from advantagelab.timeutil import iso, minutes_between, parse

log = logging.getLogger("advantagelab.referee")
GRADER_VERSION = 3          # 2: closing snapshot after the pick's price. 3: ladder-model close for Market Scout picks
# (Player props were added under version 3: they only grade new prop picks, so nothing is re-graded.)
# Hours after the start when a game is usually over (first score check). Later checks follow hourly.
GAME_HOURS = {"basketball_nba": 2.75, "americanfootball_nfl": 3.25}
VOID_AFTER_HOURS = 96       # no final score by then: postponed or cancelled, graded as void (stake back)


# --- pure grading -----------------------------------------------------------------------------------------

def bet_result(market: str, side: str, point: float | None, home: str, away: str,
               home_score: int, away_score: int) -> str:
    """win, loss or push for one bet, from the final score."""
    if market == "totals":
        total = home_score + away_score
        diff = (total - point) if side == "Over" else (point - total)
    else:
        if side == home:
            own, opp = home_score, away_score
        elif side == away:
            own, opp = away_score, home_score
        else:
            raise ValueError(f"{side!r} is neither team ({home} vs {away})")
        diff = own - opp + (point if market == "spreads" else 0)
    return "win" if diff > 0 else "loss" if diff < 0 else "push"


def closing_line(odds_rows: list[dict], pick: dict, start: datetime, after: datetime | None = None) -> dict:
    """The pick's market at the last snapshot before `start`. Empty fair/venue prices if the line moved.

    `after` is when the pick's own price was recorded. A closing snapshot at or before it would just repeat
    the pick's price (CLV would be our own edge estimate, not a market verdict), so it doesn't count.
    """
    before = [r for r in odds_rows if r["event_id"] == pick["event_id"] and parse(r["ts"]) < start]
    if not before:
        return {"at": None, "note": "No prices were recorded before the start"}
    last = max(r["ts"] for r in before)
    if after is not None and parse(last) <= after:
        return {"at": None, "fair_prob": None, "sharp_prob": None, "venue_price_decimal": None, "books": 0,
                "note": "No prices were recorded between the pick and the start, so there's no closing line"}
    rows = [r for r in before if r["ts"] == last]
    out = {"at": last, "minutes_before_start": round(minutes_between(last, start), 1),
           "fair_prob": None, "sharp_prob": None, "venue_price_decimal": None, "books": 0, "note": ""}
    key_row = {"market": pick["market"], "side": pick["side"], "point": pick["point"], "home_team": pick["home_team"]}
    books = group_lines(rows).get((pick["event_id"], pick["market"], line_key(key_row)))
    if not books and pick.get("scout") == "market":
        # a Kalshi ladder rung no sportsbook offers: the same model, on the books' closing main line
        center = ladder.centers(rows).get((pick["event_id"], pick["market"]))
        if center:
            out.update(fair_prob=ladder.fair(center, pick["side"], pick["point"]), books=len(center.books),
                       note=f"Closing fair chance from the ladder model on the books' closing main line ({center.line:g})")
            return out
    if not books:
        lines = Counter(line_key(r) for r in rows if r["market"] == pick["market"])
        main = lines.most_common(1)[0][0] if lines else None
        out["note"] = (f"The line moved: no book offered {pick['bet']} at close"
                       + (f" (main line then: {main:+g} for {pick['home_team']})" if main is not None and pick["market"] == "spreads"
                          else f" (main line then: {main:g})" if main is not None else ""))
        return out
    no_vig = {}
    for book, sides in books.items():
        names = sorted(sides)
        no_vig[book] = dict(zip(names, oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])))
    out["books"] = len(books)
    out["fair_prob"] = mean(nv[pick["side"]] for nv in no_vig.values())
    out["sharp_prob"] = no_vig[SHARP_BOOK][pick["side"]] if SHARP_BOOK in no_vig else None
    venue = books.get(pick["venue"], {}).get(pick["side"])
    out["venue_price_decimal"] = venue["price_decimal"] if venue else None
    if pick["venue"] == "kalshi":
        out["note"] = "Kalshi's own closing price isn't checked yet. CLV uses the sportsbook closing consensus"
    elif not venue:
        out["note"] = f"{config.BOOK_NAMES.get(pick['venue'], pick['venue'])} had no price for this bet at close"
    return out


def scores_for_pick(pick: dict, result: dict) -> tuple[int, int]:
    """(home score, away score) in the pick's home/away order. Refuses a score row for other teams."""
    teams = (result.get("home_team"), result.get("away_team"))
    if teams == (pick["home_team"], pick["away_team"]):
        return result["home_score"], result["away_score"]
    if teams == (pick["away_team"], pick["home_team"]):      # listed the other way round (neutral site)
        return result["away_score"], result["home_score"]
    raise ValueError(f"Score row is for {teams[1]} at {teams[0]}, "
                     f"but the pick is for {pick['away_team']} at {pick['home_team']}")


def settle(bet: dict, result: dict) -> tuple[str, int, int]:
    """(win/loss/push, home score, away score) for any bet: an agent pick or a user's mock bet.

    `bet` needs market, side, point, home_team, away_team, venue and (for Kalshi) venue_ref.contract.
    """
    home_score, away_score = scores_for_pick(bet, result)
    res = bet_result(bet["market"], bet["side"], bet["point"], bet["home_team"], bet["away_team"],
                     home_score, away_score)
    contract = (bet.get("venue_ref") or {}).get("contract")
    if res == "push" and bet["venue"] == "kalshi" and bet["market"] == "h2h" and contract:
        # Kalshi has no push: on a tie every "team wins" contract settles NO.
        res = "win" if contract == "no" else "loss"
    return res, home_score, away_score


def grade_pick(entry: dict, result: dict, odds_rows: list[dict], now: datetime) -> dict:
    pick = entry["body"]
    start = parse(pick["commence_time"])
    if result.get("commence_time"):
        start = min(start, parse(result["commence_time"]))
    res, home_score, away_score = settle(pick, result)
    won = {"win": True, "loss": False, "push": None}[res]
    d = pick["price_decimal"]
    close = closing_line(odds_rows, pick, start, after=parse(pick["priced_at"]) if pick.get("priced_at") else None)
    clv_price = d / close["venue_price_decimal"] - 1 if close.get("venue_price_decimal") else None
    clv_prob = close["fair_prob"] * d - 1 if close.get("fair_prob") else None
    return {
        "pick_seq": entry["seq"], "bet_key": pick["bet_key"], "event_id": pick["event_id"], "sport": pick["sport"],
        "scout": pick["scout"], "venue": pick["venue"], "market": pick["market"], "bet": pick["bet"],
        "result": res, "home_score": home_score, "away_score": away_score,
        "price_decimal": d, "stake": pick["stake"], "profit": round(oddsmath.profit(pick["stake"], d, won), 2),
        "return_per_100": {"win": 100 * (d - 1), "loss": -100.0, "push": 0.0}[res],
        "fair_prob_at_pick": pick["fair_prob"], "fair_prob_at_close": close.get("fair_prob"),
        "outcome": None if won is None else int(won),
        "clv_price": clv_price, "clv_prob": clv_prob, "close": close,
        "scores_at": result.get("ts"), "graded_at": iso(now), "grader_version": GRADER_VERSION,
    }


# --- player props (settled by Kalshi) -------------------------------------------------------------------

def prop_ticker(bet: dict) -> str | None:
    """The Kalshi contract that settles a prop bet: its own on Kalshi, else the same line's rung on Kalshi
    (a sportsbook's Over 24.5 settles like Kalshi's "25+")."""
    if bet.get("venue") == "kalshi":
        return (bet.get("venue_ref") or {}).get("ticker")
    return bet.get("settle_ticker")


def settle_prop(bet: dict, settled: dict | None) -> str | None:
    """win / loss / void from Kalshi's settled market row for the bet's contract. None while not settled."""
    if not settled:
        return None
    result = (settled.get("result") or "").lower()
    contract = ((bet.get("venue_ref") or {}).get("contract") if bet.get("venue") == "kalshi"
                else "yes" if bet.get("side") == "Over" else "no")
    if result in ("yes", "no") and contract in ("yes", "no"):
        return "win" if result == contract else "loss"
    if settled.get("status") in ("settled", "finalized") or result:
        return "void"           # settled without a yes or no (e.g. the market was voided)
    return None


def prop_closing(pick: dict, start: datetime, book_rows: list[dict], kalshi_rows: list[dict],
                 after: datetime | None = None) -> dict:
    """Closing prices for a prop pick: Kalshi's last price for the contract before the start, and the props
    model's fair chance on the sportsbooks' last prop pull before the start (after the pick)."""
    out = {"at": None, "fair_prob": None, "venue_price_decimal": None, "books": 0, "note": ""}
    notes = []
    ref = pick.get("venue_ref") or {}
    close_k = [r for r in kalshi_rows if r.get("market_ticker") == ref.get("ticker") and parse(r["ts"]) < start
               and (after is None or parse(r["ts"]) > after)]
    if close_k:
        last = max(close_k, key=lambda r: r["ts"])
        ask = last.get("yes_ask") if ref.get("contract") == "yes" else last.get("no_ask")
        if ask and 0 < ask < 1:
            out["venue_price_decimal"] = oddsmath.kalshi_effective_decimal(ask, 100)
            out["kalshi_at"] = last["ts"]
    else:
        notes.append("No Kalshi price was recorded between the pick and the start")
    before = [r for r in book_rows if parse(r["ts"]) < start and (after is None or parse(r["ts"]) > after)]
    if before:
        last_ts = max(r["ts"] for r in before)
        rows = [r for r in before if r["ts"] == last_ts]
        me = {"event_id": pick["event_id"], "market": pick["market"], "player": pick.get("player"),
              "side": pick["side"], "point": pick["point"], "book": "kalshi"}
        info = props.fairs(rows + [me]).get(pick["bet_key"])
        if info:
            out.update(at=last_ts, minutes_before_start=round(minutes_between(last_ts, start), 1),
                       fair_prob=info["fair"], books=len(info["books"]))
            notes.append(f"Closing fair chance from the sportsbooks' prop lines ({info['source']})")
        else:
            notes.append("The sportsbooks no longer listed this player at close")
    else:
        notes.append("No sportsbook prop prices were recorded between the pick and the start")
    out["note"] = ". ".join(notes)
    return out


def grade_prop_pick(entry: dict, settled: dict, book_rows: list[dict], kalshi_rows: list[dict], now: datetime) -> dict:
    pick = entry["body"]
    res = settle_prop(pick, settled)
    won = {"win": True, "loss": False}.get(res)
    d = pick["price_decimal"]
    close = prop_closing(pick, parse(pick["commence_time"]), book_rows, kalshi_rows,
                         after=parse(pick["priced_at"]) if pick.get("priced_at") else None)
    return {
        "pick_seq": entry["seq"], "bet_key": pick["bet_key"], "event_id": pick["event_id"], "sport": pick["sport"],
        "scout": pick["scout"], "venue": pick["venue"], "market": pick["market"], "bet": pick["bet"],
        "player": pick.get("player"), "result": res, "home_score": None, "away_score": None,
        "kalshi_result": settled.get("result"),
        "price_decimal": d, "stake": pick["stake"],
        "profit": round(oddsmath.profit(pick["stake"], d, won), 2) if res != "void" else 0.0,
        "return_per_100": {"win": 100 * (d - 1), "loss": -100.0, "void": 0.0}[res],
        "fair_prob_at_pick": pick["fair_prob"], "fair_prob_at_close": close.get("fair_prob"),
        "outcome": None if won is None else int(won),
        "clv_price": d / close["venue_price_decimal"] - 1 if close.get("venue_price_decimal") else None,
        "clv_prob": close["fair_prob"] * d - 1 if close.get("fair_prob") else None, "close": close,
        "settled_at": settled.get("settlement_ts"), "graded_at": iso(now), "grader_version": GRADER_VERSION,
    }


def void_grade(entry: dict, now: datetime) -> dict:
    pick = entry["body"]
    return {
        "pick_seq": entry["seq"], "bet_key": pick["bet_key"], "event_id": pick["event_id"], "sport": pick["sport"],
        "scout": pick["scout"], "venue": pick["venue"], "market": pick["market"], "bet": pick["bet"],
        "result": "void", "price_decimal": pick["price_decimal"], "stake": pick["stake"], "profit": 0.0,
        "return_per_100": 0.0, "outcome": None, "clv_price": None, "clv_prob": None,
        "note": f"No final score {VOID_AFTER_HOURS} hours after the start (postponed or cancelled?)",
        "graded_at": iso(now), "grader_version": GRADER_VERSION,
    }


# --- loading data -----------------------------------------------------------------------------------------

def _days(start: datetime, before: int, after: int, now: datetime) -> list[str]:
    days = [(start + timedelta(days=k)).strftime("%Y-%m-%d") for k in range(-before, after + 1)]
    return [d for d in days if d <= now.strftime("%Y-%m-%d")]


def load_event_odds(sport: str, event_id: str, start: datetime, now: datetime) -> list[dict]:
    """Every sportsbook row we recorded for this game (pick-window and closing pulls)."""
    rows = []
    for day in _days(start, 2, 0, now):
        for f in snapshots.list_rows("odds_api", day, sport, "odds_"):
            rows += [r for r in snapshots.read_rows(f["rel"]) if r.get("event_id") == event_id]
    return rows


def load_results(sport: str, starts: list[datetime], now: datetime) -> dict[str, dict]:
    """event_id → the latest completed score row, from saved /scores snapshots."""
    days = sorted({d for s in starts for d in _days(s, 0, 3, now)})
    out = {}
    for day in days:
        for f in snapshots.list_rows("odds_api", day, sport, "scores"):
            for r in snapshots.read_rows(f["rel"]):
                if is_final(r):
                    out[r["event_id"]] = r
    return out


def load_prop_settlements(sport: str, starts: list[datetime], now: datetime) -> dict[str, dict]:
    """Kalshi market ticker → its settled row, for the prop series, from the hourly settled snapshots."""
    from advantagelab.kalshi_venue import PROP_SERIES

    days = sorted({d for s in starts for d in _days(s, 0, 4, now)})
    out = {}
    for day in days:
        for f in snapshots.list_rows("kalshi", day, sport):
            series = f["label"].rsplit("_", 1)[0]
            if f["label"].endswith("_settled") and series in PROP_SERIES:
                for r in snapshots.read_rows(f["rel"]):
                    if r.get("market_ticker"):
                        out[r["market_ticker"]] = r
    return out


def load_prop_prices(pick: dict, start: datetime, now: datetime) -> tuple[list[dict], list[dict]]:
    """(sportsbook prop rows for the pick's game, Kalshi rows for its contract), before the start."""
    from advantagelab.kalshi_venue import SERIES_OF_PROP

    book_rows, kalshi_rows = [], []
    series = SERIES_OF_PROP.get(pick["market"])
    ticker = (pick.get("venue_ref") or {}).get("ticker")
    picked = parse(pick["priced_at"]) if pick.get("priced_at") else start - timedelta(days=1)
    for day in _days(start, 1, 0, now):
        for f in snapshots.list_rows("odds_api", day, pick["sport"], "props_"):
            if f["label"].endswith(pick["event_id"]):
                book_rows += [r for r in snapshots.read_rows(f["rel"]) if r.get("player") == pick.get("player")]
        # Kalshi: only the last snapshot before the start is needed (one every 5 minutes)
        files = [f for f in snapshots.list_rows("kalshi", day, pick["sport"], f"{series}_open")
                 if picked < datetime.strptime(f"{day} {f['hms']}", "%Y-%m-%d %H%M%S").replace(tzinfo=start.tzinfo) < start]
        if files:
            kalshi_rows = [r for r in snapshots.read_rows(files[-1]["rel"]) if r.get("market_ticker") == ticker] or kalshi_rows
    return book_rows, kalshi_rows


def is_final(r: dict) -> bool:
    return bool(r.get("completed")) and r.get("home_score") is not None and r.get("away_score") is not None


# --- the run ----------------------------------------------------------------------------------------------

def pending_picks(ledger: Ledger) -> list[dict]:
    latest = ledger.latest_grades()
    return [e for e in ledger.picks()
            if e["seq"] not in latest or latest[e["seq"]]["body"].get("grader_version", 0) < GRADER_VERSION]


def run(now: datetime, results: dict[str, dict] | None = None, ledger: Ledger | None = None,
        odds_loader=load_event_odds, which: str = "all", settlements: dict[str, dict] | None = None,
        prop_prices=load_prop_prices) -> dict:
    """Grade every pick whose game has a final score (props: whose Kalshi contract has settled).
    `results` (event_id → score row) and `settlements` (ticker → settled row) skip loading.
    `which`: "all", "games" or "props"."""
    ledger = ledger or Ledger()
    pending = [e for e in pending_picks(ledger)
               if which == "all" or (which == "props") == is_prop(e["body"].get("market"))]
    report = {"at": iso(now), "pending": len(pending), "graded": [], "voided": [], "waiting": 0, "errors": []}
    if not pending:
        return report
    games = [e for e in pending if not is_prop(e["body"].get("market"))]
    prop_picks = [e for e in pending if is_prop(e["body"].get("market"))]
    if results is None:
        results = {}
        for sport in {e["body"]["sport"] for e in games}:
            starts = [parse(e["body"]["commence_time"]) for e in games if e["body"]["sport"] == sport]
            results.update(load_results(sport, starts, now))
    if settlements is None:
        settlements = {}
        for sport in {e["body"]["sport"] for e in prop_picks}:
            starts = [parse(e["body"]["commence_time"]) for e in prop_picks if e["body"]["sport"] == sport]
            settlements.update(load_prop_settlements(sport, starts, now))
    for e in sorted(pending, key=lambda x: x["seq"]):
        pick = e["body"]
        start = parse(pick["commence_time"])
        if is_prop(pick.get("market")):
            try:
                settled = settlements.get(prop_ticker(pick))
                if settle_prop(pick, settled) and now > start:
                    book_rows, kalshi_rows = prop_prices(pick, start, now)
                    g = grade_prop_pick(e, settled, book_rows, kalshi_rows, now)
                    ledger.append_grade(g, now)
                    report["graded"].append({"seq": e["seq"], "bet": pick["bet"], "result": g["result"],
                                             "profit": g["profit"], "clv_prob": g["clv_prob"]})
                elif now - start > timedelta(hours=VOID_AFTER_HOURS):
                    ledger.append_grade({**void_grade(e, now), "note": f"Kalshi hadn't settled it {VOID_AFTER_HOURS} hours after the start"}, now)
                    report["voided"].append({"seq": e["seq"], "bet": pick["bet"]})
                else:
                    report["waiting"] += 1
            except Exception as exc:  # noqa: BLE001
                log.exception("Grading prop pick %s failed", e["seq"])
                report["errors"].append({"seq": e["seq"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})
            continue
        result = results.get(pick["event_id"])
        try:
            if result and is_final(result):
                odds = odds_loader(pick["sport"], pick["event_id"], start, now)
                g = grade_pick(e, result, odds, now)
                ledger.append_grade(g, now)
                report["graded"].append({"seq": e["seq"], "bet": pick["bet"], "result": g["result"],
                                         "profit": g["profit"], "clv_prob": g["clv_prob"]})
            elif now - start > timedelta(hours=VOID_AFTER_HOURS):
                ledger.append_grade(void_grade(e, now), now)
                report["voided"].append({"seq": e["seq"], "bet": pick["bet"]})
            else:
                report["waiting"] += 1
        except Exception as exc:  # noqa: BLE001  one bad pick never blocks the rest
            log.exception("Grading pick %s failed", e["seq"])
            report["errors"].append({"seq": e["seq"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})
    return report


def summary(report: dict) -> str:
    return (f"{len(report['graded'])} graded, {len(report['voided'])} voided, {report['waiting']} waiting"
            + (f", {len(report['errors'])} errors" if report["errors"] else ""))


def main() -> int:
    """Grade from saved scores only (no paid calls): uv run python -m advantagelab.referee"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    rep = run(datetime.now().astimezone())
    print(f"Referee at {rep['at']}: {summary(rep)}")
    for g in rep["graded"]:
        clv = "n/a" if g["clv_prob"] is None else f"{g['clv_prob'] * 100:+.1f}%"
        print(f"  #{g['seq']} {g['bet']}: {g['result']}, profit ${g['profit']:+.2f}, CLV {clv}")
    for err in rep["errors"]:
        print(f"  #{err['seq']} failed: {err['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
