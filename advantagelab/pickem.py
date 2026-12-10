"""Pick'em Scout: the best 2-pick PrizePicks entries, priced with the sportsbooks' own player prop lines.

PrizePicks has no odds. Every standard pick pays the same, whoever the player and whatever the line: a 2-pick
"Power Play" pays 3x the entry if both picks hit, and nothing otherwise. So the only question is how likely
each pick is, and the sportsbooks answer it: their over/under prices for the same player, stat and line, with
their margin removed (props.fairs: the books' average no-vig chance when 3+ books price the exact line,
otherwise the props model fitted to their lines).

  Power Play, legs from different games (independent):   expected value = 3 x p1 x p2 - 1
  Break-even with equal legs: p = sqrt(1/3) = 57.7% each. Picking at random (50% each) loses 25% of the entry.
  2-pick Flex (2x if both hit, 0.5x if one does):  2 p1 p2 + 0.5 [p1 (1 - p2) + p2 (1 - p1)] - 1, break-even
  61.8% each. Power is worth more than Flex whenever both legs are over 50%.

PrizePicks' lines usually sit on the books' main line, where both sides are close to 50%, so most entries lose
about 25%. A leg is worth playing only when PrizePicks' line lags the books (Tatum 25.5 at PrizePicks after
the books moved to 27.5). The research behind "props are soft" is weak, so this scout measures it.

Two players in the same game move together (a blowout cuts both teams' starters' minutes), which the formula
ignores, so legs are only paired across different games. Each leg must also be listed on Kalshi: Kalshi's
settled prop markets report the player's stat (expiration_value, e.g. "31" or "60 rushing yards"). The rungs that
settle "no" settle after the game with the final, while a "yes" rung's value can be from mid-game (final_stat
reads them together). That grades any PrizePicks line exactly, with no box-score source.

Agent entries (ledger kind "entry") pass guardrails, the Risk Manager's job for single bets: each leg 55% to
75% fair, 3+ sportsbooks behind it, lines at most 60 minutes old, 30+ minutes before its start, gradeable, and
not already in a logged entry. Pairs are chosen greedily (best leg with the best leg left from another game,
no leg or player twice), and an entry needs +$4 per $100 at the fair chances.

Grading follows PrizePicks' published rules (help center, checked Dec 5, 2026): a pick on a player who didn't
play refunds a 2-pick Power Play. One hit and one tie pays 1.5x, one miss and one tie loses. Two ties refund
(our reading: one pick is left, under the 2-pick minimum). Payouts can differ by state and by promotion; the
app always uses the standard 3x.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from advantagelab import config, oddsmath, props
from advantagelab.candidates import PROP_STATS, bet_key, is_prop
from advantagelab.timeutil import iso, minutes_between, parse

log = logging.getLogger("advantagelab.pickem")
VENUE = "prizepicks"
VENUE_NAME = "PrizePicks"
MARKET = "pickem"                       # the market on entry cards and mock entries (not a sportsbook market)
GRADER_VERSION = 1
TIE_WITH_HIT = 1.5                      # 2-pick Power: one hit and one tie pays 1.5x
TIE_NOTE = ("This is a whole-number line, so the player can land on it exactly. PrizePicks then pays half: a hit and a "
            "tie pay 1.5x instead of 3x. The chance shown counts a tie as half a win.")
RULES = {
    "min_leg": f"A leg's fair chance is under {config.PICKEM_MIN_LEG:.0%}",
    "max_leg": f"A leg's fair chance is over {config.PICKEM_MAX_LEG:.0%}: almost always a stale line or news",
    "enough_books": f"Fewer than {config.PICKEM_MIN_BOOKS} sportsbooks behind the fair chance",
    "fresh_line": f"The line is more than {config.PICKEM_MAX_AGE_MINUTES} minutes old",
    "lead_time": f"The game starts in less than {config.MIN_LEAD_MINUTES} minutes",
    "gradeable": "Kalshi doesn't list this player and stat, so the result couldn't be graded",
    "already_used": "Already in a logged entry",
}


# --- the math -------------------------------------------------------------------------------------------------

def power_ev(p1: float, p2: float, payout: float | None = None) -> float:
    """Expected return per $1 of a 2-pick Power Play with independent legs."""
    return (payout or config.PICKEM_POWER2) * p1 * p2 - 1


def flex_ev(p1: float, p2: float) -> float:
    """Expected return per $1 of a 2-pick Flex Play with independent legs."""
    one = p1 * (1 - p2) + p2 * (1 - p1)
    return config.PICKEM_FLEX2_ALL * p1 * p2 + config.PICKEM_FLEX2_ONE * one - 1


def power_break_even(payout: float | None = None) -> float:
    """The chance each of two equal legs needs for a Power Play to break even: sqrt(1 / payout)."""
    return math.sqrt(1 / (payout or config.PICKEM_POWER2))


def flex_break_even() -> float:
    """Equal legs p with a p^2 + b 2p(1-p) = 1 (a, b: the Flex payouts), solved for p."""
    a, b = config.PICKEM_FLEX2_ALL, config.PICKEM_FLEX2_ONE
    qa, qb = a - 2 * b, 2 * b
    if abs(qa) < 1e-12:
        return 1 / qb
    return (-qb + math.sqrt(qb * qb + 4 * qa)) / (2 * qa)


# --- legs -----------------------------------------------------------------------------------------------------

def league(sport: str) -> str:
    return config.SPORTS.get(sport, {}).get("label", sport)


def leg_text(market: str, side: str, point: float, player: str) -> str:
    """'Jayson Tatum over 25.5 points' (PrizePicks calls the sides More and Less)."""
    return f"{player} {side.lower()} {point:g} {PROP_STATS.get(market, market)}"


def kalshi_listed(rows: list[dict]) -> set[tuple]:
    """(event_id, market, player) for every prop Kalshi lists, from Kalshi rows already matched to the books'
    players (kalshi_venue.prop_rows). These legs can be graded from Kalshi's settlement."""
    return {(r["event_id"], r["market"], r["player"]) for r in rows
            if r.get("book") == "kalshi" and is_prop(r.get("market")) and r.get("player")}


def two_sided(rows: list[dict]) -> set[tuple]:
    """(event_id, market, player, point) of every PrizePicks line listed with both Over and Under. A standard
    PrizePicks line always has both. The Odds API sometimes puts a goblin or demon (Over only, a different
    payout) in the standard market too, e.g. Dec 9: Justin Jefferson over 56.5 next to his 81.5."""
    sides: dict[tuple, set] = {}
    for r in rows:
        if r.get("book") == VENUE and r.get("player") and r.get("point") is not None:
            sides.setdefault((r["event_id"], r["market"], r["player"], float(r["point"])), set()).add(r.get("side"))
    return {k for k, s in sides.items() if {"Over", "Under"} <= s}


def legs(rows: list[dict], now: datetime, listed: set[tuple] | None = None,
         fairs: dict[str, dict] | None = None) -> list[dict]:
    """Every standard PrizePicks line in `rows` (both sides listed) that the sportsbooks in the same rows can price.
    `listed`: from kalshi_listed (None: don't check). `fairs`: props.fairs of the same rows, if already made."""
    prop_rows = [r for r in rows if is_prop(r.get("market"))]
    fairs = props.fairs(prop_rows) if fairs is None else fairs
    standard = two_sided(prop_rows)
    out, seen = [], set()
    for r in prop_rows:
        if (r.get("book") != VENUE or not r.get("player") or r.get("point") is None
                or r.get("side") not in ("Over", "Under")
                or (r["event_id"], r["market"], r["player"], float(r["point"])) not in standard):
            continue
        key = bet_key(r["event_id"], r["market"], r["side"], r["point"], r["player"])
        info = fairs.get(key)
        if key in seen or not info or not 0 < info["fair"] < 1:
            continue
        seen.add(key)
        x = float(r["point"])
        if x.is_integer():
            # A whole-number line can tie. In a 2-pick Power Play a tie is worth exactly half a win (a hit and a
            # tie pay 1.5x, a miss and a tie pay nothing), so the chance that matters is P(win) + P(tie) / 2.
            # The props model, fitted to the books' half-point lines, gives that at a whole number. The books'
            # own whole lines refund ties, so their no-vig chance leaves ties out: not used here.
            fit = info.get("fit")
            if info["source"] != "model":
                if not fit or not fit.covers(x):
                    continue
                over = props.model_over(fit, x)
                info = {**info, "source": "model", "books": list(fit.books), "note": props.describe(fit),
                        "fair": over if r["side"] == "Over" else 1 - over}
            info = {**info, "note": info["note"] + " " + TIE_NOTE}
        out.append({
            "bet_key": key, "sport": r["sport"], "league": league(r["sport"]), "event_id": r["event_id"],
            "commence_time": r["commence_time"], "home_team": r["home_team"], "away_team": r["away_team"],
            "market": r["market"], "stat": PROP_STATS[r["market"]], "player": r["player"], "side": r["side"],
            "point": float(r["point"]), "pick": leg_text(r["market"], r["side"], float(r["point"]), r["player"]),
            "fair_prob": info["fair"], "fair_source": info["source"], "books": list(info["books"]),
            "fair_note": info["note"], "priced_at": r["ts"], "age_minutes": round(minutes_between(r["ts"], now), 1),
            "gradeable": listed is None or (r["event_id"], r["market"], r["player"]) in listed,
        })
    return out


def leg_rules(leg: dict, now: datetime, used: set[str] = frozenset()) -> list[str]:
    """The guardrails a leg fails (empty: it may go into an agent entry)."""
    fails = []
    if leg["fair_prob"] < config.PICKEM_MIN_LEG:
        fails.append("min_leg")
    if leg["fair_prob"] > config.PICKEM_MAX_LEG:
        fails.append("max_leg")
    if len(leg["books"]) < config.PICKEM_MIN_BOOKS:
        fails.append("enough_books")
    if minutes_between(leg["priced_at"], now) > config.PICKEM_MAX_AGE_MINUTES:
        fails.append("fresh_line")
    if minutes_between(now, leg["commence_time"]) < config.MIN_LEAD_MINUTES:
        fails.append("lead_time")
    if not leg.get("gradeable", True):
        fails.append("gradeable")
    if leg["bet_key"] in used:
        fails.append("already_used")
    return fails


# --- entries --------------------------------------------------------------------------------------------------

def entry_key(leg_keys) -> str:
    return " + ".join(sorted(leg_keys))


def make_entry(pair: list[dict]) -> dict:
    """A 2-pick Power Play from two legs, with its chance of paying, expected value, and Flex for comparison."""
    a, b = sorted(pair, key=lambda leg: (leg["commence_time"], leg["bet_key"]))
    p1, p2 = a["fair_prob"], b["fair_prob"]
    key = entry_key([a["bet_key"], b["bet_key"]])
    hit = p1 * p2
    return {
        "entry_key": key, "id": "pickem-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12],
        "venue": VENUE, "venue_name": VENUE_NAME, "play": "power", "picks": 2, "payout": config.PICKEM_POWER2,
        "legs": [a, b], "bet": f"{a['pick']} + {b['pick']}",
        "sports": sorted({a["sport"], b["sport"]}), "commence_time": a["commence_time"],
        "last_start": max(a["commence_time"], b["commence_time"]),
        "hit_prob": hit, "prob_lose": 1 - hit,
        "ev_per_100": 100 * power_ev(p1, p2), "flex_ev_per_100": 100 * flex_ev(p1, p2),
    }


def power_payout(picks: int) -> float | None:
    """PrizePicks' standard Power Play payout for this many picks (None outside 2 to 6)."""
    return config.PICKEM_POWER.get(picks)


def make_lineup(legs_: list[dict], payout: float | None = None) -> dict:
    """A Power Play of 2 to 6 picks (the user's own lineup). `payout`: the payout PrizePicks shows for a lineup with
    a goblin or demon in it (those change the payout pick by pick). Without it, the standard table for the number of
    picks. The chance all hit is the product of the picks' chances: exact for picks in different games, an estimate
    for picks in one game (their players' stats can move together)."""
    legs_ = sorted(legs_, key=lambda leg: (leg["commence_time"], leg["bet_key"]))
    n = len(legs_)
    custom = payout is not None
    pay = float(payout) if custom else power_payout(n)
    hit = math.prod(leg["fair_prob"] for leg in legs_)
    key = entry_key([leg["bet_key"] for leg in legs_])
    out = {
        "entry_key": key, "id": "pickem-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12],
        "venue": VENUE, "venue_name": VENUE_NAME, "play": "power", "picks": n, "payout": pay, "custom_payout": custom,
        "legs": legs_, "bet": " + ".join(leg["pick"] for leg in legs_),
        "sports": sorted({leg["sport"] for leg in legs_}), "commence_time": legs_[0]["commence_time"],
        "last_start": max(leg["commence_time"] for leg in legs_),
        "same_game": len({leg["event_id"] for leg in legs_}) < n,
        "hit_prob": hit, "prob_lose": 1 - hit, "break_even_payout": 1 / hit if hit > 0 else None,
        "ev_per_100": 100 * (pay * hit - 1),
    }
    if n == 2 and not custom:
        out["flex_ev_per_100"] = 100 * flex_ev(legs_[0]["fair_prob"], legs_[1]["fair_prob"])
    return out


def lineup_problems(legs_: list[dict]) -> list[str]:
    """Why PrizePicks wouldn't take this lineup (empty: it would). 2 to 6 picks, no player twice, and players from
    at least two teams (a leg's `team`, when known: two picks from one game are fine if the players are opponents)."""
    out = []
    n = len(legs_)
    if n < 2 or n > config.PICKEM_MAX_PICKS:
        out.append(f"A lineup has 2 to {config.PICKEM_MAX_PICKS} picks.")
    names = [_player(leg) for leg in legs_]
    if len(set(names)) < len(names):
        out.append("The same player is in this lineup twice. Pick different players.")
    teams = [leg.get("team") for leg in legs_]
    if n >= 2 and all(teams) and len(set(teams)) == 1:
        out.append("PrizePicks needs players from at least two teams.")
    return out


def _player(leg: dict) -> tuple:
    return (leg["sport"], props.norm_name(leg["player"]))


def pair_up(candidates: list[dict], taken_players: set[tuple] = frozenset()) -> list[dict]:
    """Greedy pairing: the best leg with the best leg left from another game. No leg and no player is used
    twice (a player's points and rebounds move together), and only one side of any line can be good."""
    order = sorted(candidates, key=lambda leg: (-leg["fair_prob"], leg["bet_key"]))
    used = set(taken_players)
    out = []
    for i, a in enumerate(order):
        if _player(a) in used:
            continue
        partner = next((b for b in order[i + 1:] if _player(b) not in used and _player(b) != _player(a)
                        and b["event_id"] != a["event_id"]), None)
        if partner is None:
            continue
        used.update({_player(a), _player(partner)})
        out.append(make_entry([a, partner]))
    return out


def best_entries(all_legs: list[dict], now: datetime, limit: int, sports: list[str] | None = None,
                 skip_players: list[dict] = ()) -> list[dict]:
    """The feed's "Best 2-pick" entries: gradeable legs whose games haven't started (and in `sports`), paired
    greedily, best expected value first. Usually a loss, and the card says so. `skip_players`: legs whose players
    are already on another card (an agent entry), so the feed never offers the other side of them."""
    pool = [leg for leg in all_legs if leg.get("gradeable", True) and parse(leg["commence_time"]) > now
            and (sports is None or leg["sport"] in sports)]
    return sorted(pair_up(pool, {_player(leg) for leg in skip_players}), key=lambda e: -e["ev_per_100"])[:limit]


def logged_leg_keys(ledger_entries: list[dict]) -> set[str]:
    return {leg["bet_key"] for e in ledger_entries if e["kind"] == "entry" for leg in e["body"]["legs"]}


def scout(rows: list[dict], now: datetime, used: set[str] = frozenset(), listed: set[tuple] | None = None) -> dict:
    """The Pick'em Scout on the newest prop lines: every PrizePicks leg priced, the guardrails, the pairing.
    Returns {legs, passed, rejections (rule → count), entries (ready to log), below_min, best_legs}."""
    all_legs = legs(rows, now, listed)
    passed, rejected = [], Counter()
    for leg in all_legs:
        fails = leg_rules(leg, now, used)
        if fails:
            rejected.update(fails)
        else:
            passed.append(leg)
    pairs = pair_up(passed)
    entries, below = [], []
    for e in pairs:
        if e["ev_per_100"] >= 100 * config.PICKEM_MIN_EV:
            e["stake"] = oddsmath.paper_stake(e["hit_prob"], config.PICKEM_POWER2, config.PAPER_BANKROLL,
                                              config.KELLY_FRACTION, config.STAKE_CAP)
            e["scout"] = "pickem"
            e["method"] = ("Each leg's fair chance is the sportsbooks' no-vig chance for the same player, stat and "
                           "line. The legs are in different games, so the chance both hit is the product.")
            entries.append(e)
        else:
            below.append({"bet": e["bet"], "ev_per_100": round(e["ev_per_100"], 2)})
    top = sorted(all_legs, key=lambda leg: -leg["fair_prob"])[:5]
    be = power_break_even()
    tally = {"legs": len(all_legs), "near_even": sum(1 for leg in all_legs if 0.45 <= leg["fair_prob"] <= 0.55),
             "over_min": sum(1 for leg in all_legs if leg["fair_prob"] >= config.PICKEM_MIN_LEG),
             "over_break_even": sum(1 for leg in all_legs if leg["fair_prob"] >= be),
             "best": ({"pick": top[0]["pick"], "fair_prob": top[0]["fair_prob"], "league": top[0]["league"]}
                      if top else None),
             "best_entry": (max(({"bet": e["bet"], "ev_per_100": e["ev_per_100"]} for e in pair_up(all_legs)),
                                key=lambda x: x["ev_per_100"], default=None))}
    return {"legs": len(all_legs), "passed": len(passed), "rejections": dict(rejected), "entries": entries,
            "tally": tally,
            "below_min": below[:10],
            "best_legs": [{"pick": leg["pick"], "fair_prob": round(leg["fair_prob"], 4), "books": len(leg["books"]),
                           "rules_failed": leg_rules(leg, now, used)} for leg in top]}


def ledger_body(entry: dict, now: datetime) -> dict:
    """What goes into the ledger: the entry and its legs, numbers at full precision."""
    keep = ("bet_key", "sport", "event_id", "commence_time", "home_team", "away_team", "market", "player", "side",
            "point", "pick", "fair_prob", "fair_source", "books", "priced_at")
    return {"entry_key": entry["entry_key"], "scout": "pickem", "venue": VENUE, "play": "power", "picks": 2,
            "payout": entry["payout"], "bet": entry["bet"], "sports": entry["sports"],
            "commence_time": entry["commence_time"], "last_start": entry["last_start"],
            "legs": [{k: leg[k] for k in keep} for leg in entry["legs"]],
            "hit_prob": entry["hit_prob"], "ev_per_100": entry["ev_per_100"],
            "flex_ev_per_100": entry["flex_ev_per_100"], "stake": entry["stake"], "method": entry["method"],
            "logged_for": iso(now)}


def log_entries(entries: list[dict], now: datetime, ledger) -> tuple[list[dict], list[str]]:
    """Append each entry to the ledger (refused ones are reported, never retried)."""
    from advantagelab.ledger import LedgerError

    logged, refused = [], []
    for e in entries:
        try:
            entry = ledger.append_entry(ledger_body(e, now), now)
            logged.append({"seq": entry["seq"], "bet": e["bet"], "ev_per_100": round(e["ev_per_100"], 2),
                           "event_ids": [leg["event_id"] for leg in e["legs"]], "hash": entry["hash"][:12]})
        except LedgerError as exc:
            refused.append(f"{e['bet']}: {exc}")
    return logged, refused


# --- the running tally (derived/pickem.json) ------------------------------------------------------------------

TALLY_REL = "derived/pickem.json"


def record(report: dict, logged: int, now: datetime) -> dict:
    """Add one scout run to the running tally the Scoreboard shows: how many PrizePicks lines were priced, how many
    sat near an even chance, how many cleared the bar, and the best pick and entry seen. Most runs log nothing,
    and this is the record of that."""
    from advantagelab import snapshots

    t = report["tally"]
    doc = snapshots.load_json(TALLY_REL) or {"since": iso(now), "runs": 0, "legs": 0, "near_even": 0, "over_min": 0,
                                             "over_break_even": 0, "entries": 0, "best": None, "best_entry": None}
    doc["runs"] += 1
    for k in ("legs", "near_even", "over_min", "over_break_even"):
        doc[k] += t[k]
    doc["entries"] += logged
    if t["best"] and (not doc["best"] or t["best"]["fair_prob"] > doc["best"]["fair_prob"]):
        doc["best"] = {**t["best"], "at": iso(now)}
    if t["best_entry"] and (not doc["best_entry"] or t["best_entry"]["ev_per_100"] > doc["best_entry"]["ev_per_100"]):
        doc["best_entry"] = {**t["best_entry"], "at": iso(now)}
    doc["last"] = {"at": iso(now), **{k: t[k] for k in ("legs", "near_even", "over_min", "over_break_even")},
                   "best": t["best"], "best_entry": t["best_entry"], "logged": logged}
    snapshots.save_json(TALLY_REL, doc)
    return doc


def load() -> dict | None:
    from advantagelab import snapshots

    return snapshots.load_json(TALLY_REL)


# --- grading --------------------------------------------------------------------------------------------------

_NUMBER = re.compile(r"^\s*(-?\d+(?:\.\d+)?)")


def stat_value(row: dict) -> tuple[str, float | None]:
    """('value', 31.0), ('dnp', None) or ('unknown', None) from a settled Kalshi prop row's expiration_value."""
    text = str(row.get("expiration_value") or "")
    if "dnp" in text.lower() or "did not play" in text.lower():
        return "dnp", None
    m = _NUMBER.match(text)
    if m:
        return "value", float(m.group(1))
    return "unknown", None


def final_stat(rows: list[dict]) -> tuple[str, float | None]:
    """A player's final stat in one game, from all of that game's settled Kalshi rungs for the player and stat.

    Each rung's expiration_value is the stat when that rung settled. A rung that settles "no" settles after the
    game, so its value is the final. A rung that settles "yes" can settle as soon as it's reached, during the game,
    so its value is only a floor (Dec 4: Wembanyama's 20+ rung says 24, his 30+ says 34, his 45+ "no" says 40, and
    he scored 40). Returns ('value', final) when a "no" rung gives it, ('at_least', floor) when every rung settled
    "yes", ('dnp', None), or ('unknown', None) when nothing settled or the rungs contradict each other."""
    kinds = [(stat_value(r), r) for r in rows if r.get("status") in ("settled", "finalized") or r.get("result")]
    if any(k == "dnp" for (k, _), _r in kinds):
        return "dnp", None
    known = [(v, r) for (k, v), r in kinds if k == "value"]
    if not known:
        return "unknown", None
    finals = {v for v, r in known if r.get("result") == "no"}
    floor = max(v for v, _r in known)
    if not finals:
        return "at_least", floor
    if len(finals) != 1 or max(finals) < floor:
        return "unknown", None
    final = finals.pop()
    for v, r in known:                       # every rung's result must agree with the final
        strike = r.get("floor_strike")
        if strike is None:
            continue
        if (r.get("result") == "yes") != (final > float(strike)):
            return "unknown", None
    return "value", final


def leg_result(leg: dict, kind: str, value: float | None) -> str | None:
    """win / loss / tie / dnp for a leg, or None if unknown. kind 'at_least': `value` is only a floor, so the leg
    is decided only if its line is below it."""
    if kind == "dnp":
        return "dnp"
    if kind == "at_least" and value is not None:
        if value > leg["point"]:
            return "win" if leg["side"] == "Over" else "loss"
        return None
    if kind != "value" or value is None:
        return None
    diff = value - leg["point"] if leg["side"] == "Over" else leg["point"] - value
    return "win" if diff > 0 else "loss" if diff < 0 else "tie"


def entry_result(results: list[str], payout: float | None = None, custom: bool = False) -> tuple[str, float]:
    """(result, payout multiple) for a Power Play from its legs' results, by PrizePicks' rules.

    2 picks: a player who didn't play refunds the entry, a hit and a tie pay 1.5x, two ties refund.
    3 to 6 picks: a tie or a player who didn't play takes that pick out, and the lineup is paid as the smaller one
    (a 4-pick with one tie and three hits pays the 3-pick payout). Fewer than 2 picks left: refunded.
    `payout`: the lineup's payout when every pick hits (default: the standard table). `custom`: a lineup with a goblin
    or demon, whose smaller-lineup payout isn't published, so a tie or a player who didn't play refunds it."""
    n = len(results)
    full = payout if payout is not None else power_payout(n)
    if n == 2 and not custom:
        if "dnp" in results:
            return "void", 1.0                 # a player who didn't play: the 2-pick entry is refunded
        if "loss" in results:
            return "loss", 0.0
        wins, ties = results.count("win"), results.count("tie")
        if wins == 2:
            return "win", full
        if wins == 1 and ties == 1:
            return "partial", TIE_WITH_HIT
        return "void", 1.0                     # two ties: one pick left, under the minimum, so refunded
    if "loss" in results:
        return "loss", 0.0
    wins = results.count("win")
    if wins == n:
        return "win", full
    if custom or wins < 2:
        return "void", 1.0
    return "partial", power_payout(wins)


def settled_index(settled_rows: list[dict]) -> dict[tuple, dict[str, list[dict]]]:
    """(sport, series, Kalshi event code) → Kalshi player name → settled rows."""
    from advantagelab.kalshi_venue import PROP_SERIES, kalshi_player

    out: dict[tuple, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for r in settled_rows:
        if r.get("series") not in PROP_SERIES or not r.get("event_ticker"):
            continue
        code = r["event_ticker"].split("-", 1)[-1]
        out[(r.get("sport"), r["series"], code)][kalshi_player(r)].append(r)
    return out


def settle_leg(leg: dict, index: dict) -> dict:
    """The leg's result from Kalshi's settlement: {result (None while unknown), value, kalshi_name, ticker}."""
    from advantagelab.kalshi_venue import SERIES_OF_PROP, match_games

    series = SERIES_OF_PROP.get(leg["market"])
    out = {"result": None, "value": None, "kalshi_name": None, "ticker": None}
    if not series:
        return out
    game_row = {k: leg[k] for k in ("sport", "event_id", "home_team", "away_team", "commence_time")}
    codes = [code for (sport, s, code) in index if sport == leg["sport"] and s == series]
    fake = [{"sport": leg["sport"], "event_ticker": f"{series}-{code}"} for code in codes]
    games = match_games([game_row], fake, leg["sport"])
    code = next((c for c, g in games.items() if g["event_id"] == leg["event_id"]), None)
    if not code:
        return out
    players = index[(leg["sport"], series, code)]
    name = props.match_name(leg["player"], set(players))
    if not name:
        return out
    rows = [r for r in players[name] if r.get("status") in ("settled", "finalized") or r.get("result")]
    kind, value = final_stat(rows)           # nothing settled, or rungs that contradict each other: wait, never guess
    result = leg_result(leg, kind, value)
    if result is None:
        return out
    out.update(result=result, value=value if kind == "value" else None, kalshi_name=name,
               ticker=rows[0].get("market_ticker"), dnp=kind == "dnp")
    return out


def closing_for_leg(leg: dict, rows: list[dict], start: datetime, after: datetime | None) -> dict:
    """The sportsbooks' last prop pull before the start (after the pick): the leg's fair chance then, and
    PrizePicks' own line then (did the line move toward the pick?)."""
    before = [r for r in rows if parse(r["ts"]) < start and (after is None or parse(r["ts"]) > after)]
    if not before:
        return {"at": None, "fair_prob": None, "line": None, "beat_close": None,
                "note": "No prop prices were recorded between the pick and the start"}
    last = max(r["ts"] for r in before)
    snap = [r for r in before if r["ts"] == last]
    me = {"event_id": leg["event_id"], "market": leg["market"], "player": leg["player"], "side": leg["side"],
          "point": leg["point"], "book": VENUE}
    info = props.fairs(snap + [me]).get(leg["bet_key"])
    pp = [r for r in snap if r.get("book") == VENUE and r.get("player") == leg["player"]
          and r.get("market") == leg["market"] and r.get("side") == leg["side"] and r.get("point") is not None]
    line = float(pp[0]["point"]) if pp else None
    beat = None
    if line is not None:
        moved = (line - leg["point"]) if leg["side"] == "Over" else (leg["point"] - line)
        beat = 1 if moved > 0 else 0 if moved < 0 else None
    return {"at": last, "fair_prob": info["fair"] if info else None, "line": line, "beat_close": beat,
            "note": "" if info else "The sportsbooks no longer priced this line at close"}


def grade_entry(entry: dict, leg_settles: list[dict], closes: list[dict], now: datetime) -> dict:
    body = entry["body"]
    results = [s["result"] for s in leg_settles]
    res, multiple = entry_result(results)
    stake = body["stake"]
    c = [x.get("fair_prob") for x in closes]
    return {
        "pick_seq": entry["seq"], "kind": "entry", "entry_key": body["entry_key"], "scout": "pickem",
        "venue": VENUE, "bet": body["bet"], "sports": body["sports"], "result": res, "multiple": multiple,
        "stake": stake, "profit": round(stake * (multiple - 1), 2), "return_per_100": 100 * (multiple - 1),
        "outcome": {"win": 1, "loss": 0}.get(res), "hit_prob_at_pick": body["hit_prob"],
        "ev_at_close": (100 * power_ev(c[0], c[1], body["payout"]) if all(x is not None for x in c) else None),
        "legs": [{"bet_key": leg["bet_key"], "pick": leg["pick"], "result": s["result"], "value": s["value"],
                  "kalshi_name": s.get("kalshi_name"), "fair_prob_at_pick": leg["fair_prob"],
                  "fair_prob_at_close": cl.get("fair_prob"), "line_at_close": cl.get("line"),
                  "beat_close": cl.get("beat_close"), "close_note": cl.get("note")}
                 for leg, s, cl in zip(body["legs"], leg_settles, closes)],
        "graded_at": iso(now), "grader_version": GRADER_VERSION,
    }


def void_entry(entry: dict, now: datetime, note: str) -> dict:
    body = entry["body"]
    return {"pick_seq": entry["seq"], "kind": "entry", "entry_key": body["entry_key"], "scout": "pickem",
            "venue": VENUE, "bet": body["bet"], "sports": body["sports"], "result": "void", "multiple": 1.0,
            "stake": body["stake"], "profit": 0.0, "return_per_100": 0.0, "outcome": None,
            "hit_prob_at_pick": body["hit_prob"], "ev_at_close": None, "legs": [], "note": note,
            "graded_at": iso(now), "grader_version": GRADER_VERSION}


def load_leg_rows(leg: dict, start: datetime, now: datetime) -> list[dict]:
    """Every prop row we recorded for the leg's player and stat in its game (pick and closing pulls)."""
    from advantagelab import referee, snapshots

    rows = []
    for day in referee._days(start, 1, 0, now):
        for f in snapshots.list_rows("odds_api", day, leg["sport"], "props_"):
            if f["label"].endswith(leg["event_id"]):
                rows += [r for r in snapshots.read_rows(f["rel"])
                         if r.get("player") == leg["player"] and r.get("market") == leg["market"]]
    return rows


def load_settled(legs_: list[dict], now: datetime) -> list[dict]:
    """Settled Kalshi prop rows for the legs' sports and days (the hourly settled snapshots)."""
    from advantagelab import referee

    rows = []
    for sport in sorted({leg["sport"] for leg in legs_}):
        starts = [parse(leg["commence_time"]) for leg in legs_ if leg["sport"] == sport]
        rows += list(referee.load_prop_settlements(sport, starts, now).values())
    return rows


def pending(ledger_entries: list[dict]) -> list[dict]:
    graded = {}
    for e in ledger_entries:
        if e["kind"] == "grade" and e["body"].get("kind") == "entry":
            graded[e["body"]["pick_seq"]] = e["body"].get("grader_version", 0)
    return [e for e in ledger_entries if e["kind"] == "entry" and graded.get(e["seq"], -1) < GRADER_VERSION]


def grade_all(now: datetime, ledger=None, settled_rows: list[dict] | None = None, leg_loader=load_leg_rows) -> dict:
    """Grade every logged entry whose legs Kalshi has settled. Voided after VOID_AFTER_HOURS without it."""
    from advantagelab.ledger import Ledger
    from advantagelab.referee import VOID_AFTER_HOURS

    ledger = ledger or Ledger()
    todo = [e for e in pending(ledger.entries()) if parse(e["body"]["last_start"]) < now]
    report = {"pending": len(todo), "graded": [], "voided": [], "waiting": 0, "errors": []}
    if not todo:
        return report
    if settled_rows is None:
        settled_rows = load_settled([leg for e in todo for leg in e["body"]["legs"]], now)
    index = settled_index(settled_rows)
    for e in todo:
        body = e["body"]
        try:
            settles = [settle_leg(leg, index) for leg in body["legs"]]
            if all(s["result"] for s in settles):
                closes = []
                for leg in body["legs"]:
                    start = parse(leg["commence_time"])
                    closes.append(closing_for_leg(leg, leg_loader(leg, start, now), start, parse(leg["priced_at"])))
                g = grade_entry(e, settles, closes, now)
                ledger.append_grade(g, now)
                report["graded"].append({"seq": e["seq"], "bet": body["bet"], "result": g["result"], "profit": g["profit"]})
            elif now - parse(body["last_start"]) > timedelta(hours=VOID_AFTER_HOURS):
                ledger.append_grade(void_entry(e, now, f"Kalshi hadn't settled every leg {VOID_AFTER_HOURS} hours "
                                                       "after the start, so the entry was voided"), now)
                report["voided"].append({"seq": e["seq"], "bet": body["bet"]})
            else:
                report["waiting"] += 1
        except Exception as exc:  # noqa: BLE001  one bad entry never blocks the rest
            log.exception("Grading entry %s failed", e["seq"])
            report["errors"].append({"seq": e["seq"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})
    return report


# --- the scoreboard -----------------------------------------------------------------------------------------

def entry_items(ledger_entries: list[dict]) -> list[dict]:
    """Every logged entry with its latest grade and each leg's result (None while open)."""
    grades = {}
    for e in ledger_entries:
        if e["kind"] == "grade" and e["body"].get("kind") == "entry":
            grades[e["body"]["pick_seq"]] = e["body"]
    items = []
    for e in ledger_entries:
        if e["kind"] != "entry":
            continue
        b, g = e["body"], grades.get(e["seq"])
        status = "open" if g is None else "void" if g["result"] == "void" else "graded"
        graded_legs = {x["bet_key"]: x for x in (g or {}).get("legs", [])}
        items.append({"seq": e["seq"], "logged_at": e["logged_at"], "hash": e["hash"][:12], "status": status,
                      "bet": b["bet"], "sports": b["sports"], "commence_time": b["commence_time"],
                      "hit_prob": b["hit_prob"], "ev_per_100": b["ev_per_100"], "stake": b["stake"],
                      "result": g["result"] if g else None, "return_per_100": g["return_per_100"] if g else None,
                      "profit": g["profit"] if g else None, "ev_at_close": g.get("ev_at_close") if g else None,
                      "legs": [{"pick": leg["pick"], "fair_prob": leg["fair_prob"],
                                **{k: (graded_legs.get(leg["bet_key"]) or {}).get(k)
                                   for k in ("result", "value", "beat_close", "fair_prob_at_close", "line_at_close")}}
                               for leg in b["legs"]]})
    return items


def view(ledger_entries: list[dict], tally: dict | None = None) -> dict | None:
    """The Scoreboard's pick'em section: entries, their record and return, the legs' calibration, and the
    running tally of every PrizePicks line priced (most runs log nothing)."""
    from advantagelab.scoreboard import interval

    items = entry_items(ledger_entries)
    if not items and not tally:
        return None
    legs_done = [leg for i in items if i["status"] == "graded" for leg in i["legs"] if leg["result"] in ("win", "loss")]
    graded = [i for i in items if i["status"] == "graded"]
    ret = interval([i["return_per_100"] for i in graded])
    closing = [i["ev_at_close"] for i in graded if i["ev_at_close"] is not None]
    beat = [x["beat_close"] for x in legs_done if x.get("beat_close") is not None]
    hits = [1 if x["result"] == "win" else 0 for x in legs_done]
    fairs = [x["fair_prob"] for x in legs_done]
    return {
        "entries": len(items), "open": sum(1 for i in items if i["status"] == "open"), "graded": len(graded),
        "voided": sum(1 for i in items if i["status"] == "void"),
        "wins": sum(1 for i in graded if i["result"] == "win"), "losses": sum(1 for i in graded if i["result"] == "loss"),
        "partial": sum(1 for i in graded if i["result"] == "partial"),
        "return_per_100": ret, "profit": round(sum(i["profit"] for i in graded), 2),
        "expected_per_100": (sum(i["ev_per_100"] for i in graded) / len(graded)) if graded else None,
        "closing_ev": {"n": len(closing), "mean": sum(closing) / len(closing) if closing else None},
        "legs": {"n": len(hits), "hit_rate": sum(hits) / len(hits) if hits else None,
                 "avg_fair": sum(fairs) / len(fairs) if fairs else None,
                 "brier": oddsmath.brier(fairs, hits) if hits else None,
                 "beat_close": {"n": len(beat), "share": sum(beat) / len(beat) if beat else None}},
        "break_even": power_break_even(), "flex_break_even": flex_break_even(),
        "random_per_100": 100 * power_ev(0.5, 0.5),
        "recent": sorted(items, key=lambda i: -i["seq"])[:12],
        "tally": tally,
    }
