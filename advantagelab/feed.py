"""The feed: cards for one user, built from saved prices (no paid calls) and the agents' ledger.

Two kinds of card:
- "edge": an agent pick from the ledger whose game hasn't started, re-priced at the user's own books.
  If the best price at their books no longer clears their minimum edge, the card says the edge is gone.
- "best": one card per upcoming game and bet type, and one per player and stat for player props (the best
  FEED_PROP_CARDS_PER_GAME of each game): the line most of the user's books offer, and the side with the better
  expected value at their books. Usually that value is a small loss (the books' cut), and the card says so
  plainly. A best card worth at least the user's minimum edge (and no more than MAX_EDGE, past which an "edge"
  is almost always a stale price) is marked "above_min" and shown right after the agents' picks. It is not an
  agent pick: nothing is logged for it. Every card can be mock-bet.

PrizePicks 2-pick entries have their own tab (pickem_board below), not feed cards. entry_card is still used
there, and by Saved for entries saved before the tab existed.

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
from advantagelab.candidates import PROP_STATS, is_prop
from advantagelab.ledger import Ledger
from advantagelab.quotes import QuoteBook
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines
from advantagelab.timeutil import minutes_between, parse

CACHE_SECONDS = 60
SCOUT_TAGS = {"price": "Outlier price", "market": "Longshot bias", "logic": "Linked markets", "forecaster": "Forecaster",
              "props": "Player prop", "pickem": "PrizePicks 2-pick"}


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
        # The edge by the sportsbooks' fair chance: what every card shows as its estimated edge.
        card["market_ev_per_100"] = card["ev_per_100"]
        if p["scout"] == "forecaster":
            # Its pick is against its own chance, so whether the pick still stands (edge gone) uses that. The card
            # still shows the sportsbooks' number up front: the Forecaster's own is often too good to be true.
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
    if "props" in settings["markets"]:
        cards += prop_best_cards(book, settings, now, skip_bet_keys)
    return cards


def prop_best_cards(book: QuoteBook, settings: dict, now: datetime, skip_bet_keys: set[str]) -> list[dict]:
    """One card per (game, stat, player): the line most of the user's books offer for that player, and the side
    worth more at their books. Only lines with a fair chance (3+ books on the exact line, or the props model
    inside the books' range). The best FEED_PROP_CARDS_PER_GAME per game, so one game can't fill the feed."""
    user_books = set(settings["books"]) - config.DFS_BOOKS
    lines: dict[tuple, Counter] = defaultdict(Counter)
    for r in book.rows:
        if (is_prop(r.get("market")) and r["book"] in user_books and r.get("player") and r.get("point") is not None
                and r["sport"] in settings["sports"] and parse(r["commence_time"]) > now):
            lines[(r["event_id"], r["market"], r["player"])][float(r["point"])] += 1
    per_game: dict[str, list[dict]] = defaultdict(list)
    for (event_id, market, player), counts in lines.items():
        options = []
        for point, _n in counts.most_common():
            for side in ("Over", "Under"):
                q = book.best(make_bet_key(event_id, market, side, point, player), settings["books"], now)
                if q and q["ev_per_100"] is not None:
                    options.append(q)
            if options:
                break                     # the most common line that has a fair chance
        if not options:
            continue
        q = max(options, key=lambda o: o["ev_per_100"])
        if q["bet_key"] in skip_bet_keys:
            continue
        card = {"id": f"best-{event_id}-{market}-{player}", "kind": "best", "tag": "Best price", "scout": None,
                "pick": None, "pick_seq": None, "edge_gone": False, "stake": None,
                **_card_base(q, settings["books"], book, now)}
        card["other_side"] = next(({"bet_key": o["bet_key"], "bet": o["bet"]} for o in options if o is not q), None)
        per_game[event_id].append(card)
    out = []
    for cards in per_game.values():
        out += sorted(cards, key=lambda c: -c["ev_per_100"])[:config.FEED_PROP_CARDS_PER_GAME]
    return out


# --- pick'em entries (PrizePicks 2-pick) ------------------------------------------------------------------------

_LEG_KEEP = ("bet_key", "sport", "league", "event_id", "commence_time", "home_team", "away_team", "market", "stat",
             "player", "side", "point", "pick", "fair_prob", "fair_source", "books", "fair_note", "priced_at",
             "age_minutes")


def entry_card(e: dict, kind: str, card_id: str) -> dict:
    """A feed card for a 2-pick entry (from pickem.make_entry). Single-bet fields are filled so Saved, swipes
    and mock bets can treat it like any card: the "price" is the fixed 3x payout."""
    from advantagelab import pickem

    legs = [{k: leg.get(k) for k in _LEG_KEEP} for leg in e["legs"]]
    return {
        "id": card_id, "kind": kind, "tag": SCOUT_TAGS["pickem"], "scout": "pickem", "market": pickem.MARKET,
        "sport": legs[0]["sport"], "sports": e["sports"],
        "league": " + ".join(dict.fromkeys(leg["league"] for leg in legs)),
        "event_id": None, "home_team": None, "away_team": None, "player": None, "side": None, "point": None,
        "commence_time": e["commence_time"], "last_start": e["last_start"],
        "bet": e["bet"], "bet_key": e["entry_key"], "entry_key": e["entry_key"],
        "venue": pickem.VENUE, "venue_name": pickem.VENUE_NAME, "venue_ref": None, "settle_ticker": None,
        "legs": legs, "payout": e["payout"], "price_decimal": e["payout"],
        "price_american": round(oddsmath.decimal_to_american(e["payout"])),
        "hit_prob": e["hit_prob"], "fair_prob": e["hit_prob"], "market_fair_prob": e["hit_prob"],
        "implied_prob": 1 / e["payout"], "prob_lose": e["prob_lose"], "ev_per_100": e["ev_per_100"],
        "flex_ev_per_100": e["flex_ev_per_100"], "break_even": pickem.power_break_even(e["payout"]),
        "flex_break_even": pickem.flex_break_even(),
        "age_minutes": max((leg.get("age_minutes") or 0) for leg in legs), "priced_at": min(leg["priced_at"] for leg in legs),
        "books": [], "history": [], "stake": None, "edge_gone": False, "pick": None, "pick_seq": None,
        "other_side": None, "fair_source": "consensus", "fair_note": None,
    }


def _pp_line_now(book: QuoteBook, leg: dict) -> float | None:
    """PrizePicks' current line for a leg's player, stat and side (None if it's no longer listed)."""
    for r in book.rows:
        if (r["book"] in config.DFS_BOOKS and r.get("event_id") == leg["event_id"] and r.get("market") == leg["market"]
                and r.get("player") == leg["player"] and r.get("side") == leg["side"] and r.get("point") is not None):
            return float(r["point"])
    return None


def entry_cards(book: QuoteBook, ledger_entries: list[dict], settings: dict, now: datetime) -> tuple[list[dict], list[dict]]:
    """(agent entry cards, best entry cards). Only for users who chose PrizePicks and player props."""
    from advantagelab import pickem

    if pickem.VENUE not in settings["books"] or "props" not in settings["markets"]:
        return [], []
    sports = set(settings["sports"])
    current = {leg["bet_key"]: leg for leg in book.pickem_legs(now)}
    edges = []
    for en in ledger_entries:
        if en["kind"] != "entry":
            continue
        b = en["body"]
        if parse(b["commence_time"]) <= now or not set(b["sports"]) <= sports:
            continue
        now_legs = [current.get(leg["bet_key"]) for leg in b["legs"]]
        logged = {"seq": en["seq"], "logged_at": en["logged_at"], "venue": pickem.VENUE, "venue_name": pickem.VENUE_NAME,
                  "price_american": 200, "ev_per_100": b["ev_per_100"], "fair_prob": b["hit_prob"], "stake": b["stake"],
                  "hash": en["hash"][:12], "legs": [{"pick": leg["pick"], "fair_prob": leg["fair_prob"]} for leg in b["legs"]]}
        if all(now_legs):
            card = entry_card(pickem.make_entry(now_legs), "edge", f"entry-{en['seq']}")
            card["edge_gone"] = card["ev_per_100"] / 100 < settings["min_edge"]
            if card["edge_gone"]:
                card["edge_note"] = ("Edge gone: the sportsbooks' lines moved since the agent logged this entry"
                                     if card["ev_per_100"] <= 0 else "Edge now under your minimum: the sportsbooks' lines moved")
        else:
            legs = [{**leg, "league": league(leg["sport"]), "stat": PROP_STATS.get(leg["market"], leg["market"]),
                     "fair_note": None, "age_minutes": round(minutes_between(leg["priced_at"], now), 1)} for leg in b["legs"]]
            card = entry_card({**b, "legs": legs, "prob_lose": 1 - b["hit_prob"]}, "edge", f"entry-{en['seq']}")
            card["edge_gone"] = True
            notes = []
            for leg, cur in zip(b["legs"], now_legs):
                if cur:
                    continue
                line = _pp_line_now(book, leg)
                notes.append(f"{leg['player']}'s line at PrizePicks is now {line:g}" if line is not None and line != leg["point"]
                             else f"{leg['pick']} is no longer priced by enough sportsbooks" if line is not None
                             else f"{leg['player']} is no longer listed at PrizePicks")
            card["edge_note"] = "Edge gone: " + ". ".join(notes)
        card["pick"], card["pick_seq"] = logged, en["seq"]
        card["stake"] = None if card["edge_gone"] else oddsmath.paper_stake(
            card["hit_prob"], card["payout"], config.PAPER_BANKROLL, config.KELLY_FRACTION, config.STAKE_CAP)
        edges.append(card)
    best = []
    if settings.get("show_best", True):
        shown = [leg for c in edges for leg in c["legs"]]
        for e in pickem.best_entries(list(current.values()), now, config.PICKEM_BOARD_PAIRS, sorted(sports), shown):
            best.append(entry_card(e, "best", e["id"]))
    return edges, best


def similar_key(card: dict) -> tuple:
    """Cards with the same key are the same idea: the same team in one game (its moneyline and spreads at any line),
    the same side of one game's total at any line, the same player, stat and side at any line. A PrizePicks entry
    is only the same as itself."""
    if card.get("legs"):
        return ("entry", card["bet_key"])
    if card.get("player"):
        return (card["event_id"], card["market"], card["player"], card["side"])
    if card["market"] in ("h2h", "spreads"):
        return (card["event_id"], "team", card["side"])
    return (card["event_id"], card["market"], card["side"])


def collapse_similar(cards: list[dict], hidden: set[str] = frozenset()) -> list[dict]:
    """One card per similar_key: the first in feed order (live agent picks come first). The rest go in its `similar`
    list, so the back can name them. They stay in the ledger and the Scoreboard. A group the user has already
    swiped or bet on (any card in it, ids in `hidden`) leaves the feed whole: passing the Heat +6.5 also passes
    the Heat +2.5."""
    groups: dict[tuple, list[dict]] = {}
    for c in cards:
        groups.setdefault(similar_key(c), []).append(c)
    out = []
    for group in groups.values():
        if any(c["id"] in hidden for c in group):
            continue
        keep, rest = group[0], group[1:]
        keep["similar"] = [{"bet": c["bet"], "venue_name": c["venue_name"], "price_american": c["price_american"],
                            "kind": c["kind"], "scout": c.get("scout"), "edge_gone": c.get("edge_gone", False)}
                           for c in rest]
        out.append(keep)
    return out


def above_min(card: dict, settings: dict) -> bool:
    """A best card worth the user's minimum edge or more, but not so much that it's almost surely a stale price."""
    ev = card.get("ev_per_100")
    return ev is not None and 100 * settings["min_edge"] <= ev <= 100 * config.MAX_EDGE


def build(book: QuoteBook, picks: list[dict], settings: dict, now: datetime, swiped: set[str],
          history: dict | None = None, ledger_entries: list[dict] | None = None) -> list[dict]:
    """The feed in order: the agents' live picks (the Forecaster's last), best cards above the user's minimum, picks whose edge is gone,
    then every other best card, highest expected value first. (ledger_entries: kept for callers, unused.)"""
    all_edges = edge_cards(book, picks, settings, now)
    edges = [c for c in all_edges if c["id"] not in swiped]
    best = []
    if settings.get("show_best", True):
        skip = {c["bet_key"] for c in all_edges}        # a passed pick never comes back as a best card
        best = [c for c in best_cards(book, settings, now, skip) if c["id"] not in swiped]
    for c in best:
        c["above_min"] = above_min(c, settings)
        c["too_big"] = c["ev_per_100"] is not None and c["ev_per_100"] > 100 * config.MAX_EDGE
        if c["above_min"]:
            c["tag"] = "Above your minimum"
    by_ev = lambda c: -(c["ev_per_100"] if c["ev_per_100"] is not None else -999)    # noqa: E731
    # The Forecaster is the experiment (its own chance, not the market's), so its picks come after the others'.
    # Within each, by the estimated edge the card shows (the sportsbooks' number, on a Forecaster pick too).
    shown = lambda c: by_ev({"ev_per_100": c.get("market_ev_per_100", c["ev_per_100"])})          # noqa: E731
    live = sorted((c for c in edges if not c["edge_gone"]), key=lambda c: (c.get("fair_source") == "forecaster", shown(c)))
    gone = sorted((c for c in edges if c["edge_gone"]), key=by_ev)
    cards = live + sorted((c for c in best if c["above_min"]), key=by_ev) + gone + sorted(
        (c for c in best if not c["above_min"]), key=by_ev)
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
    from advantagelab import pickem, referee

    out = []
    entry_index = None
    for s in swipes:
        if s["action"] != "save" or s.get("removed_at"):
            continue
        c = dict(s["card"])
        if c.get("market") == pickem.MARKET:
            if entry_index is None:
                entry_index = pickem.settled_index(list((settlements or {}).values()))
            out.append(entry_status(s, c, book, now, entry_index))
            continue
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


def entry_status(swipe: dict, c: dict, book: QuoteBook, now: datetime, index: dict) -> dict:
    """A saved pick'em entry: its value now (if its lines are still up), started, or its result."""
    from advantagelab import pickem

    item = {"saved_at": swipe["at"], "card": c, "state": "upcoming", "note": "", "result": None, "now": None}
    legs = c.get("legs") or []
    if parse(c["commence_time"]) > now:
        current = {leg["bet_key"]: leg for leg in book.pickem_legs(now)}
        now_legs = [current.get(leg["bet_key"]) for leg in legs]
        if legs and all(now_legs):
            e = pickem.make_entry(now_legs)
            item["now"] = {"ev_per_100": e["ev_per_100"], "hit_prob": e["hit_prob"], "venue_name": pickem.VENUE_NAME,
                           "payout": e["payout"], "bet": e["bet"],
                           "legs": [{"bet_key": leg["bet_key"], "pick": leg["pick"], "fair_prob": leg["fair_prob"]}
                                    for leg in e["legs"]]}
        else:
            moved = [leg for leg, cur in zip(legs, now_legs) if not cur]
            item["note"] = "No longer at the same line at PrizePicks: " + ", ".join(leg["pick"] for leg in moved)
        return item
    settles = [pickem.settle_leg(leg, index) for leg in legs]
    if legs and all(x["result"] for x in settles):
        res, multiple = pickem.entry_result([x["result"] for x in settles])
        item.update(state="final", result=res, profit_per_100=round(100 * (multiple - 1), 2),
                    leg_results=[{"pick": leg["pick"], "result": x["result"], "value": x["value"]}
                                 for leg, x in zip(legs, settles)])
    else:
        item.update(state="started", note="Started. The result shows once Kalshi settles both players' stats.")
    return item
