"""Settings. Every value comes from an environment variable.

Locally they're read from `.env` (see `.env.example`). On Cloud Run, set them as service or job
variables, and keys as Secret Manager secrets (see README → Deploy).
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("advantagelab")

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    # .strip() also removes the trailing newline PowerShell adds when a secret is piped in.
    value = os.environ.get(name, default)
    return value.strip() if isinstance(value, str) else default


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in _env(name, default).split(",") if x.strip()]


# --- Gemini (Vertex AI) ----------------------------------------------------------------------
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-3.8-flash")
GOOGLE_CLOUD_LOCATION = _env("GOOGLE_CLOUD_LOCATION", "global")
GEMINI_THINKING = _env("GEMINI_THINKING", "low").lower()
GEMINI_MAX_CONCURRENT = _int("GEMINI_MAX_CONCURRENT", 6)

# --- The Odds API (sportsbooks) ----------------------------------------------------------------
ODDS_API_KEY = _env("ODDS_API_KEY")
ODDS_API_BASE = _env("ODDS_API_BASE", "https://api.the-odds-api.com/v4")
# Up to 10 bookmakers count as one "region", so this list costs 1 credit per market per sport.
# Pinnacle is the sharp book used as the anchor of the consensus. Fanatics, Caesars (williamhill_us)
# and Circa are paid-plan only.
ODDS_BOOKMAKERS = _list(
    "ODDS_BOOKMAKERS",
    "pinnacle,draftkings,fanduel,betmgm,betrivers,espnbet,hardrockbet,bovada,betonlineag,lowvig",
)
ODDS_MARKETS = _list("ODDS_MARKETS", "h2h,spreads,totals")
# Budget guard for the free plan (500 credits a month).
ODDS_RESERVE = _int("ODDS_RESERVE", 60)          # stop paid pulls when fewer credits than this remain
ODDS_DAILY_CAP = _int("ODDS_DAILY_CAP", 40)      # most credits to spend in one day (US Eastern)
# Hours (US Eastern, 24 h clock) for "pick window" pulls of sportsbook odds.
PICK_WINDOWS_ET = [int(h) for h in _list("PICK_WINDOWS_ET", "11,15,18")]
LOOKAHEAD_HOURS = _int("LOOKAHEAD_HOURS", 30)    # only pay for games that start within this window
CLOSING_LEAD_MINUTES = _int("CLOSING_LEAD_MINUTES", 10)   # closing pull this close to the first start
CLUSTER_MINUTES = _int("CLUSTER_MINUTES", 15)    # games starting this close together share a closing pull

# --- Kalshi (public market data, no login) -----------------------------------------------------
KALSHI_API_BASE = _env("KALSHI_API_BASE", "https://api.elections.kalshi.com/trade-api/v2")

# --- Storage -----------------------------------------------------------------------------------------
DATA_DIR = Path(_env("DATA_DIR", str(ROOT / "data")))
SNAPSHOT_BUCKET = _env("SNAPSHOT_BUCKET")           # Cloud Storage bucket name; empty = local only
USE_FIRESTORE = _env("USE_FIRESTORE", "auto").lower()   # auto | false
LOCAL_USER = _env("LOCAL_USER", "local-dev")

# Sports in scope. Odds API key → Kalshi series tickers (game winner, spread, total).
SPORTS = {
    "basketball_nba": {"label": "NBA", "kalshi": ["KXNBAGAME", "KXNBASPREAD", "KXNBATOTAL"]},
    "americanfootball_nfl": {"label": "NFL", "kalshi": ["KXNFLGAME", "KXNFLSPREAD", "KXNFLTOTAL"]},
}


def running_on_cloud_run() -> bool:
    return bool(os.environ.get("K_SERVICE") or os.environ.get("CLOUD_RUN_JOB"))


@lru_cache(maxsize=1)
def project_id() -> str | None:
    for name in ("GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT", "GCP_PROJECT"):
        if _env(name):
            return _env(name)
    try:
        import google.auth

        _, project = google.auth.default()
        return project
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not determine GCP project: %s", exc)
        return None


def env_problem() -> str:
    """Why settings aren't being read, or "" if nothing looks wrong."""
    if (ROOT / ".env.txt").exists() and not (ROOT / ".env").exists():
        return ("Found .env.txt but no .env, so your keys aren't being read. Rename it: "
                "Rename-Item .env.txt .env  (Windows hides the .txt ending).")
    return ""
