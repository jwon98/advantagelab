"""Per-user memory across sessions: feed settings (books, sports, bet types, minimum edge) and swipes
(save / pass). The user is the Columbia account Identity-Aware Proxy signs in, so there is no login.

Firestore: "advantagelab_users/{email}" for settings, "advantagelab_swipes/{hash of email + card}" for
swipes. Tests use memory. A swipe can be undone (deleted) right after it's made, as in the feed.

"Bring back passed cards" doesn't delete anything: it stores the time of the reset, and the feed then ignores
passes made before it. The passes stay on record, so the Scoreboard's "your saves vs your passes" is unchanged.

Removing a card from Saved works the same way: the save gets a `removed_at` time and leaves the Saved list, but
it stays on record as a save. The feed treats it like a pass (hidden until the next "Bring back passed cards").
"""

from __future__ import annotations

import hashlib
import threading

from advantagelab import config
from advantagelab.timeutil import iso

MARKETS = ["h2h", "spreads", "totals", "props"]       # "props": every player prop type
FIRST_MARKETS = ["h2h", "spreads", "totals"]          # what settings saved before props existed knew about
# Where the user plays: the sportsbooks and Kalshi, plus pick'em apps (PrizePicks: 2-pick entry cards).
BOOK_CHOICES = list(config.BETTABLE_BOOKS) + sorted(config.DFS_BOOKS)
FIRST_BOOKS = list(config.BETTABLE_BOOKS)             # what settings saved before PrizePicks existed knew about
DEFAULTS_VERSION = 2                   # 2: the default minimum edge went from $2 to $1 per $100 (Dec 7)
OLD_DEFAULT_MIN_EDGE = 0.02
DEFAULT_SETTINGS = {
    "books": list(BOOK_CHOICES),
    "sports": list(config.SPORTS),
    "markets": list(MARKETS),
    "min_edge": config.FEED_MIN_EDGE,   # for "Edge found" cards, and "Above your minimum" on the rest
    "show_best": True,                  # also show "Best price" cards
}


def _eq(field: str, value):
    from google.cloud.firestore_v1.base_query import FieldFilter
    return FieldFilter(field, "==", value)


class SettingsError(ValueError):
    pass


def clean_settings(raw: dict) -> dict:
    """Validate a settings update. Unknown keys are dropped; bad values are refused with a plain reason."""
    out = {}
    if "books" in raw:
        books = [b for b in dict.fromkeys(raw["books"] or []) if b in BOOK_CHOICES]
        if not books:
            raise SettingsError("Pick at least one sportsbook or app.")
        out["books"] = books
        out["books_known"] = list(BOOK_CHOICES)       # apps added later start switched on
    if "sports" in raw:
        sports = [s for s in dict.fromkeys(raw["sports"] or []) if s in config.SPORTS]
        if not sports:
            raise SettingsError("Pick at least one sport.")
        out["sports"] = sports
    if "markets" in raw:
        markets = [m for m in dict.fromkeys(raw["markets"] or []) if m in MARKETS]
        if not markets:
            raise SettingsError("Pick at least one bet type.")
        out["markets"] = markets
        out["markets_known"] = list(MARKETS)          # bet types added later start switched on
    if "min_edge" in raw:
        try:
            v = float(raw["min_edge"])
        except (TypeError, ValueError):
            raise SettingsError("The minimum edge must be a number.") from None
        if not 0 <= v <= config.MAX_EDGE:
            raise SettingsError(f"The minimum edge must be between $0 and ${config.MAX_EDGE * 100:.0f} per $100.")
        out["min_edge"] = v
        out["defaults_v"] = DEFAULTS_VERSION          # a choice made with today's default in view: kept as is
    if "show_best" in raw:
        out["show_best"] = bool(raw["show_best"])
    return out


def swipe_id(user: str, card_id: str) -> str:
    return hashlib.sha1(f"{user}|{card_id}".encode("utf-8")).hexdigest()[:20]


class MemoryBackend:
    name = "memory"

    def __init__(self) -> None:
        self.settings: dict[str, dict] = {}
        self.swipes: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get_settings(self, user):
        with self._lock:
            return dict(self.settings.get(user, {}))

    def put_settings(self, user, values):
        with self._lock:
            self.settings[user] = {**self.settings.get(user, {}), **values}

    def put_swipe(self, doc):
        with self._lock:
            self.swipes[doc["id"]] = dict(doc)

    def delete_swipe(self, sid):
        with self._lock:
            return self.swipes.pop(sid, None) is not None

    def swipes_for(self, user):
        with self._lock:
            return [dict(d) for d in self.swipes.values() if d["user"] == user]


class FirestoreBackend:
    name = "firestore"

    def __init__(self, client=None) -> None:
        self.db = client or config.firestore_client()
        self.users = self.db.collection("advantagelab_users")
        self.swipes = self.db.collection("advantagelab_swipes")

    def get_settings(self, user):
        snap = self.users.document(user).get()
        return (snap.to_dict() or {}).get("settings", {}) if snap.exists else {}

    def put_settings(self, user, values):
        current = self.get_settings(user)
        self.users.document(user).set({"settings": {**current, **values}, "updated_at": iso_now()}, merge=True)

    def put_swipe(self, doc):
        self.swipes.document(doc["id"]).set(doc)

    def delete_swipe(self, sid):
        ref = self.swipes.document(sid)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    def swipes_for(self, user):
        return [d.to_dict() for d in self.swipes.where(filter=_eq("user", user)).stream()]


def iso_now() -> str:
    from advantagelab.timeutil import now_utc

    return iso(now_utc())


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


def get_settings(user: str, backend=None) -> dict:
    stored = (backend or default_backend()).get_settings(user)
    merged = {**DEFAULT_SETTINGS, **stored}
    # a book or sport removed from config since the user saved it is dropped, never shown
    known_books = stored.get("books_known") or FIRST_BOOKS
    merged["books"] = ([b for b in merged["books"] if b in BOOK_CHOICES]
                       + [b for b in BOOK_CHOICES if b not in known_books and b not in merged["books"]]) or list(BOOK_CHOICES)
    merged["sports"] = [s for s in merged["sports"] if s in config.SPORTS] or list(config.SPORTS)
    # a bet type added after the user saved their choice starts switched on
    known = stored.get("markets_known") or FIRST_MARKETS
    merged["markets"] = ([m for m in merged["markets"] if m in MARKETS]
                         + [m for m in MARKETS if m not in known and m not in merged["markets"]]) or list(MARKETS)
    # a minimum edge saved before Dec 7 that equals the old default was most likely never chosen: use the new one
    if stored.get("defaults_v", 1) < DEFAULTS_VERSION and stored.get("min_edge") == OLD_DEFAULT_MIN_EDGE:
        merged["min_edge"] = DEFAULT_SETTINGS["min_edge"]
    for k in ("markets_known", "books_known", "defaults_v"):
        merged.pop(k, None)
    return merged


def reset_passes(user: str, now, backend=None) -> str:
    """Bring back every card the user passed on (their passes stay on record)."""
    at = iso(now)
    (backend or default_backend()).put_settings(user, {"feed_reset_at": at})
    return at


def hidden_cards(swipe_docs: list[dict], reset_at: str | None) -> set[str]:
    """Card ids the feed leaves out: every card in Saved, and passes (or saves removed from Saved) made after the
    last reset."""
    out = set()
    for s in swipe_docs:
        if s["action"] == "save" and not s.get("removed_at"):
            out.add(s["card_id"])
        elif not reset_at or (s.get("removed_at") or s["at"]) > reset_at:
            out.add(s["card_id"])
    return out


def remove_saves(user: str, card_ids: list[str] | None, now, backend=None) -> int:
    """Take cards off the Saved list (`card_ids` None: all of them). They stay on record as saves."""
    backend = backend or default_backend()
    wanted = None if card_ids is None else set(card_ids)
    n = 0
    for s in backend.swipes_for(user):
        if s["action"] == "save" and not s.get("removed_at") and (wanted is None or s["card_id"] in wanted):
            backend.put_swipe({**s, "removed_at": iso(now)})
            n += 1
    return n


def passes_since_reset(swipe_docs: list[dict], reset_at: str | None, now_iso: str) -> int:
    """Passed cards whose game hasn't started: what "Bring back passed cards" would return."""
    return sum(1 for s in swipe_docs if s["action"] == "pass" and (not reset_at or s["at"] > reset_at)
               and (s.get("card") or {}).get("commence_time", "") > now_iso)


def update_settings(user: str, raw: dict, backend=None) -> dict:
    backend = backend or default_backend()
    backend.put_settings(user, clean_settings(raw))
    return get_settings(user, backend)


def record_swipe(user: str, card: dict, action: str, now, backend=None) -> dict:
    if action not in ("save", "pass"):
        raise SettingsError("A swipe is either save or pass.")
    keep = ("id", "kind", "sport", "event_id", "bet_key", "bet", "venue", "price_american", "price_decimal",
            "ev_per_100", "fair_prob", "commence_time", "home_team", "away_team", "market", "side", "point",
            "pick_seq", "venue_name", "league", "player", "settle_ticker", "venue_ref",
            "legs", "payout", "entry_key", "hit_prob", "sports", "last_start")      # the last six: pick'em entries
    doc = {"id": swipe_id(user, card["id"]), "user": user, "card_id": card["id"], "action": action,
           "at": iso(now), "card": {k: card.get(k) for k in keep}}
    (backend or default_backend()).put_swipe(doc)
    return doc


def undo_swipe(user: str, card_id: str, backend=None) -> bool:
    return (backend or default_backend()).delete_swipe(swipe_id(user, card_id))


def swipes(user: str, backend=None) -> list[dict]:
    return sorted((backend or default_backend()).swipes_for(user), key=lambda d: d["at"], reverse=True)
