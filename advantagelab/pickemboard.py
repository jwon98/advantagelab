"""The PrizePicks tab: every PrizePicks line on the board, priced with the sportsbooks' own player prop lines, and
the best 2-pick Power Plays you could build from them.

PrizePicks has no odds, so a pick's chance comes from the sportsbooks: their no-vig chance for the same player,
stat and line when 3+ books offer it, otherwise the props model fitted to their lines (pickem.legs). Each line
shows only its better side (the other one is under 50% by construction). Pairs are built greedily from different
games, so the formula 3 x p1 x p2 - 1 holds (players in one game move together). Everything here is code, from the
newest prop pull of each game. No language model, no paid call.

The agents' own logged entries (ledger kind "entry", from the Pick'em Scout's guardrails) come first, re-priced
with the newest lines, as in feed.entry_cards.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from advantagelab import config, pickalt, pickem
from advantagelab.timeutil import iso, parse

ET = ZoneInfo("America/New_York")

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


def _leg(leg: dict) -> dict:
    out = {k: leg.get(k) for k in LEG_FIELDS}
    out["n_books"] = len(leg.get("books") or [])
    return out


def _pair(e: dict) -> dict:
    return {"id": e["id"], "entry_key": e["entry_key"], "bet": e["bet"], "legs": [_leg(x) for x in e["legs"]],
            "payout": e["payout"], "hit_prob": e["hit_prob"], "prob_lose": e["prob_lose"],
            "ev_per_100": e["ev_per_100"], "flex_ev_per_100": e["flex_ev_per_100"],
            "commence_time": e["commence_time"], "last_start": e["last_start"], "sports": e["sports"],
            "gradeable": all(x.get("gradeable", True) for x in e["legs"])}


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
            due = max(due, now)
            if best is None or due < best["due"]:
                best = {"due": due, "sport": sport, "commence_time": g["commence_time"]}
    if best is None:
        return None
    return {"at": iso(best["due"]), "league": config.SPORTS.get(best["sport"], {}).get("label", best["sport"]),
            "first_start": best["commence_time"], "paused": None}


ALT_FIELDS = ("bet_key", "kind", "sport", "league", "event_id", "commence_time", "home_team", "away_team", "market",
              "stat", "player", "side", "point", "standard_point", "pick", "fair_prob", "n_books", "priced_at", "note")


def alt_view(rows: list[dict], alt_rows: list[dict], standard_legs: list[dict], now: datetime, sports: set) -> dict:
    """Goblins and demons: each one's fair chance, and the likeliest pairs with the payout each needs."""
    legs = pickalt.legs(rows, alt_rows, now, sports)
    slim = lambda leg: {k: leg.get(k) for k in ALT_FIELDS}       # noqa: E731
    pairs = pickalt.pairs(legs, standard_legs, config.PICKEM_BOARD_PAIRS)
    return {
        "legs": [slim(leg) for leg in legs],
        "pairs": [{"legs": [slim(x) if x.get("kind") else {**_leg(x), "kind": "standard"} for x in p["legs"]],
                   "hit_prob": p["hit_prob"], "break_even_payout": p["break_even_payout"]} for p in pairs],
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
    pairs = sorted(pickem.pair_up(lines), key=lambda e: -e["ev_per_100"])[:config.PICKEM_BOARD_PAIRS]
    agent, _best = feed.entry_cards(book, ledger_entries, {**settings, "books": [pickem.VENUE], "markets": ["props"],
                                                           "sports": sorted(sports), "show_best": False}, now)
    be = pickem.power_break_even()
    return {
        "generated_at": iso(now),
        "lines_at": max((leg["priced_at"] for leg in lines), default=None),
        "payout": config.PICKEM_POWER2, "break_even": be, "flex_break_even": pickem.flex_break_even(),
        "random_per_100": 100 * pickem.power_ev(0.5, 0.5),
        "legs": [_leg(leg) for leg in lines],
        "counts": {"lines": len(lines), "games": len({leg["event_id"] for leg in lines}),
                   "over_break_even": sum(1 for leg in lines if leg["fair_prob"] >= be),
                   "over_half": sum(1 for leg in lines if leg["fair_prob"] > 0.5)},
        "pairs": [_pair(e) for e in pairs],
        "agent_entries": agent,
        "next_lines": next_lines(state or {}, now),
        "alt": alt_view(book.rows, alt_rows or [], lines, now, sports),
        "sport_options": [{"key": k, "name": v["label"]} for k, v in config.SPORTS.items() if k in sports],
    }
