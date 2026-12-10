"""Mock bets: a user's play-money bets on feed cards. Human in the loop: nothing is placed until the user
confirms an amount, and the price they confirmed is the price they get (or they're asked again).

Rules:
- Any stake from $0.01 to $100,000, in cents. No bankroll.
- The price is the newest recorded price for that bet at that venue (quotes.py), at the moment of
  confirming. If it differs from the price the user saw, nothing is placed and the new price is returned,
  like a sportsbook's "odds changed" prompt.
- Refused once the game has started. Can be cancelled until the start; after that it stands.
- The user can remove any bet from their lists (remove): before the start that also cancels it. After that it
  is hidden (`hidden`): still graded, but out of their record and the Scoreboard's "You" section (kept()), so the
  record always matches the list. The agents' ledger is separate and never changes.
- Graded after the game with the referee's own settle(): win, loss, push, or void if no final score
  arrives within 4 days. Settled bets never change again.

Mock entries (PrizePicks Power Plays of 2 to 6 picks) are mock bets too (kind "entry"): placed only if every pick is
still listed at the same line, paid PrizePicks' standard payout for the number of picks if all hit (or, with a goblin
or demon in the lineup, the payout the user read in the app), graded from Kalshi's settled player stats with
PrizePicks' rules (pickem.py). Cancellable until the first game starts.

Stored per bet in Firestore collection "advantagelab_mock_bets" (field `user` = the IAP email), apart
from the agents' ledger. Tests use the in-memory backend.
"""

from __future__ import annotations

import logging
import math
import threading
import uuid
from datetime import datetime, timedelta

from advantagelab import config, oddsmath, referee
from advantagelab.candidates import is_prop
from advantagelab.timeutil import iso, parse


def _eq(field: str, value):
    from google.cloud.firestore_v1.base_query import FieldFilter
    return FieldFilter(field, "==", value)


log = logging.getLogger("advantagelab.mockbets")
MIN_STAKE, MAX_STAKE = 0.01, 100_000.0
COLLECTION = "advantagelab_mock_bets"


class MockBetError(Exception):
    """A request that can't be placed or changed. The message is shown to the user as is."""


class PriceChanged(MockBetError):
    def __init__(self, quote: dict):
        self.quote = quote
        super().__init__(f"The price changed to {quote['price_american']:+d}. Check it and confirm again.")


# --- storage --------------------------------------------------------------------------------------------------

class MemoryBackend:
    name = "memory"

    def __init__(self) -> None:
        self._docs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def add(self, doc: dict) -> None:
        with self._lock:
            self._docs[doc["id"]] = dict(doc)

    def get(self, bet_id: str) -> dict | None:
        with self._lock:
            d = self._docs.get(bet_id)
            return dict(d) if d else None

    def update(self, bet_id: str, fields: dict) -> None:
        with self._lock:
            self._docs[bet_id].update(fields)

    def by_user(self, user: str) -> list[dict]:
        with self._lock:
            return [dict(d) for d in self._docs.values() if d["user"] == user]

    def open_bets(self) -> list[dict]:
        with self._lock:
            return [dict(d) for d in self._docs.values() if d["status"] == "open"]


class FirestoreBackend:
    name = "firestore"

    def __init__(self, collection: str = COLLECTION, client=None) -> None:
        self.db = client or config.firestore_client()
        self.col = self.db.collection(collection)

    def add(self, doc: dict) -> None:
        self.col.document(doc["id"]).create(doc)

    def get(self, bet_id: str) -> dict | None:
        snap = self.col.document(bet_id).get()
        return snap.to_dict() if snap.exists else None

    def update(self, bet_id: str, fields: dict) -> None:
        self.col.document(bet_id).update(fields)

    def by_user(self, user: str) -> list[dict]:
        return [d.to_dict() for d in self.col.where(filter=_eq("user", user)).stream()]

    def open_bets(self) -> list[dict]:
        return [d.to_dict() for d in self.col.where(filter=_eq("status", "open")).stream()]


_default = None
_default_lock = threading.Lock()


def default_backend():
    global _default
    with _default_lock:
        if _default is None:
            _default = MemoryBackend() if config.USE_FIRESTORE == "false" else FirestoreBackend()
        return _default


def reset_default_backend() -> None:
    global _default
    with _default_lock:
        _default = None


# --- actions --------------------------------------------------------------------------------------------------

def clean_stake(stake) -> float:
    try:
        value = float(stake)
    except (TypeError, ValueError):
        raise MockBetError("Enter an amount in dollars, like 25.") from None
    if not math.isfinite(value) or value < MIN_STAKE:
        raise MockBetError("The amount must be at least $0.01.")
    if value > MAX_STAKE:
        raise MockBetError(f"The most you can mock-bet at once is ${MAX_STAKE:,.0f}.")
    return math.floor(value * 100 + 1e-6) / 100


def place(user: str, quote: dict | None, stake, seen_price_decimal: float, now: datetime,
          backend=None, card: dict | None = None) -> dict:
    """Place a mock bet at `quote` (the current price) if it matches what the user saw."""
    backend = backend or default_backend()
    if not user:
        raise MockBetError("Sign in to place mock bets.")
    if quote is None:
        raise MockBetError("This bet isn't available at that book right now.")
    stake = clean_stake(stake)
    if parse(quote["commence_time"]) <= now:
        raise MockBetError("This game has started, so mock bets are closed.")
    if abs(float(seen_price_decimal) - quote["price_decimal"]) > 1e-9:
        raise PriceChanged(quote)
    d = quote["price_decimal"]
    fair = quote.get("fair_prob")
    doc = {
        "id": uuid.uuid4().hex[:16], "user": user, "status": "open", "placed_at": iso(now),
        "bet_key": quote["bet_key"], "sport": quote["sport"], "event_id": quote["event_id"],
        "commence_time": quote["commence_time"], "home_team": quote["home_team"], "away_team": quote["away_team"],
        "market": quote["market"], "side": quote["side"], "point": quote["point"], "bet": quote["bet"],
        "player": quote.get("player"), "settle_ticker": quote.get("settle_ticker"),
        "venue": quote["venue"], "venue_name": quote.get("venue_name", quote["venue"]),
        "venue_ref": quote.get("venue_ref"),
        "price_decimal": d, "price_american": quote["price_american"],
        "priced_at": quote["priced_at"], "price_age_minutes": quote.get("age_minutes"),
        "stake": stake, "to_win": round(stake * (d - 1), 2),
        "fair_prob": fair, "prob_lose": None if fair is None else 1 - fair,
        "expected_profit": None if fair is None else round(stake * (fair * d - 1), 2),
        "card": card or None,
        "result": None, "profit": None, "settled_at": None,
    }
    backend.add(doc)
    log.info("Mock bet %s placed: %s at %s %+d, $%.2f", doc["id"], doc["bet"], doc["venue"],
             doc["price_american"], stake)
    return doc


def place_entry(user: str, leg_keys: list[str], stake, now: datetime, current_legs: list[dict],
                current_lines: dict[tuple, float] | None = None, backend=None, card: dict | None = None,
                payout: float | None = None, alt_legs: list[dict] | None = None) -> dict:
    """Place a mock PrizePicks Power Play of 2 to 6 picks. `current_legs`: the standard lines priced now
    (QuoteBook.pickem_legs, each with `team` when known). `alt_legs`: goblins and demons priced now. A lineup with a
    goblin or demon needs `payout`, the one PrizePicks shows for it (those payouts aren't published), from 1.01x to
    1000x. Otherwise the standard payout for the number of picks. `current_lines`: (event_id, market, player, side) →
    PrizePicks' line now, to say what moved."""
    from advantagelab import pickem

    backend = backend or default_backend()
    if not user:
        raise MockBetError("Sign in to place mock bets.")
    keys = list(dict.fromkeys(leg_keys or []))
    if not 2 <= len(keys) <= config.PICKEM_MAX_PICKS:
        raise MockBetError(f"A lineup needs 2 to {config.PICKEM_MAX_PICKS} different picks.")
    stake = clean_stake(stake)
    by_key = {leg["bet_key"]: leg for leg in [*current_legs, *(alt_legs or [])] if leg.get("fair_prob") is not None}
    legs = []
    for k in keys:
        leg = by_key.get(k)
        if leg is None:
            parts = k.split("|")
            line = ((current_lines or {}).get((parts[0], parts[1], parts[2], parts[3]))
                    if len(parts) == 5 and parts[0] != "alt" else None)
            who = (parts[3] if parts[0] == "alt" else parts[2]) if len(parts) == 5 else "A player"
            raise MockBetError(f"{who}'s line at PrizePicks is now {line:g}. Check the new line and try again."
                               if line is not None else f"{who}'s pick isn't available at PrizePicks right now.")
        legs.append(leg)
    if any(parse(leg["commence_time"]) <= now for leg in legs):
        raise MockBetError("A game in this lineup has started, so mock entries are closed.")
    problems = pickem.lineup_problems(legs)
    if problems:
        raise MockBetError(problems[0])
    if not all(leg.get("gradeable", True) for leg in legs):
        raise MockBetError("Kalshi doesn't list one of these players, so the entry couldn't be graded.")
    custom = any(leg.get("kind") in ("goblin", "demon") for leg in legs)
    if custom:
        try:
            payout = float(payout)
        except (TypeError, ValueError):
            payout = None
        if payout is None or not math.isfinite(payout) or not 1.01 <= payout <= 1000:
            raise MockBetError("Type the payout PrizePicks shows for this lineup (from 1.01x to 1000x).")
        payout = round(payout, 2)
    e = pickem.make_lineup(legs, payout if custom else None)
    keep = ("bet_key", "sport", "event_id", "commence_time", "home_team", "away_team", "market", "player", "side",
            "point", "pick", "fair_prob", "priced_at", "kind", "team")
    doc = {
        "id": uuid.uuid4().hex[:16], "user": user, "status": "open", "kind": "entry", "placed_at": iso(now),
        "bet_key": e["entry_key"], "entry_key": e["entry_key"], "sport": e["legs"][0]["sport"], "sports": e["sports"],
        "event_id": None, "commence_time": e["commence_time"], "last_start": e["last_start"],
        "home_team": None, "away_team": None, "market": pickem.MARKET, "side": None, "point": None, "bet": e["bet"],
        "player": None, "settle_ticker": None, "venue": pickem.VENUE, "venue_name": pickem.VENUE_NAME, "venue_ref": None,
        "legs": [{k: leg.get(k) for k in keep} for leg in e["legs"]], "picks": e["picks"], "payout": e["payout"],
        "custom_payout": custom, "same_game": e["same_game"],
        "price_decimal": e["payout"], "price_american": round(oddsmath.decimal_to_american(e["payout"])),
        "priced_at": min(leg["priced_at"] for leg in legs), "price_age_minutes": max(leg.get("age_minutes") or 0 for leg in legs),
        "stake": stake, "to_win": round(stake * (e["payout"] - 1), 2),
        "fair_prob": e["hit_prob"], "prob_lose": e["prob_lose"],
        "expected_profit": round(stake * e["ev_per_100"] / 100, 2),
        "card": card or None, "result": None, "profit": None, "settled_at": None,
    }
    backend.add(doc)
    log.info("Mock entry %s placed: %s, $%.2f at %sx", doc["id"], doc["bet"], stake, doc["payout"])
    return doc


def props_name(leg: dict) -> str:
    from advantagelab.props import norm_name

    return norm_name(leg.get("player"))


def cancel(user: str, bet_id: str, now: datetime, backend=None) -> dict:
    backend = backend or default_backend()
    doc = backend.get(bet_id)
    if not doc or doc["user"] != user:
        raise MockBetError("Mock bet not found.")
    if doc["status"] != "open":
        raise MockBetError("Only open mock bets can be cancelled.")
    if parse(doc["commence_time"]) <= now:
        raise MockBetError("The game has started, so this mock bet stands.")
    backend.update(bet_id, {"status": "cancelled", "cancelled_at": iso(now)})
    return backend.get(bet_id)


def remove(user: str, now: datetime, bet_ids: list[str] | None = None, status: str | None = None,
           backend=None) -> dict:
    """Take mock bets off the user's lists: the ones in `bet_ids`, or every bet with `status` ("open" or
    "settled"). An open bet whose game hasn't started is cancelled as well. Anything else is still graded but
    hidden, and kept() leaves it out of the user's record."""
    if bet_ids is None and status not in ("open", "settled"):
        raise MockBetError("Say which mock bets to remove.")
    backend = backend or default_backend()
    wanted = None if bet_ids is None else set(bet_ids)
    out = {"removed": 0, "cancelled": 0}
    for b in backend.by_user(user):
        if b.get("hidden") or b["status"] == "cancelled":
            continue
        if (wanted is not None and b["id"] not in wanted) or (status and b["status"] != status):
            continue
        fields = {"hidden": True, "hidden_at": iso(now)}
        if b["status"] == "open" and parse(b["commence_time"]) > now:
            fields.update(status="cancelled", cancelled_at=iso(now))
            out["cancelled"] += 1
        backend.update(b["id"], fields)
        out["removed"] += 1
    return out


def kept(bets: list[dict]) -> list[dict]:
    """The bets the user still has: not cancelled, not removed. Their record is computed over these."""
    return [b for b in bets if b["status"] != "cancelled" and not b.get("hidden")]


def list_for(user: str, backend=None) -> list[dict]:
    backend = backend or default_backend()
    return sorted(backend.by_user(user), key=lambda d: d["placed_at"], reverse=True)


def summary(bets: list[dict]) -> dict:
    """Record and money for a user's mock bets. ROI counts settled bets only (voids excluded)."""
    settled = [b for b in bets if b["status"] == "settled" and b["result"] != "void"]
    staked = sum(b["stake"] for b in settled)
    profit = round(sum(b["profit"] for b in settled), 2)
    return {
        "open": sum(1 for b in bets if b["status"] == "open"),
        "open_stake": round(sum(b["stake"] for b in bets if b["status"] == "open"), 2),
        "settled": len(settled),
        "wins": sum(1 for b in settled if b["result"] in ("win", "partial")),     # partial: a pick'em hit + tie
        "losses": sum(1 for b in settled if b["result"] == "loss"),
        "pushes": sum(1 for b in settled if b["result"] == "push"),
        "staked": round(staked, 2), "profit": profit,
        "roi": (profit / staked) if staked else None,
        "expected_profit": round(sum(b["expected_profit"] or 0 for b in settled), 2),
    }


# --- grading --------------------------------------------------------------------------------------------------

def grade_open(now: datetime, results: dict[str, dict] | None = None, backend=None, which: str = "all",
               settlements: dict[str, dict] | None = None) -> dict:
    """Settle every open mock bet whose game has a final score (player props: whose Kalshi contract has
    settled), for all users. `which`: "all", "games" or "props"."""
    backend = backend or default_backend()
    report = {"settled": 0, "voided": 0, "waiting": 0, "errors": []}
    started = [b for b in backend.open_bets() if parse(b["commence_time"]) <= now]
    entries = [b for b in started if b.get("kind") == "entry"]
    if which in ("all", "props") and entries:
        _grade_entries(entries, now, backend, report)
    open_bets = [b for b in started if b.get("kind") != "entry"
                 and (which == "all" or (which == "props") == is_prop(b.get("market")))]
    if not open_bets:
        return report
    games = [b for b in open_bets if not is_prop(b.get("market"))]
    prop_bets = [b for b in open_bets if is_prop(b.get("market"))]
    if results is None:
        results = {}
        for sport in {b["sport"] for b in games}:
            starts = [parse(b["commence_time"]) for b in games if b["sport"] == sport]
            results.update(referee.load_results(sport, starts, now))
    if settlements is None:
        settlements = {}
        for sport in {b["sport"] for b in prop_bets}:
            starts = [parse(b["commence_time"]) for b in prop_bets if b["sport"] == sport]
            settlements.update(referee.load_prop_settlements(sport, starts, now))
    for b in open_bets:
        if is_prop(b.get("market")):
            try:
                res = referee.settle_prop(b, settlements.get(referee.prop_ticker(b)))
                if res:
                    won = {"win": True, "loss": False}.get(res)
                    update = {"status": "settled", "result": res, "settled_at": iso(now),
                              "profit": 0.0 if res == "void" else round(oddsmath.profit(b["stake"], b["price_decimal"], won), 2)}
                    if res == "void":
                        update["note"] = "Kalshi settled this contract without a yes or no, so the bet was voided."
                    backend.update(b["id"], update)
                    report["voided" if res == "void" else "settled"] += 1
                elif now - parse(b["commence_time"]) > timedelta(hours=referee.VOID_AFTER_HOURS):
                    backend.update(b["id"], {"status": "settled", "result": "void", "profit": 0.0, "settled_at": iso(now),
                                             "note": "Kalshi hadn't settled this contract 4 days after the start"})
                    report["voided"] += 1
                else:
                    report["waiting"] += 1
            except Exception as exc:  # noqa: BLE001
                log.exception("Settling mock bet %s failed", b["id"])
                report["errors"].append({"id": b["id"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})
            continue
        result = results.get(b["event_id"])
        try:
            if result and referee.is_final(result):
                res, home, away = referee.settle(b, result)
                won = {"win": True, "loss": False, "push": None}[res]
                backend.update(b["id"], {"status": "settled", "result": res, "home_score": home, "away_score": away,
                                         "profit": round(oddsmath.profit(b["stake"], b["price_decimal"], won), 2),
                                         "settled_at": iso(now)})
                report["settled"] += 1
            elif now - parse(b["commence_time"]) > timedelta(hours=referee.VOID_AFTER_HOURS):
                backend.update(b["id"], {"status": "settled", "result": "void", "profit": 0.0, "settled_at": iso(now),
                                         "note": "No final score 4 days after the start (postponed or cancelled?)"})
                report["voided"] += 1
            else:
                report["waiting"] += 1
        except Exception as exc:  # noqa: BLE001
            log.exception("Settling mock bet %s failed", b["id"])
            report["errors"].append({"id": b["id"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})
    return report


def _grade_entries(entries: list[dict], now: datetime, backend, report: dict) -> None:
    """Settle mock PrizePicks entries from Kalshi's settled player stats, by PrizePicks' rules (pickem.py)."""
    from advantagelab import pickem

    waiting = [b for b in entries if parse(b.get("last_start") or b["commence_time"]) <= now]
    report["waiting"] += len(entries) - len(waiting)
    if not waiting:
        return
    index = pickem.settled_index(pickem.load_settled([leg for b in waiting for leg in b["legs"]], now))
    for b in waiting:
        try:
            settles = [pickem.settle_leg(leg, index) for leg in b["legs"]]
            if all(x["result"] for x in settles):
                results = [x["result"] for x in settles]
                res, multiple = pickem.entry_result(results, b.get("payout"), bool(b.get("custom_payout")))
                backend.update(b["id"], {
                    "status": "settled", "result": res, "settled_at": iso(now), "multiple": multiple,
                    "profit": round(b["stake"] * (multiple - 1), 2),
                    "leg_results": [{"pick": leg["pick"], "result": x["result"], "value": x["value"]}
                                    for leg, x in zip(b["legs"], settles)],
                    **({"note": entry_note(results, res, multiple, b)} if entry_note(results, res, multiple, b) else {})})
                report["voided" if res == "void" else "settled"] += 1
            elif now - parse(b.get("last_start") or b["commence_time"]) > timedelta(hours=referee.VOID_AFTER_HOURS):
                backend.update(b["id"], {"status": "settled", "result": "void", "profit": 0.0, "settled_at": iso(now),
                                         "note": "Kalshi hadn't settled every player's stat 4 days after the start"})
                report["voided"] += 1
            else:
                report["waiting"] += 1
        except Exception as exc:  # noqa: BLE001
            log.exception("Settling mock entry %s failed", b["id"])
            report["errors"].append({"id": b["id"], "error": f"{exc.__class__.__name__}: {exc}"[:200]})


def entry_note(results: list[str], res: str, multiple: float, bet: dict) -> str | None:
    """A plain line on why a mock entry paid less than its full payout (or was refunded)."""
    out = [r for r in results if r in ("dnp", "tie")]
    if not out or res == "loss":
        return None
    what = "A player didn't play" if "dnp" in out and "tie" not in out else "A pick tied" if "dnp" not in out \
        else "A pick tied and a player didn't play"
    if res == "void":
        if bet.get("custom_payout"):
            return f"{what}. This lineup had a goblin or demon, whose smaller-lineup payout isn't published, so it was refunded."
        return f"{what}, so PrizePicks refunds this entry."
    return f"{what}, so the lineup was paid as a smaller one ({multiple:g}x)."
