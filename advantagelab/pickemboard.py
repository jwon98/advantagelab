"""The PrizePicks tab: every PrizePicks line on the board, priced with the sportsbooks' own player prop lines, and
the best 2-pick Power Plays you could build from them.

PrizePicks has no odds, so a pick's chance comes from the sportsbooks: their no-vig chance for the same player,
stat and line when 3+ books offer it, otherwise the props model fitted to their lines (pickem.legs). Each line
shows only its better side (the other one is under 50% by construction). Pairs are built greedily from different
games, so the formula 3 x p1 x p2 - 1 holds (players in one game move together). A sport with a single game on the
board (a Thursday night NFL slate) pairs players from the two opposing teams instead, marked `same_game`: there the
formula is an estimate. Pairs come for all sports together and for each sport on its own (the tab's sport filter). Everything here is code, from the
newest prop pull of each game. No language model, no paid call.

The agents' own logged entries (ledger kind "entry", from the Pick'em Scout's guardrails) come first, re-priced
with the newest lines, as in feed.entry_cards.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from advantagelab import config, pickalt, pickem
from advantagelab.timeutil import iso, parse

ET = ZoneInfo("America/New_York")
log = logging.getLogger(__name__)

LEG_FIELDS = ("bet_key", "sport", "league", "event_id", "commence_time", "home_team", "away_team", "market", "stat",
              "player", "side", "point", "pick", "fair_prob", "fair_source", "fair_note", "priced_at", "age_minutes",
              "gradeable")


def better_sides(legs: list[dict]) -> list[dict]:
    """One leg per PrizePicks line (player, stat, line): the side the sportsbooks favor."""
    best: dict[tuple, dict] = {}
    for leg in legs:
        k = (leg["event_id"], leg["market"], leg["player"], leg["point"])
        if k not in best or leg["fair_prob"] > best[k]["fair_prob"]:
            best[k] = leg
    return sorted(best.values(), key=lambda leg: (-leg["fair_prob"], leg["bet_key"]))


def spread_out(lines: list[dict], share: float | None = None, min_per_game: int | None = None) -> list[dict]:
    """The board's lines mixed across games. Each game's likeliest share (at least `min_per_game`) comes first, the
    games taking turns, best game first. The rest follow, likeliest first. Each line gets `top` (in the first part).
    `lines` must be sorted likeliest first (better_sides does that)."""
    share = config.PICKEM_BOARD_SHARE if share is None else share
    min_per_game = config.PICKEM_BOARD_MIN_PER_GAME if min_per_game is None else min_per_game
    by_game: dict[str, list[dict]] = {}
    for leg in lines:
        by_game.setdefault(leg["event_id"], []).append(leg)
    queues, rest = [], []
    for g in by_game.values():                       # dicts keep insertion order: the game with the best line first
        k = max(min_per_game, math.ceil(share * len(g)))
        queues.append(g[:k])
        rest += g[k:]
    top = []
    while any(queues):
        for q in queues:
            if q:
                top.append(q.pop(0))
    rest.sort(key=lambda leg: (-leg["fair_prob"], leg["bet_key"]))
    return [{**leg, "top": True} for leg in top] + [{**leg, "top": False} for leg in rest]


def leg_snapshot(leg: dict, doc: dict | None) -> dict | None:
    """A pick's recent games against its own line (the player's game log), slimmed for the tab."""
    if not doc:
        return None
    from advantagelab import snapshot

    try:
        day = parse(leg["commence_time"]).astimezone(ET).date().isoformat()
        s = snapshot.player_snapshot(leg, doc, day)
    except Exception:  # noqa: BLE001
        return None
    if not s:
        return None
    return {"headline": s["headline"], "hits": s["hits"], "n_last": s["n_last"], "season_avg": s["season_avg"],
            "last5_avg": s["last5_avg"], "n_season": s["n_season"], "marks": [b["hit"] for b in s["bars"]],
            "values": [b["value"] for b in s["bars"]], "floors": [bool(b.get("floor")) for b in s["bars"]]}


STAT_MARKETS = {"basketball_nba": ("player_points", "player_rebounds", "player_assists"),
                "americanfootball_nfl": ("player_reception_yds", "player_rush_yds")}


def player_team(leg: dict, doc: dict | None) -> str | None:
    """The player's team in this game, from his newest game in the logs (any stat we keep), if it's one of the two
    teams playing. None when unknown. PrizePicks needs players from two teams, so the builder checks it."""
    if not doc:
        return None
    from advantagelab import playerlogs

    for market in (leg["market"], *STAT_MARKETS.get(leg["sport"], ())):
        try:
            rows = playerlogs.games_for(doc, leg["sport"], market, leg["player"])
        except Exception:  # noqa: BLE001
            return None
        if rows:
            team = rows[0].get("team")
            return team if team in (leg.get("home_team"), leg.get("away_team")) else None
    return None


def _leg(leg: dict, doc: dict | None = None) -> dict:
    out = {k: leg.get(k) for k in LEG_FIELDS}
    out["n_books"] = len(leg.get("books") or [])
    if "top" in leg:
        out["top"] = leg["top"]
    out["snap"] = leg_snapshot(leg, doc)
    out["team"] = player_team(leg, doc)
    return out


def _pair(e: dict, doc: dict | None = None) -> dict:
    from advantagelab import feed

    return {"id": e["id"], "entry_key": e["entry_key"], "bet": e["bet"], "legs": [_leg(x, doc) for x in e["legs"]],
            "card": feed.entry_card(e, "best", e["id"]),            # what a save stores (My bets grades it)
            "payout": e["payout"], "hit_prob": e["hit_prob"], "prob_lose": e["prob_lose"],
            "ev_per_100": e["ev_per_100"], "flex_ev_per_100": e["flex_ev_per_100"],
            "commence_time": e["commence_time"], "last_start": e["last_start"], "sports": e["sports"],
            "gradeable": all(x.get("gradeable", True) for x in e["legs"]), "same_game": e.get("same_game", False)}


def same_game_pairs(lines: list[dict], doc: dict | None) -> list[dict]:
    """Greedy pairs inside one game, players from opposite teams (PrizePicks needs two teams), for a sport with a
    single game on the board. The chance both hit is an estimate: players in one game can move together."""
    teams: dict[tuple, str | None] = {}

    def team(leg: dict) -> str | None:
        k = (leg["event_id"], leg["player"])
        if k not in teams:
            teams[k] = player_team(leg, doc)
        return teams[k]

    order = sorted(lines, key=lambda leg: (-leg["fair_prob"], leg["bet_key"]))
    used, out = set(), []
    for i, a in enumerate(order):
        if pickem._player(a) in used or team(a) is None:
            continue
        partner = next((b for b in order[i + 1:] if b["event_id"] == a["event_id"] and pickem._player(b) not in used
                        and pickem._player(b) != pickem._player(a) and team(b) not in (None, team(a))), None)
        if partner is None:
            continue
        used.update({pickem._player(a), pickem._player(partner)})
        out.append({**pickem.make_entry([a, partner]), "same_game": True})
    return out


def board_pairs(lines: list[dict], doc: dict | None, limit: int) -> tuple[list[dict], dict[str, list[dict]]]:
    """The best pairs for all sports together, and for each sport on its own, best value first."""
    top = lambda es: sorted(es, key=lambda e: -e["ev_per_100"])[:limit]          # noqa: E731
    by_sport = {}
    for sport in sorted({leg["sport"] for leg in lines}):
        mine = [leg for leg in lines if leg["sport"] == sport]
        pairs = pickem.pair_up(mine)
        if not pairs and len({leg["event_id"] for leg in mine}) == 1:
            pairs = same_game_pairs(mine, doc)
        by_sport[sport] = top(pairs)
    every = top(pickem.pair_up(lines))
    if not every and len(by_sport) == 1:
        every = next(iter(by_sport.values()))
    return every, by_sport


def next_lines(state: dict, now: datetime) -> dict | None:
    """When the next PrizePicks lines should arrive: the next prop pull of a game that has none yet. Prop pulls
    come with the morning pull (PROPS_EARLY_HOUR_ET on the game's day) or PROPS_PICK_MINUTES before the start."""
    seen = state.get("props") or {}
    left = (state.get("credits") or {}).get("remaining")
    if config.PROPS != "on":
        return {"at": None, "paused": "Player prop pulls are switched off."}
    if left is not None and left < config.PROPS_RESERVE:
        return {"at": None, "paused": "Credits for sportsbook prices are running low, so player prop pulls are paused."}
    best = None
    for sport, ev in (state.get("events") or {}).items():
        markets = config.PROP_MARKETS.get(sport) or []
        if not markets:
            continue
        for g in (ev or {}).get("games") or []:
            start = parse(g["commence_time"])
            st = seen.get(g["id"]) or {}
            if start <= now or st.get("pick_at") or st.get("early_at"):
                continue
            due = start - timedelta(minutes=config.PROPS_PICK_MINUTES)
            if config.PROPS_EARLY == "on":
                local = start.astimezone(ET)
                morning = local.replace(hour=config.PROPS_EARLY_HOUR_ET, minute=0, second=0, microsecond=0)
                due = min(due, max(morning, now))
                if config.PROPS_NEXT_DAY == "on" and (left is None or left >= config.PROPS_NEXT_MIN_CREDITS):
                    evening = (local - timedelta(days=1)).replace(hour=config.PROPS_NEXT_HOUR_ET, minute=0, second=0,
                                                                  microsecond=0)
                    if evening > now:          # an evening that's already gone didn't pull it: the morning will
                        due = min(due, evening)
            due = max(due, now)
            if best is None or due < best["due"]:
                best = {"due": due, "sport": sport, "commence_time": g["commence_time"]}
    if best is None:
        return None
    return {"at": iso(best["due"]), "league": config.SPORTS.get(best["sport"], {}).get("label", best["sport"]),
            "first_start": best["commence_time"], "paused": None}


ALT_FIELDS = ("bet_key", "kind", "sport", "league", "event_id", "commence_time", "home_team", "away_team", "market",
              "stat", "player", "side", "point", "standard_point", "pick", "fair_prob", "n_books", "priced_at", "note")


def alt_legs(rows: list[dict], alt_rows: list[dict], now: datetime, sports: set | None = None) -> list[dict]:
    """Goblins and demons with their fair chance, and whether Kalshi lists the player and stat (needed to grade a
    mock entry with one in it)."""
    listed = pickem.kalshi_listed(rows)
    return [{**leg, "gradeable": (leg["event_id"], leg["market"], leg["player"]) in listed}
            for leg in pickalt.legs(rows, alt_rows, now, sports)]


def alt_view(rows: list[dict], alt_rows: list[dict], standard_legs: list[dict], now: datetime, sports: set,
             doc: dict | None = None) -> dict:
    """Goblins and demons: each one's fair chance, and the likeliest pairs with the payout each needs."""
    legs = alt_legs(rows, alt_rows, now, sports)
    teams: dict[tuple, str | None] = {}

    def slim(leg: dict) -> dict:
        who = (leg["event_id"], leg["player"])
        if who not in teams:
            teams[who] = player_team(leg, doc)
        return {**{k: leg.get(k) for k in ALT_FIELDS}, "gradeable": leg.get("gradeable", False),
                "team": teams[who], "snap": leg_snapshot(leg, doc) if leg["fair_prob"] is not None else None}

    def pair(p: dict) -> dict:
        return {"legs": [slim(x) if x.get("kind") else {**_leg(x, doc), "kind": "standard"} for x in p["legs"]],
                "hit_prob": p["hit_prob"], "break_even_payout": p["break_even_payout"],
                "same_game": p.get("same_game", False)}

    def team(leg: dict) -> str | None:
        who = (leg["event_id"], leg["player"])
        if who not in teams:
            teams[who] = player_team(leg, doc)
        return teams[who]

    n = config.PICKEM_BOARD_PAIRS_MAX
    by_sport = {}
    for s in sorted({x["sport"] for x in legs}):
        mine = [x for x in legs if x["sport"] == s]
        one_game = len({x["event_id"] for x in mine}) == 1      # a lone game: pair opposite teams within it
        by_sport[s] = [pair(p) for p in pickalt.pairs(mine, [x for x in standard_legs if x["sport"] == s], n,
                                                      team if one_game else None)]
    return {
        "legs": [slim(leg) for leg in legs],
        "pairs": [pair(p) for p in pickalt.pairs(legs, standard_legs, n)],
        "pairs_by_sport": by_sport,
        "counts": {"goblins": sum(1 for leg in legs if leg["kind"] == pickalt.GOBLIN),
                   "demons": sum(1 for leg in legs if leg["kind"] == pickalt.DEMON),
                   "priced": sum(1 for leg in legs if leg["fair_prob"] is not None)},
        "min_books": pickalt.MIN_BOOKS,
    }


def board(book, ledger_entries: list[dict], settings: dict, now: datetime, state: dict | None = None,
          alt_rows: list[dict] | None = None) -> dict:
    """Everything the PrizePicks tab shows. `book`: quotes.QuoteBook. `settings`: the user's (sports, min_edge).
    `alt_rows`: the newest alternate prop rows (goblins, demons and the books' ladders), if any."""
    from advantagelab import feed

    sports = set(settings.get("sports") or config.SPORTS)
    live = [leg for leg in book.pickem_legs(now) if parse(leg["commence_time"]) > now and leg["sport"] in sports]
    lines = better_sides(live)
    doc = _player_logs() if live else None
    pairs, by_sport = board_pairs(lines, doc, config.PICKEM_BOARD_PAIRS_MAX)
    agent, _best = feed.entry_cards(book, ledger_entries, {**settings, "books": [pickem.VENUE], "markets": ["props"],
                                                           "sports": sorted(sports), "show_best": False}, now)
    be = pickem.power_break_even()
    return {
        "generated_at": iso(now),
        "lines_at": max((leg["priced_at"] for leg in lines), default=None),
        "payout": config.PICKEM_POWER2, "break_even": be, "flex_break_even": pickem.flex_break_even(),
        "power_payouts": {str(k): v for k, v in config.PICKEM_POWER.items()}, "max_picks": config.PICKEM_MAX_PICKS,
        "random_per_100": 100 * pickem.power_ev(0.5, 0.5),
        "legs": [_leg(leg, doc) for leg in spread_out(lines)],
        "counts": {"lines": len(lines), "games": len({leg["event_id"] for leg in lines}),
                   "over_break_even": sum(1 for leg in lines if leg["fair_prob"] >= be),
                   "over_half": sum(1 for leg in lines if leg["fair_prob"] > 0.5)},
        "pairs": [_pair(e, doc) for e in pairs],
        "pairs_by_sport": {s: [_pair(e, doc) for e in es] for s, es in by_sport.items()},
        "games": _games(lines),
        "agent_entries": [{**c, "legs": [{**leg, "snap": leg_snapshot(leg, doc)} for leg in c["legs"]]} for c in agent],
        "next_lines": next_lines(state or {}, now),
        "alt": alt_view(book.rows, alt_rows or [], lines, now, sports, doc),
        "sport_options": [{"key": k, "name": v["label"]} for k, v in config.SPORTS.items() if k in sports],
    }


def _games(lines: list[dict]) -> list[dict]:
    """The games on the board, soonest first, with how many lines each has (the tab's game filter)."""
    out: dict[str, dict] = {}
    for leg in lines:
        g = out.setdefault(leg["event_id"], {"event_id": leg["event_id"], "sport": leg["sport"], "league": leg["league"],
                                             "home_team": leg["home_team"], "away_team": leg["away_team"],
                                             "commence_time": leg["commence_time"], "lines": 0})
        g["lines"] += 1
    return sorted(out.values(), key=lambda g: (g["commence_time"], g["event_id"]))


def _player_logs() -> dict | None:
    """The player game logs for each pick's recent games. Never fatal: the tab works without them."""
    if config.PLAYER_LOGS != "on":
        return None
    try:
        from advantagelab import playerlogs

        return playerlogs.load()
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not load player logs: %s", exc.__class__.__name__)
        return None
