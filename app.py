"""Advantage Lab web app.

Run locally:   uv run app.py           (http://localhost:8080)
Deployed:      Cloud Run, buildpack entrypoint `uvicorn app:app --host 0.0.0.0 --port $PORT` (see README).

Serves the page (static/) and the JSON API: the feed, settings, swipes and Saved, quotes, mock bets, and
/api/status (when the collector last ran and how many Odds API credits are left). The user comes from the
Identity-Aware Proxy header. No endpoint here ever makes a paid odds call.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel, Field

from advantagelab import (ask, cardbuilder, cardinfo, config, feed, logicwatch, mockbets, pickem, pickemboard, propsfix,
                          quotes, referee, scoreboard, snapshot, snapshots, stats, tracing, users)
from advantagelab.candidates import is_prop
from advantagelab.timeutil import iso, parse
from advantagelab.timeutil import now_utc

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("advantagelab.app")
STATIC = Path(__file__).resolve().parent / "static"

tracing.setup("advantagelab-web")          # Ask questions become traces in Cloud Trace when TRACING=on
app = FastAPI(title="Advantage Lab", description="Agents that hunt for betting edges and grade every pick. Paper trading only.")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class CompressExceptStreams:
    """Gzip responses (the Scoreboard is ~400 KB of JSON, ~10x smaller compressed), except Ask's live step stream,
    which gzip would hold back until enough text piles up."""

    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1000)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/api/ask" and scope["method"] == "POST":
            return await self.app(scope, receive, send)
        return await self.gzip(scope, receive, send)


app.add_middleware(CompressExceptStreams)


@app.middleware("http")
async def revalidate_code(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/static/js/", "/static/css/")):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


def current_user(request: Request) -> str:
    """The signed-in account from Identity-Aware Proxy, e.g. "accounts.google.com:someone@columbia.edu"."""
    header = request.headers.get("x-goog-authenticated-user-email", "")
    email = header.split(":", 1)[-1].strip().lower()
    return email or config.LOCAL_USER


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/health", include_in_schema=False)
def health():
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    return {"user": current_user(request)}


@app.get("/api/status")
def status():
    """What the collector has done, from its shared state file (Cloud Storage when SNAPSHOT_BUCKET is set)."""
    try:
        state = snapshots.load_state()
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read collector state: %s", exc.__class__.__name__)
        state = {}
    credits = state.get("credits") or {}
    return {
        "last_run": state.get("last_run"),
        "credits_left": credits.get("remaining"),
        "credits_used": credits.get("used"),
        "upcoming_games": {sport: len((ev or {}).get("starts") or [])
                           for sport, ev in (state.get("events") or {}).items()},
        "storage": "cloud" if config.SNAPSHOT_BUCKET else "local",
    }


# --- feed, settings, swipes, saved ------------------------------------------------------------------------------

def _book_options() -> list[dict]:
    return [{"key": b, "name": config.BOOK_NAMES.get(b, b), "group": "dfs" if b in config.DFS_BOOKS else "book"}
            for b in users.BOOK_CHOICES]


@app.get("/api/feed")
def get_feed(request: Request):
    user = current_user(request)
    now = now_utc()
    settings = users.get_settings(user)
    book = quotes.current(now)
    swipe_docs = users.swipes(user)
    reset_at = settings.get("feed_reset_at")
    swiped = users.hidden_cards(swipe_docs, reset_at)
    history = feed.cached("history", lambda: feed.load_history(now))
    cards = feed.build(book, feed.ledger_picks(), settings, now, set(), history, feed.ledger_entries())
    placed = _bets_placed(user)
    # One card per similar bet (feed.collapse_similar). A card swiped or bet on takes its look-alikes with it, and
    # a card with a mock bet lives in My bets.
    hidden = set(swiped) | {c["id"] for c in cards if _has_bet(c, placed)}
    cards = feed.collapse_similar(cards, hidden)
    feed.attach_writeups(cards, feed.cached("writeups", lambda: _writeups(now)))
    feed.attach_forecasts(cards, feed.ledger_entries())
    snapshot.attach(cards)
    as_of = {}
    for r in book.rows:
        if r["book"] != "kalshi" and r["book"] not in config.DFS_BOOKS:
            as_of[r["sport"]] = max(as_of.get(r["sport"], ""), r["ts"])
    return {"user": user, "settings": settings, "cards": cards, "generated_at": now.isoformat(),
            "passed": users.passes_since_reset(swipe_docs, reset_at, iso(now)),
            "sportsbook_prices_at": as_of, "book_options": _book_options(),
            "sport_options": [{"key": k, "name": v["label"]} for k, v in config.SPORTS.items()]}


@app.get("/api/card")
def get_card(request: Request, id: str = "", bet_key: str = ""):
    """One feed card, with everything the back of a card shows, for a bet saved earlier (My bets > Saved). Built like
    the feed at the user's books, but never hidden by a swipe or a filter."""
    user = current_user(request)
    now = now_utc()
    settings = {**users.get_settings(user), "show_best": True, "sports": list(config.SPORTS),
                "markets": list(users.MARKETS)}
    history = feed.cached("history", lambda: feed.load_history(now))
    cards = feed.build(quotes.current(now), feed.ledger_picks(), settings, now, set(), history, feed.ledger_entries())
    card = next((c for c in cards if bet_key and c.get("bet_key") == bet_key), None)         or next((c for c in cards if id and c["id"] == id), None)
    if card is None:
        raise HTTPException(404, "This bet isn't offered at your books right now.")
    feed.attach_writeups([card], feed.cached("writeups", lambda: _writeups(now)))
    feed.attach_forecasts([card], feed.ledger_entries())
    snapshot.attach([card])
    return {"card": card, "same_bet": card.get("bet_key") == bet_key}


def _bets_placed(user: str) -> tuple[set, set]:
    """The cards (by id) and bets (by key) this user has a mock bet on. Cancelled bets don't count."""
    bets = [b for b in mockbets.list_for(user) if b["status"] != "cancelled"]
    return {(b.get("card") or {}).get("card_id") for b in bets} - {None}, {b["bet_key"] for b in bets}


def _has_bet(card: dict, placed: tuple[set, set]) -> bool:
    return card["id"] in placed[0] or card.get("bet_key") in placed[1]


def _writeups(now) -> dict:
    """The card builder's words for upcoming bets. Never fatal: a card without words still works."""
    try:
        return cardbuilder.load_upcoming(now)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not load card words: %s", exc.__class__.__name__)
        return {}


@app.post("/api/feed/reset")
def reset_feed(request: Request):
    """Bring back every card the user passed on. The passes stay on record (the Scoreboard still counts them)."""
    return {"reset_at": users.reset_passes(current_user(request), now_utc())}


@app.get("/api/card-info")
def get_card_info(request: Request, event_id: str, market: str, side: str | None = None, point: float | None = None,
                  player: str | None = None):
    """The back of a feed card: both teams' season, a player's lines at every book, and the Forecaster's view."""
    current_user(request)
    now = now_utc()
    results = (feed.cached("baselines", scoreboard.load) or {}).get("results", {})
    return cardinfo.card_info(quotes.current(now), feed.ledger_entries(), results, event_id, market, side, point, player)


@app.get("/api/pickem")
def get_pickem(request: Request):
    """The PrizePicks tab: every line priced by the sportsbooks, the best 2-pick pairs, and the agents' entries."""
    user = current_user(request)
    now = now_utc()
    settings = users.get_settings(user)
    state = feed.cached("state", _state)
    alt = feed.cached("altprops", lambda: _alt_rows(now))
    data = pickemboard.board(quotes.current(now), feed.ledger_entries(), settings, now, state, alt)
    # the pairs this user saved, so their cards show it (a save goes to My bets, like a feed card's)
    data["saved"] = [s["card_id"] for s in users.swipes(user) if s["action"] == "save" and not s.get("removed_at")]
    return data


def _alt_rows(now) -> list[dict]:
    """PrizePicks goblins and demons and the books' alternate ladders. Never fatal: the tab works without them."""
    rows = []
    for sport in config.SPORTS:
        try:
            rows += quotes.latest_alt_rows(sport, now)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not load alternate prop lines: %s", exc.__class__.__name__)
    return rows


def _state() -> dict:
    try:
        return snapshots.load_state()
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read collector state: %s", exc.__class__.__name__)
        return {}


@app.put("/api/settings")
def put_settings(body: dict, request: Request):
    try:
        return users.update_settings(current_user(request), body)
    except users.SettingsError as exc:
        raise HTTPException(400, str(exc)) from None


class SwipeRequest(BaseModel):
    card: dict
    action: str


@app.post("/api/swipes", status_code=201)
def swipe(body: SwipeRequest, request: Request):
    if not isinstance(body.card.get("id"), str):
        raise HTTPException(400, "The card needs an id.")
    try:
        return users.record_swipe(current_user(request), body.card, body.action, now_utc())
    except users.SettingsError as exc:
        raise HTTPException(400, str(exc)) from None


@app.delete("/api/swipes/{card_id}")
def undo_swipe(card_id: str, request: Request):
    if not users.undo_swipe(current_user(request), card_id):
        raise HTTPException(404, "Nothing to undo.")
    return {"undone": card_id}


@app.get("/api/saved")
def saved(request: Request):
    user = current_user(request)
    now = now_utc()
    settings = users.get_settings(user)
    sw = users.swipes(user)
    started = [s["card"] for s in sw if s["action"] == "save" and not s.get("removed_at")
               and parse(s["card"]["commence_time"]) <= now]
    results = {}
    window = [now - timedelta(days=4), now - timedelta(days=1)]     # score files from 4 days ago to today
    settlements = {}
    for sport in sorted({c["sport"] for c in started}):
        results.update(feed.cached(f"results-{sport}", lambda sport=sport: referee.load_results(sport, window, now)))
    prop_sports = {c["sport"] for c in started if is_prop(c.get("market"))}
    prop_sports |= {leg["sport"] for c in started for leg in (c.get("legs") or [])}      # pick'em entries
    for sport in sorted(prop_sports):
        settlements.update(feed.cached(f"settled-{sport}",
                                       lambda sport=sport: referee.load_prop_settlements(sport, window, now)))
    items = feed.saved_status(sw, quotes.current(now), settings, now, results, settlements)
    placed = _bets_placed(user)
    return {"items": [it for it in items if not _has_bet(it["card"], placed)]}     # bet ones are under Open


# --- scoreboard -------------------------------------------------------------------------------------------------

@app.get("/api/scoreboard")
def get_scoreboard(request: Request):
    """The referee's grades by scout and sport, the baselines, the ledger check, and this user's own record."""
    user = current_user(request)
    bench = feed.cached("baselines", scoreboard.load)
    logic = feed.cached("logic", logicwatch.load)
    tally = feed.cached("pickem", pickem.load)
    refit = feed.cached("props_refit", propsfix.load)
    return scoreboard.view(feed.ledger_entries(), bench, users.swipes(user), mockbets.kept(mockbets.list_for(user)), now_utc(), logic,
                           tally, refit)


# --- ask ------------------------------------------------------------------------------------------------------

def ask_data(user: str) -> dict:
    """The shared tables, plus this user's own bets and swipes (and nobody else's)."""
    games = []
    for sport in config.SPORTS:
        games += (stats.load_doc(sport) or {}).get("games", [])
    return {"entries": feed.ledger_entries(), "bench": feed.cached("baselines", scoreboard.load),
            "logic": feed.cached("logic", logicwatch.load), "games": games,
            "players": feed.cached("player_games", lambda: _player_games(games)),
            "bets": mockbets.kept(mockbets.list_for(user)), "swipes": users.swipes(user)}


def _player_games(games: list[dict]) -> list[dict]:
    """Ask's player_games rows (participation.py). Never fatal: Ask works without them."""
    from advantagelab import participation, playerlogs

    try:
        return participation.rows(playerlogs.load(), playerlogs.load_status(), stats.team_rows(games))
    except Exception as exc:  # noqa: BLE001
        log.warning("player_games not built: %s", exc.__class__.__name__)
        return []


@app.get("/api/forecasts/{event_id}")
def get_forecast(event_id: str, request: Request):
    """One game's forecast: its chance, reasons, news with sources, the market's view, and the result."""
    from advantagelab import forecaster

    current_user(request)
    fc = forecaster.stored(feed.ledger_entries()).get(event_id)
    if not fc:
        raise HTTPException(404, "No forecast for this game.")
    results = (feed.cached("baselines", scoreboard.load) or {}).get("results", {})
    return forecaster.public(fc, results.get(event_id))


@app.get("/api/ask")
def ask_info(request: Request):
    """Example questions and how many rows each table has for this user."""
    return ask.table_summary(ask_data(current_user(request)))


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


@app.post("/api/ask")
def ask_question(body: AskRequest, request: Request):
    """Streams newline-delimited JSON events (step, sql, result, answer, done) as each step really happens."""
    user = current_user(request)
    data = ask_data(user)
    now = now_utc()

    def events():
        try:
            for e in ask.run(body.question, user, data, now):
                yield json.dumps(e) + "\n"
        except Exception:  # noqa: BLE001
            log.exception("Ask failed")
            yield json.dumps({"type": "error", "message": "Something went wrong on our side. Try again."}) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


# --- quotes and mock bets ------------------------------------------------------------------------------------

@app.get("/api/quote")
def quote(bet_key: str, request: Request, venue: str | None = None):
    """The newest recorded price for a bet at a venue (or the best at the user's books), with its age.
    Never a paid call."""
    now = now_utc()
    book = quotes.current(now)
    if venue:
        q = book.quote(bet_key, venue, now)
    else:
        q = book.best(bet_key, users.get_settings(current_user(request))["books"], now)
    if not q:
        raise HTTPException(404, "This bet isn't available at that book right now.")
    return q


class MockBetRequest(BaseModel):
    bet_key: str = Field(max_length=300)
    venue: str = Field(max_length=40)
    stake: float
    price_decimal: float = Field(gt=1)        # the price the user saw when confirming
    pick_seq: int | None = None               # the agent pick behind the card, if any
    card_id: str | None = Field(default=None, max_length=300)   # the card it came from: it leaves the feed and Saved


def _card_ref(pick_seq, card_id) -> dict | None:
    ref = {k: v for k, v in (("pick_seq", pick_seq), ("card_id", card_id)) if v is not None}
    return ref or None


@app.post("/api/mock-bets", status_code=201)
def place_mock_bet(body: MockBetRequest, request: Request):
    now = now_utc()
    q = quotes.current(now).quote(body.bet_key, body.venue, now)
    try:
        return mockbets.place(current_user(request), q, body.stake, body.price_decimal, now,
                              card=_card_ref(body.pick_seq, body.card_id))
    except mockbets.PriceChanged as exc:
        return JSONResponse({"error": str(exc), "quote": exc.quote}, status_code=409)
    except mockbets.MockBetError as exc:
        raise HTTPException(400, str(exc)) from None


class MockEntryRequest(BaseModel):
    leg_keys: list[str] = Field(min_length=2, max_length=config.PICKEM_MAX_PICKS)   # the picks' bet keys
    stake: float
    payout: float | None = None               # the payout PrizePicks shows, for a lineup with a goblin or demon
    pick_seq: int | None = None               # the agent entry behind the card, if any
    card_id: str | None = Field(default=None, max_length=300)


@app.post("/api/mock-entries", status_code=201)
def place_mock_entry(body: MockEntryRequest, request: Request):
    """A mock PrizePicks Power Play (2 to 6 picks) at the lines on the board now (never a paid call)."""
    now = now_utc()
    book = quotes.current(now)
    lines = {(r["event_id"], r["market"], r["player"], r["side"]): float(r["point"]) for r in book.rows
             if r["book"] in config.DFS_BOOKS and r.get("player") and r.get("point") is not None}
    doc = pickemboard._player_logs()
    wanted = set(body.leg_keys)
    legs = [{**leg, "team": pickemboard.player_team(leg, doc)} if leg["bet_key"] in wanted else leg
            for leg in book.pickem_legs(now)]
    alt = []
    if any(k.startswith("alt|") for k in wanted):
        rows = feed.cached("altprops", lambda: _alt_rows(now))
        alt = [{**leg, "team": pickemboard.player_team(leg, doc)} for leg in pickemboard.alt_legs(book.rows, rows, now)
               if leg["bet_key"] in wanted]
    try:
        return mockbets.place_entry(current_user(request), body.leg_keys, body.stake, now, legs, lines,
                                    card=_card_ref(body.pick_seq, body.card_id), payout=body.payout, alt_legs=alt)
    except mockbets.MockBetError as exc:
        raise HTTPException(400, str(exc)) from None


class RemoveSavedRequest(BaseModel):
    card_ids: list[str] | None = None
    all: bool = False


@app.post("/api/saved/remove")
def remove_saved(body: RemoveSavedRequest, request: Request):
    """Take cards off Saved (some, or all). They stay on record as saves for the Scoreboard."""
    if body.card_ids is None and not body.all:
        raise HTTPException(400, "Say which saved cards to remove.")
    return {"removed": users.remove_saves(current_user(request), None if body.all else body.card_ids, now_utc())}


@app.get("/api/mock-bets")
def my_mock_bets(request: Request):
    """The user's open and settled mock bets, and their record over the same bets. A bet the user removed is
    out of both (and out of the Scoreboard's "You" section and Ask): the record matches the list."""
    shown = mockbets.kept(mockbets.list_for(current_user(request)))
    return {"bets": shown, "summary": mockbets.summary(shown)}


class RemoveBetsRequest(BaseModel):
    ids: list[str] | None = None
    status: str | None = None


@app.post("/api/mock-bets/remove")
def remove_mock_bets(body: RemoveBetsRequest, request: Request):
    """Take mock bets off the lists: some by id, or every open or settled one. Open bets before the start are
    cancelled too. The rest stay on record and are still graded."""
    try:
        return mockbets.remove(current_user(request), now_utc(), bet_ids=body.ids, status=body.status)
    except mockbets.MockBetError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/api/mock-bets/{bet_id}/cancel")
def cancel_mock_bet(bet_id: str, request: Request):
    try:
        return mockbets.cancel(current_user(request), bet_id, now_utc())
    except mockbets.MockBetError as exc:
        raise HTTPException(400, str(exc)) from None


if __name__ == "__main__":
    import uvicorn

    host = "0.0.0.0" if config.running_on_cloud_run() else "127.0.0.1"
    uvicorn.run("app:app", host=host, port=int(os.environ.get("PORT", "8080")))
