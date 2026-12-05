"""Mock bets: a user's play-money bets on feed cards. Human in the loop: nothing is placed until the user
confirms an amount, and the price they confirmed is the price they get (or they're asked again).

Rules:
- Any stake from $0.01 to $100,000, in cents. No bankroll.
- The price is the newest recorded price for that bet at that venue (quotes.py), at the moment of
  confirming. If it differs from the price the user saw, nothing is placed and the new price is returned,
  like a sportsbook's "odds changed" prompt.
- Refused once the game has started. Can be cancelled until the start; after that it stands.
- Graded after the game with the referee's own settle(): win, loss, push, or void if no final score
  arrives within 4 days. Settled bets never change again.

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
        "wins": sum(1 for b in settled if b["result"] == "win"),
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
    open_bets = [b for b in backend.open_bets() if parse(b["commence_time"]) <= now
                 and (which == "all" or (which == "props") == is_prop(b.get("market")))]
    report = {"settled": 0, "voided": 0, "waiting": 0, "errors": []}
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
