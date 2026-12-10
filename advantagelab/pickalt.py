"""PrizePicks goblins and demons, priced with the sportsbooks' alternate lines.

PrizePicks also offers lines away from its standard one. A goblin is an easier line (lower than standard) and pays
less, and a demon is a harder line (higher) and pays more. Both are "More" only. The Odds API lists them under the
`_alternate` markets with placeholder prices (goblins 1.73, demons 2.00). The real payout multiplier is set pick by
pick inside the PrizePicks app and isn't in any data feed, so this module never invents one. It gives:

- each goblin and demon's fair chance of going over, from the sportsbooks
- for a pair, the payout it needs to break even (1 / (p1 x p2)), and its value at a payout the user types in

The fair chance comes from the books' own ladders, which come back in the same paid call (each book's alternate
"Over" lines, for example Tatum 15+, 20+, 25+ points). Those are one-sided, so each book's cut is taken out with the
overround of its two-sided main line for the same player and stat (its median across players if that's missing).
The chance at the goblin's or demon's line is the book's own price at that exact line, or a probit interpolation
between its two nearest lines on either side (never beyond its last line). The fair chance is the median across
books, and at least MIN_BOOKS books must price it. Whole-number lines are left unpriced: a tie's payout on a goblin
or demon isn't published. Code only, no model call.
"""

from __future__ import annotations

from datetime import datetime
from statistics import NormalDist, median

from advantagelab import config, pickem
from advantagelab.timeutil import parse

ALT = "_alternate"
VENUE = "prizepicks"
MIN_BOOKS = 2
GOBLIN, DEMON = "goblin", "demon"
_N = NormalDist()
STAT = {"player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
        "player_rush_yds": "rushing yards", "player_reception_yds": "receiving yards"}


def base_market(market: str) -> str:
    return market[: -len(ALT)] if market.endswith(ALT) else market


def _sportsbook(book: str) -> bool:
    return book != "kalshi" and book not in config.DFS_BOOKS


def overrounds(rows: list[dict]) -> tuple[dict, dict]:
    """Each book's cut on its two-sided main prop lines: by (book, event, market, player), and its median by book."""
    sides: dict[tuple, dict] = {}
    for r in rows:
        if r.get("player") and r.get("point") is not None and _sportsbook(r["book"]) and not r["market"].endswith(ALT):
            sides.setdefault((r["book"], r["event_id"], r["market"], r["player"], r["point"]), {})[r["side"]] = r["price_decimal"]
    exact, by_book = {}, {}
    for (book, ev, market, player, _point), s in sides.items():
        if "Over" in s and "Under" in s:
            o = 1 / s["Over"] + 1 / s["Under"]
            exact[(book, ev, market, player)] = o
            by_book.setdefault(book, []).append(o)
    return exact, {b: median(v) for b, v in by_book.items()}


def ladders(rows: list[dict], alt_rows: list[dict]) -> dict[tuple, dict[str, list[tuple[float, float]]]]:
    """(event, base market, player) → book → [(line, no-vig chance of going over)], sorted by line. Main lines (exact
    two-sided no-vig) and alternate Over lines (cut taken out with the book's overround)."""
    exact, by_book = overrounds(rows)
    out: dict[tuple, dict[str, dict[float, float]]] = {}
    sides: dict[tuple, dict] = {}
    for r in rows:
        if r.get("player") and r.get("point") is not None and _sportsbook(r["book"]) and not r["market"].endswith(ALT):
            sides.setdefault((r["event_id"], r["market"], r["player"], r["book"], float(r["point"])), {})[r["side"]] = r["price_decimal"]
    for (ev, market, player, book, point), s in sides.items():
        if "Over" in s and "Under" in s:
            po, pu = 1 / s["Over"], 1 / s["Under"]
            out.setdefault((ev, market, player), {}).setdefault(book, {})[point] = po / (po + pu)
    for r in alt_rows:
        if r.get("side") != "Over" or r.get("point") is None or not r.get("player") or not _sportsbook(r["book"]):
            continue
        market = base_market(r["market"])
        o = exact.get((r["book"], r["event_id"], market, r["player"])) or by_book.get(r["book"])
        if not o:
            continue
        p = min(0.995, (1 / r["price_decimal"]) / o)
        lad = out.setdefault((r["event_id"], market, r["player"]), {}).setdefault(r["book"], {})
        lad.setdefault(float(r["point"]), p)                 # a main line's exact no-vig chance wins
    return {k: {b: sorted(v.items()) for b, v in books.items()} for k, books in out.items()}


def chance_at(ladder: list[tuple[float, float]], line: float) -> float | None:
    """One book's chance of going over `line`: its own price there, or a probit interpolation between its nearest
    lines below and above. None outside its ladder."""
    below = [(x, p) for x, p in ladder if x <= line]
    above = [(x, p) for x, p in ladder if x >= line]
    if not below or not above:
        return None
    (x0, p0), (x1, p1) = below[-1], above[0]
    if x0 == x1:
        return p0
    clamp = lambda p: min(0.995, max(0.005, p))      # noqa: E731
    z0, z1 = _N.inv_cdf(clamp(p0)), _N.inv_cdf(clamp(p1))
    return _N.cdf(z0 + (z1 - z0) * (line - x0) / (x1 - x0))


def fair(ladder_books: dict[str, list[tuple[float, float]]], line: float) -> tuple[float | None, list[str]]:
    got = {b: chance_at(lad, line) for b, lad in ladder_books.items()}
    got = {b: p for b, p in got.items() if p is not None}
    if len(got) < MIN_BOOKS:
        return None, sorted(got)
    return median(got.values()), sorted(got)


def legs(rows: list[dict], alt_rows: list[dict], now: datetime, sports: set[str] | None = None) -> list[dict]:
    """Every PrizePicks goblin and demon on the board for games that haven't started, with its fair chance."""
    standard = {(e, m, p): x for e, m, p, x in pickem.two_sided([r for r in rows if not r["market"].endswith(ALT)])}
    lad = ladders(rows, alt_rows)
    out, seen = [], set()
    for r in alt_rows:
        if r["book"] != VENUE or r.get("side") != "Over" or r.get("point") is None or not r.get("player"):
            continue
        if parse(r["commence_time"]) <= now or (sports and r["sport"] not in sports):
            continue
        market, line = base_market(r["market"]), float(r["point"])
        key = (r["event_id"], market, r["player"], line)
        if key in seen:
            continue
        seen.add(key)
        std = standard.get((r["event_id"], market, r["player"]))
        kind = (GOBLIN if line < std else DEMON if line > std else None) if std is not None else \
            (DEMON if abs(r["price_decimal"] - 2.0) < 1e-9 else GOBLIN)
        if kind is None:
            continue
        whole = float(line).is_integer()
        p, books = (None, []) if whole else fair(lad.get((r["event_id"], market, r["player"])) or {}, line)
        out.append({
            "bet_key": f"alt|{r['event_id']}|{market}|{r['player']}|{line:g}",
            "kind": kind, "sport": r["sport"], "league": config.SPORTS.get(r["sport"], {}).get("label", r["sport"]),
            "event_id": r["event_id"], "commence_time": r["commence_time"], "home_team": r["home_team"],
            "away_team": r["away_team"], "market": market, "stat": STAT.get(market, market.replace("player_", "")),
            "player": r["player"], "side": "Over", "point": line, "standard_point": std,
            "pick": f"{r['player']} more than {line:g} {STAT.get(market, '')}".strip(),
            "fair_prob": p, "n_books": len(books), "books": books, "priced_at": r["ts"],
            "note": "Whole-number line: a tie's payout isn't published, so it isn't priced." if whole
            else (None if p is not None else f"Fewer than {MIN_BOOKS} sportsbooks price this line."),
        })
    return sorted(out, key=lambda leg: (leg["fair_prob"] is None, -(leg["fair_prob"] or 0), leg["bet_key"]))


def break_even_payout(p1: float, p2: float) -> float:
    """The payout multiple a 2-pick entry needs to break even: it pays only if both hit."""
    return 1 / (p1 * p2)


def pairs(alt_legs: list[dict], standard_legs: list[dict], limit: int = 8, team=None) -> list[dict]:
    """The likeliest pairs with at least one goblin or demon, from different games and different players, and what
    each needs PrizePicks to pay. Without the real payouts they can only be ranked by their chance to hit both.
    `team(leg)`: the player's team. Given, two players from opposite teams of one game can pair too (`same_game`,
    where the chance both hit is an estimate). For a sport with a single game on the board."""
    # Best-first over the pairs, likeliest first, without listing them all: a slate of 10 games has about 2,400
    # goblins and demons, so every pair would be millions of candidates (a full list ran the service out of memory
    # on Dec 10). Each goblin or demon `a` walks its partners in falling chance; the heap always holds each one's
    # next unseen partner, so pairs come out in the same order a full sort would give them.
    import heapq

    pool = sorted((leg for leg in alt_legs if leg["fair_prob"] is not None), key=lambda x: -x["fair_prob"])
    std = [leg for leg in standard_legs if leg.get("fair_prob") is not None]
    # a's partners: the goblins and demons after it (each pair of two counted once) and every standard line
    merged = sorted([(leg["fair_prob"], 1, i, leg) for i, leg in enumerate(pool)]
                    + [(leg["fair_prob"], 0, -1, leg) for leg in std], key=lambda t: -t[0])

    def ok(a: dict, b: dict) -> bool:
        if a["player"] == b["player"]:
            return False
        if a["event_id"] == b["event_id"]:
            return not (team is None or team(a) is None or team(b) is None or team(a) == team(b))
        return True

    heap = []                       # (-chance both hit, a's index in pool, position in merged)

    def push(i: int, start: int) -> None:
        for pos in range(start, len(merged)):
            _p, is_alt, j, b = merged[pos]
            if is_alt and j <= i:
                continue
            heapq.heappush(heap, (-pool[i]["fair_prob"] * b["fair_prob"], i, pos))
            return

    for i in range(len(pool)):
        push(i, 0)
    out, used = [], set()
    while heap and len(out) < limit:
        neg, i, pos = heapq.heappop(heap)
        a, b = pool[i], merged[pos][3]
        if a["bet_key"] in used:
            continue                # a is taken: none of its later pairs can be used
        if b["bet_key"] in used or not ok(a, b):
            push(i, pos + 1)
            continue
        used |= {a["bet_key"], b["bet_key"]}
        hit = -neg
        out.append({"legs": [a, b], "hit_prob": hit, "break_even_payout": 1 / hit,
                    "same_game": a["event_id"] == b["event_id"]})
    return out
