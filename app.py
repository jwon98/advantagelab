"""Advantage Lab web app.

Run locally:   uv run app.py           (http://localhost:8080)
Deployed:      Cloud Run, buildpack entrypoint `uvicorn app:app --host 0.0.0.0 --port $PORT` (see README).

For now this is the shell: the placeholder page, /api/health, /api/me, and /api/status (when the collector
last ran and how many Odds API credits are left). The feed, saved bets, scoreboard and ask tabs come next.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel, Field

from advantagelab import config, mockbets, quotes, snapshots
from advantagelab.timeutil import now_utc

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("advantagelab.app")
STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Advantage Lab", description="Agents that hunt for betting edges and grade every pick. Paper trading only.")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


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


# --- quotes and mock bets ------------------------------------------------------------------------------------

@app.get("/api/quote")
def quote(bet_key: str, venue: str):
    """The newest recorded price for a bet at a venue, with its age. Never a paid call."""
    now = now_utc()
    q = quotes.current(now).quote(bet_key, venue, now)
    if not q:
        raise HTTPException(404, "This bet isn't available at that book right now.")
    return q


class MockBetRequest(BaseModel):
    bet_key: str = Field(max_length=300)
    venue: str = Field(max_length=40)
    stake: float
    price_decimal: float = Field(gt=1)        # the price the user saw when confirming
    pick_seq: int | None = None               # the agent pick behind the card, if any


@app.post("/api/mock-bets", status_code=201)
def place_mock_bet(body: MockBetRequest, request: Request):
    now = now_utc()
    q = quotes.current(now).quote(body.bet_key, body.venue, now)
    try:
        return mockbets.place(current_user(request), q, body.stake, body.price_decimal, now,
                              card={"pick_seq": body.pick_seq} if body.pick_seq is not None else None)
    except mockbets.PriceChanged as exc:
        return JSONResponse({"error": str(exc), "quote": exc.quote}, status_code=409)
    except mockbets.MockBetError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/api/mock-bets")
def my_mock_bets(request: Request):
    bets = mockbets.list_for(current_user(request))
    return {"bets": bets, "summary": mockbets.summary(bets)}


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
