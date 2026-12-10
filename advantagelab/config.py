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


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in _env(name, default).split(",") if x.strip()]


# --- Gemini (Vertex AI) ----------------------------------------------------------------------
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-3.8-flash")
GOOGLE_CLOUD_LOCATION = _env("GOOGLE_CLOUD_LOCATION", "global")
GEMINI_THINKING = _env("GEMINI_THINKING", "low").lower()
GEMINI_MAX_CONCURRENT = _int("GEMINI_MAX_CONCURRENT", 6)

# --- the card builder (Trend agent, Advocate, Skeptic, Editor) ---------------------------------------
CARD_BUILDER = _env("CARD_BUILDER", "on").lower()      # off: the collector writes no cards
TRACING = _env("TRACING", "off").lower()               # on: spans go to Google Cloud Trace
FORECASTER = _env("FORECASTER", "on").lower()          # off: no new forecasts (stored ones are still used)
FORECASTER_NEWS = _env("FORECASTER_NEWS", "on").lower()  # off: forecasts from stats only, no web search
FORECAST_HOURS = _int("FORECAST_HOURS", 26)            # forecast games starting within this many hours
FORECAST_MAX_PER_RUN = _int("FORECAST_MAX_PER_RUN", 12)
FORECAST_BUDGET_SECONDS = _int("FORECAST_BUDGET_SECONDS", 120)
CARD_BUILD_SECONDS = _int("CARD_BUILD_SECONDS", 120)    # time budget per collector run (runs are 5 min apart)
CARD_BUILD_MAX = _int("CARD_BUILD_MAX", 40)              # cards per collector run at most
CARD_WORKERS = _int("CARD_WORKERS", 4)                   # cards built at once
MIN_TREND_SAMPLE = _int("MIN_TREND_SAMPLE", 6)          # a trend needs at least this many games

# --- game results for stat trends ---------------------------------------------------------------
BALLDONTLIE_API_KEY = _env("BALLDONTLIE_API_KEY")       # NBA results (free tier: 5 requests a minute)
NBA_STATS_SEASONS = [int(x) for x in _list("NBA_STATS_SEASONS", "2025,2026")]   # start years: 2026 = 2026-27
NFL_STATS_SINCE = _int("NFL_STATS_SINCE", 2020)
NFLVERSE_GAMES_URL = _env("NFLVERSE_GAMES_URL", "https://github.com/nflverse/nfldata/raw/master/data/games.csv")
NFLVERSE_PLAYER_WEEK_URL = _env("NFLVERSE_PLAYER_WEEK_URL",
                                "https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_2026.csv")

NFLVERSE_SNAPS_URL = _env("NFLVERSE_SNAPS_URL",
                          "https://github.com/nflverse/nflverse-data/releases/download/snap_counts/snap_counts_2026.csv")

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
LOOKAHEAD_HOURS = _int("LOOKAHEAD_HOURS", 30)    # pay for games starting within this window at least ...
# ... and always for the rest of today and all of tomorrow (US Eastern). If neither has a game in any sport, the
# window reaches to the end of the next day that has one, so the feed is never empty. One /odds call costs the same
# however many games it returns, so a longer window costs nothing extra on days that already pay for a pull.
EVENTS_DAYS = _int("EVENTS_DAYS", 8)             # how far ahead the free /events schedule looks
CLOSING_LEAD_MINUTES = _int("CLOSING_LEAD_MINUTES", 10)   # closing pull this close to the first start
CLUSTER_MINUTES = _int("CLUSTER_MINUTES", 15)    # games starting this close together share a closing pull

# Display names for sportsbook keys.
BOOK_NAMES = {
    "pinnacle": "Pinnacle", "draftkings": "DraftKings", "fanduel": "FanDuel", "betmgm": "BetMGM",
    "betrivers": "BetRivers", "espnbet": "ESPN BET", "hardrockbet": "Hard Rock Bet", "bovada": "Bovada",
    "betonlineag": "BetOnline.ag", "lowvig": "LowVig.ag", "kalshi": "Kalshi", "prizepicks": "PrizePicks",
}

# --- Risk Manager (guardrails on every candidate edge) -----------------------------------------------
# Picks are only made at US-regulated books. Pinnacle and the offshore books still count toward the
# consensus fair price, but the app never points anyone to them.
BETTABLE_BOOKS = _list("BETTABLE_BOOKS", "draftkings,fanduel,betmgm,betrivers,espnbet,hardrockbet,kalshi")
MIN_KALSHI_CONTRACTS = _int("MIN_KALSHI_CONTRACTS", 100)   # Kalshi order book depth at the price
MIN_EDGE = _float("MIN_EDGE", 0.02)                  # at least +$2 expected per $100
MAX_EDGE = _float("MAX_EDGE", 0.12)                  # bigger "edges" are almost always stale or bad data
FORECAST_MIN_EDGE = _float("FORECAST_MIN_EDGE", 0.04)   # a model's own chance is noisier: it must clear more
MARKET_MIN_PRICE = float(_env("MARKET_MIN_PRICE", "0.50"))
# Logic Scout sweep (free Kalshi data): player props and more sports, every so many minutes.
LOGIC_SWEEP_MINUTES = _int("LOGIC_SWEEP_MINUTES", 30)
LOGIC_SERIES = _list("LOGIC_SERIES", ",".join(
    [f"KXNBA{s}" for s in ("GAME", "SPREAD", "TOTAL", "PTS", "REB", "AST", "3PT", "PRA", "STL", "BLK")]
    + [f"KXNFL{s}" for s in ("GAME", "SPREAD", "TOTAL", "PASSYDS", "RSHYDS", "RECYDS", "REC", "TD")]
    + [f"KX{lg}{s}" for lg in ("NHL", "NCAAF", "NCAAMB") for s in ("GAME", "SPREAD", "TOTAL")]))   # Market Scout buys only the favorite side (50 cents+)
MIN_CONSENSUS_BOOKS = _int("MIN_CONSENSUS_BOOKS", 4)  # other books behind the fair price
STALE_MINUTES = _int("STALE_MINUTES", 30)            # the book's price must be this fresh at pull time
MIN_LEAD_MINUTES = _int("MIN_LEAD_MINUTES", 30)      # no picks this close to the start
MIN_FAIR_PROB = _float("MIN_FAIR_PROB", 0.10)        # no longshots under a 10% fair chance
PAPER_BANKROLL = _float("PAPER_BANKROLL", 1000.0)
KELLY_FRACTION = _float("KELLY_FRACTION", 0.25)      # quarter Kelly
STAKE_CAP = _float("STAKE_CAP", 0.02)                # never more than 2% of the bankroll on one bet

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


# --- player props ------------------------------------------------------------------------------------------
# Sportsbook prop prices cost 1 credit per game per prop type (one /events/{id}/odds call per game), so they
# have their own daily cap and reserve, and never take credits from the main lines.
PROPS = _env("PROPS", "on").lower()                    # off: no prop pulls (stored props still grade)
PROP_MARKETS = {
    "basketball_nba": _list("PROP_MARKETS_NBA", "player_points,player_rebounds,player_assists"),
    "americanfootball_nfl": _list("PROP_MARKETS_NFL", "player_rush_yds,player_reception_yds"),
}
# PrizePicks goblins and demons: the alternate markets, bought with the morning and 3-hour prop pulls (not the closing
# one). 1 credit per market per game. They also bring every sportsbook's alternate ladder, which prices them.
PROPS_ALT = _env("PROPS_ALT", "on").lower()
# Player game logs from Kalshi's settled prop markets (free), for the stats on prop cards (playerlogs.py).
PLAYER_LOGS = _env("PLAYER_LOGS", "on").lower()
PROP_ALT_MARKETS = {
    "basketball_nba": _list("PROP_ALT_MARKETS_NBA", "player_points_alternate,player_rebounds_alternate,player_assists_alternate"),
    "americanfootball_nfl": _list("PROP_ALT_MARKETS_NFL", "player_rush_yds_alternate,player_reception_yds_alternate"),
}
PROPS_PICK_MINUTES = _int("PROPS_PICK_MINUTES", 180)    # the pick pull: the first run this close to the start
PROPS_CLOSE_MINUTES = _int("PROPS_CLOSE_MINUTES", 20)   # the closing pull, only for games with a prop pick
# A morning pull for the day's later games, so the feed's prop cards and the PrizePicks tab have lines most of the
# day. Display only: the scouts never run on it, so the graded picks keep the same timing.
PROPS_EARLY = _env("PROPS_EARLY", "on").lower()
PROPS_EARLY_HOUR_ET = _int("PROPS_EARLY_HOUR_ET", 11)   # the first run at or after this hour (US Eastern)
# An evening pull (the same display-only "early" pull) for tomorrow's games, so prop cards are there at night too.
# It replaces the next morning's pull, and only runs while plenty of credits are left.
PROPS_NEXT_DAY = _env("PROPS_NEXT_DAY", "on").lower()
PROPS_NEXT_HOUR_ET = _int("PROPS_NEXT_HOUR_ET", 18)
PROPS_NEXT_MIN_CREDITS = _int("PROPS_NEXT_MIN_CREDITS", 150)  # credits that must be left after the pull
PROPS_DAILY_CAP = _int("PROPS_DAILY_CAP", 60)          # prop credits per day (US Eastern), on top of ODDS_DAILY_CAP
PROPS_RESERVE = _int("PROPS_RESERVE", 100)             # no prop pulls once fewer credits than this are left
# Prop calls ask for these 10 books (still one "region", so the same credits). PrizePicks takes LowVig's place:
# LowVig is BetOnline's sister book with the same prices, so dropping it costs the consensus no real opinion.
PROP_BOOKMAKERS = _list(
    "PROP_BOOKMAKERS",
    "pinnacle,draftkings,fanduel,betmgm,betrivers,espnbet,hardrockbet,bovada,betonlineag,prizepicks",
)

# --- pick'em (PrizePicks 2-pick entries) ----------------------------------------------------------------------
# PrizePicks has no prices. Every standard pick pays the same: a 2-pick "Power Play" pays 3x the entry if both hit.
# The Odds API returns PrizePicks' standard lines with a placeholder price (demons and goblins are in separate
# "_alternate" markets we don't pull), so its rows are never part of any consensus and never quoted as a bet.
DFS_BOOKS = frozenset({"prizepicks"})
PICKEM = _env("PICKEM", "on").lower()                    # off: no new agent entries (stored ones still grade)
PICKEM_POWER2 = _float("PICKEM_POWER2", 3.0)             # 2-pick Power Play: both hit pays this many times the entry
# Power Play payouts by number of picks (every pick must hit), standard lines only. PrizePicks' table as of its Sept 18,
# 2026 update: prizepicks.com/help-center/potential-outcomes. Goblins and demons change the payout pick by pick.
PICKEM_POWER = {2: PICKEM_POWER2, 3: _float("PICKEM_POWER3", 6.0), 4: _float("PICKEM_POWER4", 10.0),
                5: _float("PICKEM_POWER5", 20.0), 6: _float("PICKEM_POWER6", 37.5)}
PICKEM_MAX_PICKS = max(PICKEM_POWER)
PICKEM_FLEX2_ALL = _float("PICKEM_FLEX2_ALL", 2.0)       # 2-pick Flex: both hit
PICKEM_FLEX2_ONE = _float("PICKEM_FLEX2_ONE", 0.5)       # 2-pick Flex: one of two hits
PICKEM_MIN_EV = _float("PICKEM_MIN_EV", 0.04)            # an agent entry must be worth +$4 per $100 at the fair chances
PICKEM_MIN_LEG = _float("PICKEM_MIN_LEG", 0.55)          # each leg's fair chance at least this
PICKEM_MAX_LEG = _float("PICKEM_MAX_LEG", 0.75)          # bigger gaps from the books are almost always stale lines or news
PICKEM_MIN_BOOKS = _int("PICKEM_MIN_BOOKS", 3)           # sportsbooks behind each leg's fair chance
PICKEM_MAX_AGE_MINUTES = _int("PICKEM_MAX_AGE_MINUTES", 60)   # both legs' lines recorded this recently
# The tab's "Build your own" list leads with each game's likeliest share of lines, games taking turns, so one game
# with many lines can't fill the top of the list (two picks from one game can't simply be multiplied).
PICKEM_BOARD_SHARE = _float("PICKEM_BOARD_SHARE", 0.3)
PICKEM_BOARD_MIN_PER_GAME = _int("PICKEM_BOARD_MIN_PER_GAME", 4)
PICKEM_BOARD_PAIRS = _int("PICKEM_BOARD_PAIRS", 8)      # best 2-pick pairs on the feed (PrizePicks entry cards)
# The PrizePicks tab sends this many pairs per list (all sports, and each sport), shown 8 at a time ("Show 8 more").
PICKEM_BOARD_PAIRS_MAX = _int("PICKEM_BOARD_PAIRS_MAX", 40)

# --- the feed ---------------------------------------------------------------------------------------------------
FEED_MIN_EDGE = _float("FEED_MIN_EDGE", 0.01)            # a new user's minimum edge (the agents still need MIN_EDGE)
FEED_PROP_CARDS_PER_GAME = _int("FEED_PROP_CARDS_PER_GAME", 10)   # "Best price" player prop cards per game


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


@lru_cache(maxsize=1)
def firestore_client():
    """One Firestore client per process, shared by every store. Making one sets up credentials and a
    connection, which can take seconds, so a page that reads users, the ledger and cards pays it once."""
    from google.cloud import firestore

    return firestore.Client(project=project_id())


def env_problem() -> str:
    """Why settings aren't being read, or "" if nothing looks wrong."""
    if (ROOT / ".env.txt").exists() and not (ROOT / ".env").exists():
        return ("Found .env.txt but no .env, so your keys aren't being read. Rename it: "
                "Rename-Item .env.txt .env  (Windows hides the .txt ending).")
    return ""
