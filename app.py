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

from advantagelab import config, snapshots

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


if __name__ == "__main__":
    import uvicorn

    host = "0.0.0.0" if config.running_on_cloud_run() else "127.0.0.1"
    uvicorn.run("app:app", host=host, port=int(os.environ.get("PORT", "8080")))
