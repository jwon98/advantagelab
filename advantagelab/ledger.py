"""The ledger: an append-only, hash-chained record of every agent pick and every grade.

Why: anyone can claim a 60% win rate after the fact. Here each pick is written before its game starts,
and each entry stores the hash of the entry before it. Changing or deleting any past entry breaks every
hash after it, and verify() says where. The latest head hash is also copied to Cloud Storage after each
run, as an outside reference point.

Entry: {seq, kind, logged_at, body, prev_hash, hash}
  kind "pick":  body is the pick from the Risk Manager (bet, venue, price, fair chance, stake, ...)
  kind "arb":   body is a Logic Scout finding: two Kalshi contracts, their cost with fees, the locked-in
               paper profit per pair (it pays at least $1 whatever happens, so no grade is needed)
  kind "forecast": body is the Forecaster's view of one game before it starts (its chance, margin and total,
               the market's at the same moment, its reasons and news). Graded on the Scoreboard, not here.
  kind "entry": body is a Pick'em Scout entry: two PrizePicks picks in different games (a 2-pick Power Play
               that pays 3x if both hit), each with the sportsbooks' fair chance at the moment it was logged.
  kind "grade": body is {pick_seq, bet_key, result, profit, clv, ...}. Entries get grades too, with
                kind "entry" in the body and pick_seq = the entry's seq. A later grade of the same pick
                replaces an earlier one (for example after a grading bug fix). The old one stays visible.

Storage: Firestore (advantagelab/ledger, entries in the subcollection "entries") or memory (tests).
There is no update or delete in this module, by design.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime

from advantagelab import config
from advantagelab.timeutil import iso, parse

log = logging.getLogger("advantagelab.ledger")
GENESIS = "0" * 64


class LedgerError(Exception):
    pass


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def entry_hash(seq: int, kind: str, logged_at: str, body: dict, prev_hash: str) -> str:
    payload = canonical({"seq": seq, "kind": kind, "logged_at": logged_at, "body": body, "prev_hash": prev_hash})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_entry(head: dict, kind: str, body: dict, logged_at: str) -> dict:
    seq = head["seq"] + 1
    prev = head["hash"]
    return {"seq": seq, "kind": kind, "logged_at": logged_at, "body": body, "prev_hash": prev,
            "hash": entry_hash(seq, kind, logged_at, body, prev)}


def verify_entries(entries: list[dict]) -> dict:
    """Check the whole chain. Returns {ok, entries, head, broken_at, problem}."""
    prev, expected_seq = GENESIS, 1
    for e in sorted(entries, key=lambda x: x["seq"]):
        problem = None
        if e["seq"] != expected_seq:
            problem = f"entry {expected_seq} is missing"
        elif e["prev_hash"] != prev:
            problem = f"entry {e['seq']} doesn't point to the entry before it"
        elif entry_hash(e["seq"], e["kind"], e["logged_at"], e["body"], e["prev_hash"]) != e["hash"]:
            problem = f"entry {e['seq']} was changed after it was written"
        if problem:
            return {"ok": False, "entries": len(entries), "head": prev, "broken_at": expected_seq, "problem": problem}
        prev, expected_seq = e["hash"], expected_seq + 1
    return {"ok": True, "entries": len(entries), "head": prev, "broken_at": None, "problem": None}


# --- storage backends ---------------------------------------------------------------------------------------

class MemoryBackend:
    name = "memory"

    def __init__(self) -> None:
        self._entries: list[dict] = []
        self._lock = threading.Lock()

    def append(self, kind: str, body: dict, logged_at: str) -> dict:
        with self._lock:
            head = ({"seq": self._entries[-1]["seq"], "hash": self._entries[-1]["hash"]}
                    if self._entries else {"seq": 0, "hash": GENESIS})
            entry = make_entry(head, kind, body, logged_at)
            self._entries.append(json.loads(canonical(entry)))   # stored as plain JSON, like Firestore
            return entry

    def all(self) -> list[dict]:
        with self._lock:
            return [json.loads(canonical(e)) for e in self._entries]


class FirestoreBackend:
    name = "firestore"

    def __init__(self, root: str = "advantagelab", client=None) -> None:
        from google.cloud import firestore

        self._fs = firestore
        self.db = client or config.firestore_client()
        self.head_ref = self.db.collection(root).document("ledger")
        self.entries_ref = self.head_ref.collection("entries")

    def append(self, kind: str, body: dict, logged_at: str) -> dict:
        body = json.loads(canonical(body))      # what Firestore stores is exactly what was hashed

        @self._fs.transactional
        def txn(t):
            snap = self.head_ref.get(transaction=t)
            head = snap.to_dict() if snap.exists else None
            head = {"seq": head["seq"], "hash": head["hash"]} if head else {"seq": 0, "hash": GENESIS}
            entry = make_entry(head, kind, body, logged_at)
            t.create(self.entries_ref.document(f"{entry['seq']:08d}"), entry)   # fails if it exists
            t.set(self.head_ref, {"seq": entry["seq"], "hash": entry["hash"], "updated_at": logged_at})
            return entry

        return txn(self.db.transaction())

    def all(self) -> list[dict]:
        return [d.to_dict() for d in self.entries_ref.order_by("seq").stream()]


# --- the ledger ---------------------------------------------------------------------------------------------

class Ledger:
    def __init__(self, backend=None) -> None:
        self.backend = backend or default_backend()

    def append_pick(self, pick: dict, now: datetime) -> dict:
        """Log an agent pick. Refused if its game has started or the same bet is already logged."""
        logged_at = iso(now)
        if parse(pick["commence_time"]) <= now:
            raise LedgerError(f"Too late to log {pick['bet']}: the game started at {pick['commence_time']}")
        if pick["bet_key"] in self.bet_keys():
            raise LedgerError(f"Already logged: {pick['bet']}")
        return self.backend.append("pick", pick, logged_at)

    def append_arb(self, finding: dict, now: datetime) -> dict:
        """Log a Logic Scout finding (two Kalshi contracts that pay at least $1 for less, fees included).
        Refused if the same two contracts are already logged, or the markets have closed."""
        if finding.get("close_time") and parse(finding["close_time"]) <= now:
            raise LedgerError("Too late: the markets have closed")
        if finding["key"] in {e["body"].get("key") for e in self.entries() if e["kind"] == "arb"}:
            raise LedgerError("Already logged")
        return self.backend.append("arb", finding, iso(now))

    def append_forecast(self, forecast: dict, now: datetime) -> dict:
        """Log a Forecaster forecast. Refused once the game has started, or if this game already has a
        forecast of the same version (one per game, so it can't be re-rolled until it looks good)."""
        if parse(forecast["commence_time"]) <= now:
            raise LedgerError("Too late: the game has started")
        key = (forecast["event_id"], forecast.get("version"))
        if key in {(e["body"].get("event_id"), e["body"].get("version")) for e in self.entries() if e["kind"] == "forecast"}:
            raise LedgerError("This game already has a forecast")
        return self.backend.append("forecast", forecast, iso(now))

    def append_entry(self, entry: dict, now: datetime) -> dict:
        """Log a Pick'em entry. Refused once any leg's game has started, if the same entry is logged, or if
        either leg is already in a logged entry (one entry per leg, so a good leg can't be counted twice)."""
        if any(parse(leg["commence_time"]) <= now for leg in entry["legs"]):
            raise LedgerError("Too late: a game in this entry has started")
        logged = [e["body"] for e in self.entries() if e["kind"] == "entry"]
        if entry["entry_key"] in {b["entry_key"] for b in logged}:
            raise LedgerError("Already logged")
        used = {leg["bet_key"] for b in logged for leg in b["legs"]}
        if any(leg["bet_key"] in used for leg in entry["legs"]):
            raise LedgerError("A pick in this entry is already in a logged entry")
        return self.backend.append("entry", entry, iso(now))

    def pickem_entries(self) -> list[dict]:
        return [e for e in self.entries() if e["kind"] == "entry"]

    def forecasts(self) -> list[dict]:
        return [e for e in self.entries() if e["kind"] == "forecast"]

    def arbs(self) -> list[dict]:
        return [e for e in self.entries() if e["kind"] == "arb"]

    def append_grade(self, grade: dict, now: datetime) -> dict:
        if "pick_seq" not in grade:
            raise LedgerError("A grade needs the seq of the pick it grades")
        return self.backend.append("grade", grade, iso(now))

    def entries(self) -> list[dict]:
        return self.backend.all()

    def picks(self) -> list[dict]:
        return [e for e in self.entries() if e["kind"] == "pick"]

    def bet_keys(self) -> set[str]:
        return {e["body"]["bet_key"] for e in self.picks()}

    def latest_grades(self) -> dict[int, dict]:
        """pick seq → its most recent grade entry."""
        out = {}
        for e in self.entries():
            if e["kind"] == "grade":
                out[e["body"]["pick_seq"]] = e
        return out

    def verify(self) -> dict:
        return verify_entries(self.entries())


_default = None
_default_lock = threading.Lock()


def default_backend():
    """Firestore unless USE_FIRESTORE=false. One shared backend per process."""
    global _default
    with _default_lock:
        if _default is None:
            if config.USE_FIRESTORE == "false":
                _default = MemoryBackend()
            else:
                _default = FirestoreBackend()
        return _default


def reset_default_backend() -> None:
    global _default
    with _default_lock:
        _default = None
