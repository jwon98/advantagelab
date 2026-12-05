"""The feed: cards for one user, built from saved prices (no paid calls) and the agents' ledger.

Two kinds of card:
- "edge": an agent pick from the ledger whose game hasn't started, re-priced at the user's own books.
  If the best price at their books no longer clears their minimum edge, the card says the edge is gone.
- "best": one card per upcoming game and bet type: the line most of the user's books offer, and the
  side with the better expected value at their books. Usually that value is a small loss (the books'
  cut), and the card says so plainly. Every card can be mock-bet.

Every number on a card comes from code: prices from snapshots, fair chances from the sportsbook
consensus, stakes from oddsmath. Nothing here is written by an LLM.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from advantagelab import config, oddsmath, snapshots
from advantagelab.candidates import bet_key as make_bet_key
from advantagelab.candidates import is_prop
from advantagelab.ledger import Ledger
from advantagelab.quotes import QuoteBook
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines
from advantagelab.timeutil import parse

CACHE_SECONDS = 60
SCOUT_TAGS = {"price": "Outlier price", "market": "Longshot bias", "logic": "Linked markets", "forecaster": "Model",
              "props": "Player prop"}


def bet_type(market: str) -> str:
    """The feed's bet-type filter: player props share one switch."""
    return "props" if is_prop(market) else market


def league(sport: str) -> str:
    return config.SPORTS.get(sport, {}).get("label", sport)


def _card_base(q: dict, user_books: list[str], book: QuoteBook, now: datetime) -> dict:
    d, fair = q["price_decimal"], q["fair_prob"]
    others = [book.quote(q["bet_key"], v, now) for v in user_books]
    others = sorted((o for o in others if o), key=lambda o: -o["price_decimal"])
    return {
        "sport": q["sport"], "league": league(q["sport"]), "event_id": q["event_id"],
        "home_team": q["home_team"], "away_team": q["away_team"], "commence_time": q["commence_time"],
        "market": q["market"], "side": q["side"], "point": q["point"], "player": q.get("player"),
        "settle_ticker": q.get("settle_ticker"), "bet": q["bet"], "bet_key": q["bet_key"],
        "venue": q["venue"], "venue_name": q["venue_name"], "venue_ref": q.get("venue_ref"),
        "price_decimal": d, "price_american": q["price_american"], "priced_at": q["priced_at"],
        "age_minutes": q["age_minutes"], "fair_prob": fair, "market_fair_prob": fair, "implied_prob": 1 / d,
        "fair_source": q.get("fair_source"), "fair_note": q.get("fair_note"),
        "ev_per_100": q["ev_per_100"], "prob_lose": None if fair is None else 1 - fair,
        "books": [{"venue": o["venue"], "venue_name": o["venue_name"], "price_american": o["price_american"],
                   "price_decimal": o["price_decimal"], "age_minutes": o["age_minutes"]} for o in others],
    }


def edge_cards(book: QuoteBook, picks: list[dict], settings: dict, now: datetime) -> list[dict]:
    cards = []
    for e in picks:
        p = e["body"]
        if (parse(p["commence_time"]) <= now or p["sport"] not in settings["sports"]
                or bet_type(p["market"]) not in settings["markets"]):
            continue
        q = book.best(p["bet_key"], settings["books"], now)
        logged = {"seq": e["seq"], "logged_at": e["logged_at"], "venue": p["venue"],
                  "venue_name": config.BOOK_NAMES.get(p["venue"], p["venue"]), "price_american": p["price_american"],
                  "ev_per_100": p["ev_per_100"], "fair_prob": p["fair_prob"], "stake": p["stake"],
                  "hash": e["hash"][:12]}
        tag = SCOUT_TAGS.get(p["scout"], p["scout"])
        if q is None:
            continue          # none of the user's books offers this bet now
        card = {"id": f"pick-{e['seq']}", "kind": "edge", "tag": tag, "scout": p["scout"], "pick": logged,
                "pick_seq": e["seq"], **_card_base(q, settings["books"], book, now)}
        if p["scout"] == "forecaster":
            # Its edge is against its own chance, so re-price with that, not with the books' consensus.
            card.update(fair_prob=p["fair_prob"], prob_lose=1 - p["fair_prob"], fair_source="forecaster",
                        fair_note=p.get("method"), ev_per_100=oddsmath.ev_per_100(p["fair_prob"], card["price_decimal"]))
        ev = card["ev_per_100"]
        card["edge_gone"] = ev is None or ev / 100 < settings["min_edge"]
        if card["edge_gone"]:
            same = book.quote(p["bet_key"], p["venue"], now)
            what = "Edge gone" if ev is None or ev <= 0 else "Edge now under your minimum"
            if same and same["price_american"] != p["price_american"]:
                card["edge_note"] = (f"{what}: the line moved from {p['price_american']:+d} to "
                                     f"{same['price_american']:+d} at {logged['venue_name']}")
            else:
                card["edge_note"] = f"{what} at your books: the best price there no longer clears your minimum"
            card["stake"] = None
        else:
            card["stake"] = oddsmath.paper_stake(card["fair_prob"], card["price_decimal"], config.PAPER_BANKROLL,
                                                 config.KELLY_FRACTION, config.STAKE_CAP)
        cards.append(card)
    return cards


def best_cards(book: QuoteBook, settings: dict, now: datetime, skip_bet_keys: set[str]) -> list[dict]:
    """One card per (game, bet type): the main line at the user's books, the side worth more there."""
    user_books = set(settings["books"])
    by_market: dict[tuple, list[dict]] = defaultdict(list)
    for r in book.rows:
        if (r["sport"] in settings["sports"] and r["market"] in settings["markets"]
                and parse(r["commence_time"]) > now):
            by_market[(r["event_id"], r["market"])].append(r)
    cards = []
    for (event_id, market), rows in by_market.items():
        groups = group_lines(rows)
        coverage = Counter()
        for (_e, _m, line), books in groups.items():
            n_user = sum(1 for b in books if b in user_books)
            n_consensus = sum(1 for b in books if b not in NOT_IN_CONSENSUS)
            if n_user and n_consensus >= 2:
                coverage[line] = (n_user, n_consensus)
        if not coverage:
            continue
        line = max(coverage, key=lambda k: coverage[k])
        sides = next(iter(groups[(event_id, market, line)].values()))
        options = []
        for side, r in sides.items():
            q = book.best(make_bet_key(event_id, market, side, r.get("point")), settings["books"], now)
            if q and q["ev_per_100"] is not None:
                options.append(q)
        if not options:
            continue
        q = max(options, key=lambda o: o["ev_per_100"])
        if q["bet_key"] in skip_bet_keys:
            continue
        card = {"id": f"best-{event_id}-{market}", "kind": "best", "tag": "Best price", "scout": None,
                "pick": None, "pick_seq": None, "edge_gone": False, "stake": None,
                **_card_base(q, settings["books"], book, now)}
        card["other_side"] = next(({"bet_key": o["bet_key"], "bet": o["bet"]} for o in options if o is not q), None)
        cards.append(card)
    return cards


def build(book: QuoteBook, picks: list[dict], settings: dict, now: datetime, swiped: set[str],
          history: dict | None = None) -> list[dict]:
    edges = [c for c in edge_cards(book, picks, settings, now) if c["id"] not in swiped]
    best = []
    if settings.get("show_best", True):
        skip = {c["bet_key"] for c in edges}
        best = [c for c in best_cards(book, settings, now, skip) if c["id"] not in swiped]
    edges.sort(key=lambda c: (c["edge_gone"], -(c["ev_per_100"] or -999)))
    best.sort(key=lambda c: -(c["ev_per_100"] or -999))
    cards = edges + best
    for c in cards:
        c["history"] = history_for(history or {}, c["bet_key"], settings["books"])
    return cards


def attach_forecasts(cards: list[dict], entries: list[dict]) -> None:
    """Each card whose game has a forecast gets the Forecaster's chance for that exact bet (details sheet)."""
    from advantagelab import forecaster

    fcs = forecaster.stored(entries)
    for c in cards:
        fc = fcs.get(c["event_id"])
        if not fc:
            c["forecast"] = None
            continue
        c["forecast"] = {"event_id": fc["event_id"], "seq": fc.get("seq"), "forecast_at": fc["forecast_at"],
                         "bet_chance": forecaster.chance(fc, c["market"], c["side"], c["point"]),
                         "home_win_prob": fc["home_win_prob"], "consistent": fc.get("consistent")}


def attach_writeups(cards: list[dict], writeups: dict[str, dict]) -> None:
    """Each card gets the card builder's words for its exact bet, but only if the agents saw the same book and
    price the card shows. Words are written for all US books, so a user with fewer books, or a price that moved
    since, can show a different best price, and pros and cons about another price would mislead. Then, and when
    there are no words for the bet (another side or line), the card still gets the game's trend for that bet
    type, because a trend is about the teams, not the price."""
    trend_by = {}
    for key, w in writeups.items():
        event_id, market = key.split("|")[:2]
        if w.get("trend") and (event_id, market) not in trend_by:
            trend_by[(event_id, market)] = w["trend"]
    for c in cards:
        w = writeups.get(c["bet_key"])
        if w and (w.get("venue"), w.get("price_american")) == (c["venue"], c["price_american"]):
            c["writeup"] = w
            continue
        trend = (w or {}).get("trend") or trend_by.get((c["event_id"], c["market"]))
        if not w and not trend:
            c["writeup"] = None
            continue
        c["writeup"] = {"summary": None, "trend": trend, "pros": [], "cons": [], "trend_note": None,
                        "written_at": w.get("written_at") if w else None, "other_side": not w,
                        "other_price": None if not w else {"venue_name": w.get("venue_name"),
                                                           "price_american": w.get("price_american")}}


# --- price history for the small line chart ------------------------------------------------------------

def history_for(history: dict, bet_key: str, books: list[str]) -> list[dict]:
    """[{at, fair_prob, best_american}] for one bet across our sportsbook pulls, oldest first."""
    out = []
    for point in history.get(bet_key, []):
        prices = {v: d for v, d in point["prices"].items() if v in books}
        best = max(prices.values()) if prices else None
        out.append({"at": point["at"], "fair_prob": point["fair_prob"],
                    "best_american": round(oddsmath.decimal_to_american(best)) if best else None})
    return out


def load_history(now: datetime, days: int = 2) -> dict[str, list[dict]]:
    """bet_key → per sportsbook pull: the consensus fair chance and each book's price."""
    hist: dict[str, list[dict]] = defaultdict(list)
    for sport in config.SPORTS:
        files = []
        for k in range(days, -1, -1):
            files += snapshots.list_rows("odds_api", (now - timedelta(days=k)).strftime("%Y-%m-%d"), sport, "odds_")
        for f in files:
            rows = snapshots.read_rows(f["rel"])
            if not rows:
                continue
            at = rows[0]["ts"]
            for (event_id, market, _line), books in group_lines(rows).items():
                no_vig = {}
                for b, sides in books.items():
                    names = sorted(sides)
                    no_vig[b] = dict(zip(names, oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])))
                for side in next(iter(books.values())):
                    r = next(iter(books.values()))[side]
                    key = make_bet_key(event_id, market, side, r.get("point"))
                    fair = sum(nv[side] for nv in no_vig.values()) / len(no_vig)
                    hist[key].append({"at": at, "fair_prob": fair,
                                      "prices": {b: s[side]["price_decimal"] for b, s in books.items()}})
    return hist


_cache: dict = {}
_lock = threading.Lock()


def cached(name: str, make):
    """A value rebuilt at most once a minute (ledger picks, price history)."""
    with _lock:
        hit = _cache.get(name)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = make()
    with _lock:
        _cache[name] = (time.monotonic(), value)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def ledger_entries() -> list[dict]:
    """All ledger entries, read at most once a minute (the feed and the scoreboard share this read)."""
    return cached("ledger", lambda: Ledger().entries())


def ledger_picks() -> list[dict]:
    return [e for e in ledger_entries() if e["kind"] == "pick"]



def saved_status(swipes: list[dict], book: QuoteBook, settings: dict, now: datetime, results: dict,
                 settlements: dict | None = None) -> list[dict]:
    """Saved cards with live status: price now, started, or the result at the saved price.
    `settlements`: Kalshi ticker → settled row, for player props."""
    from advantagelab import referee

    out = []
    for s in swipes:
        if s["action"] != "save":
            continue
        c = dict(s["card"])
        start = parse(c["commence_time"])
        item = {"saved_at": s["at"], "card": c, "state": "upcoming", "note": "", "result": None, "now": None}
        if start > now:
            same = book.quote(c["bet_key"], c["venue"], now)
            best = book.best(c["bet_key"], settings["books"], now)
            item["now"] = best
            if same and same["price_american"] != c["price_american"]:
                item["note"] = (f"The line moved from {c['price_american']:+d} to {same['price_american']:+d} "
                                f"at {config.BOOK_NAMES.get(c['venue'], c['venue'])}")
            elif not same:
                item["note"] = "No longer offered at that book"
        elif is_prop(c.get("market")):
            res = referee.settle_prop(c, (settlements or {}).get(referee.prop_ticker(c)))
            if res:
                item.update(state="final", result=res, profit_per_100=round(
                    {"win": 100 * (c["price_decimal"] - 1), "loss": -100.0, "void": 0.0}[res], 2))
            else:
                item.update(state="started", note="The game has started. The result shows once Kalshi settles it.")
        else:
            r = results.get(c["event_id"])
            if r and referee.is_final(r):
                res, home, away = referee.settle({**c, "venue_ref": None}, r)
                item.update(state="final", result=res, home_score=home, away_score=away,
                            profit_per_100=round({"win": 100 * (c["price_decimal"] - 1), "loss": -100.0,
                                                  "push": 0.0}[res], 2))
            else:
                item.update(state="started", note="The game has started. The result shows after the final score.")
        out.append(item)
    return out
