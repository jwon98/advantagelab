"""Ask: plain-English questions about the agents' record, answered with read-only SQL and a chart.

    question → SQL writer (LLM, structured output) → checks → DuckDB → answer writer (LLM) → number check

Data access. Each question gets a fresh in-memory DuckDB built for the person asking:
  picks, baseline_bets, logic_checks, team_games,  shared (the public ledger, the baselines, game results,
  player_games                                      who played each game: participation.py)
  my_mock_bets, my_swipes                           ONLY the signed-in person's rows (from their IAP identity)
Nobody else's bets or swipes are ever loaded, so no query can reach them. The database has no file or
network access, and check_sql (stats.py) allows one SELECT and refuses anything that writes, attaches,
sets or loads. Each query has a 5 s time limit and returns at most 50 rows.

Dynamic instructions: the prompt carries notes computed by code from the data right now (how many picks
are graded, which scouts and dates exist), so the model knows when a question can't be answered yet.

Dynamic reasoning effort: the SQL writer thinks at "low" first. If its query is refused or fails, it gets
the error back and one more try at "medium".

Guardrails on the answer: every number in the written answer must appear in the query result (or the
notes, or the question). If one doesn't, the sentence is dropped and the table is shown on its own.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from advantagelab import cardbuilder, config, llm, participation, stats, tracing
from advantagelab.timeutil import parse

log = logging.getLogger("advantagelab.ask")
ET = ZoneInfo("America/New_York")
PROMPT_VERSION = "v3"               # prompts + answer check; evals/ask_eval.py records it (v1 → v2 → v3: evals/hillclimb.md)
MAX_QUESTION_CHARS = 300
MAX_ROWS = 50
CALL_TIMEOUT_MS = 20_000            # someone is waiting: a stuck model call is retried after 20 s
SMALL_SAMPLE = 30                   # answers call samples under this "too few to tell much"
ANSWER_TTL_SECONDS = 600
LEAGUE = {"basketball_nba": "NBA", "americanfootball_nfl": "NFL"}

EXAMPLES = [
    "Which agent has the best average closing line value so far?",
    "How did each baseline strategy do, by sport?",
    "How many picks has each agent made, and how many are still open?",
    "Which NFL teams covered the spread most often at home this season?",
    "Which NBA teams have the most wins this season?",
    "How have the Lakers done without Luka Dončić this season?",
    "How are my mock bets doing so far?",
]

# --- the tables ----------------------------------------------------------------------------------------------

PICKS = [("seq", "INTEGER"), ("logged_at", "TIMESTAMP"), ("scout", "VARCHAR"), ("league", "VARCHAR"),
         ("sport", "VARCHAR"), ("game_date", "DATE"), ("commence_time", "TIMESTAMP"), ("home_team", "VARCHAR"),
         ("away_team", "VARCHAR"), ("market", "VARCHAR"), ("bet", "VARCHAR"), ("player", "VARCHAR"),
         ("venue", "VARCHAR"),
         ("price_american", "INTEGER"), ("fair_prob", "DOUBLE"), ("ev_per_100", "DOUBLE"), ("stake", "DOUBLE"),
         ("status", "VARCHAR"), ("result", "VARCHAR"), ("return_per_100", "DOUBLE"), ("profit", "DOUBLE"),
         ("clv_per_100", "DOUBLE"), ("props_model", "VARCHAR")]
BASELINES = [("strategy", "VARCHAR"), ("league", "VARCHAR"), ("sport", "VARCHAR"), ("game_date", "DATE"),
             ("home_team", "VARCHAR"), ("away_team", "VARCHAR"), ("market", "VARCHAR"), ("bet", "VARCHAR"),
             ("venue", "VARCHAR"), ("price_american", "INTEGER"), ("fair_prob", "DOUBLE"), ("ev_per_100", "DOUBLE"),
             ("result", "VARCHAR"), ("return_per_100", "DOUBLE"), ("clv_per_100", "DOUBLE")]
MOCK = [("placed_at", "TIMESTAMP"), ("league", "VARCHAR"), ("sport", "VARCHAR"), ("game_date", "DATE"),
        ("home_team", "VARCHAR"), ("away_team", "VARCHAR"), ("market", "VARCHAR"), ("bet", "VARCHAR"),
        ("venue", "VARCHAR"), ("price_american", "INTEGER"), ("stake", "DOUBLE"), ("fair_prob", "DOUBLE"),
        ("expected_profit", "DOUBLE"), ("status", "VARCHAR"), ("result", "VARCHAR"), ("profit", "DOUBLE")]
SWIPES = [("swiped_at", "TIMESTAMP"), ("action", "VARCHAR"), ("card_kind", "VARCHAR"), ("league", "VARCHAR"),
          ("sport", "VARCHAR"), ("game_date", "DATE"), ("home_team", "VARCHAR"), ("away_team", "VARCHAR"),
          ("market", "VARCHAR"), ("bet", "VARCHAR"), ("venue", "VARCHAR"), ("price_american", "INTEGER"),
          ("fair_prob", "DOUBLE"), ("ev_per_100", "DOUBLE"), ("result", "VARCHAR"), ("return_per_100", "DOUBLE")]
LOGIC = [("check_name", "VARCHAR"), ("description", "VARCHAR"), ("pairs", "INTEGER"),
         ("crossed_before_fees", "INTEGER"), ("free_after_fees", "INTEGER"), ("closest_cents", "DOUBLE"),
         ("closest_at", "TIMESTAMP"), ("closest_league", "VARCHAR"), ("closest_event", "VARCHAR"),
         ("closest_pair", "VARCHAR")]
FORECASTS = [("forecast_at", "TIMESTAMP"), ("league", "VARCHAR"), ("sport", "VARCHAR"), ("game_date", "DATE"),
             ("commence_time", "TIMESTAMP"), ("home_team", "VARCHAR"), ("away_team", "VARCHAR"),
             ("home_win_prob", "DOUBLE"), ("market_home_win_prob", "DOUBLE"), ("home_margin", "DOUBLE"),
             ("market_home_margin", "DOUBLE"), ("total_points", "DOUBLE"), ("market_total", "DOUBLE"),
             ("confidence", "VARCHAR"), ("status", "VARCHAR"), ("home_won", "INTEGER"), ("final_margin", "INTEGER"),
             ("final_total", "INTEGER"), ("brier", "DOUBLE"), ("market_brier", "DOUBLE")]
PICKEM = [("seq", "INTEGER"), ("logged_at", "TIMESTAMP"), ("game_date", "DATE"), ("leagues", "VARCHAR"),
          ("bet", "VARCHAR"), ("leg1", "VARCHAR"), ("leg1_fair_prob", "DOUBLE"), ("leg1_result", "VARCHAR"),
          ("leg2", "VARCHAR"), ("leg2_fair_prob", "DOUBLE"), ("leg2_result", "VARCHAR"), ("hit_prob", "DOUBLE"),
          ("ev_per_100", "DOUBLE"), ("stake", "DOUBLE"), ("status", "VARCHAR"), ("result", "VARCHAR"),
          ("return_per_100", "DOUBLE"), ("profit", "DOUBLE"), ("ev_at_close", "DOUBLE")]
TEAM_GAMES = stats.COLUMNS + [("league", "VARCHAR")]

SCHEMA_DOC = """All money is per $100 bet unless the column says otherwise. league is 'NBA' or 'NFL'.
sport is 'basketball_nba' or 'americanfootball_nfl'. market is 'h2h' (moneyline, who wins), 'spreads' or
'totals', or for player props (picks only) a stat such as 'player_points', 'player_rebounds', 'player_assists',
'player_rush_yds' or 'player_reception_yds' (player props: market LIKE 'player_%').
result is 'win', 'loss', 'push' or 'void' (NULL while the game hasn't finished). Times are UTC
TIMESTAMPs. game_date is the game's day in US Eastern time.

Table picks: every agent pick in the ledger, logged before its game started, with its latest grade.
  seq, logged_at, scout (which agent made the pick: 'price' = outlier prices across sportsbooks, 'market' = Kalshi ladder lines /
  longshot bias, 'logic' = linked Kalshi markets, 'forecaster' = a language model's own forecast, 'props' =
  player props on Kalshi priced from the sportsbooks' prop lines), league, sport, game_date, commence_time,
  home_team, away_team, market, bet (plain words, e.g. 'Miami Heat -5.5' or 'Jayson Tatum 25+ points'),
  player (player props only, else NULL), venue (book key, 'kalshi' for Kalshi),
  price_american, fair_prob (our fair chance 0-1), ev_per_100 (estimated edge at pick time), stake (paper
  dollars), status ('open' = not graded yet, 'graded', 'void'), result, return_per_100 (what $100 returned:
  +profit or -100), profit (on the paper stake), clv_per_100 (closing line value per $100, NULL if no
  closing price was recorded after the pick), props_model (props picks only, else NULL: 'first' = the first
  props model, before its Dec 6 fix, which priced too many low-count lines as edges; 'fixed' = after the fix).
  The first props model is retired: the Scoreboard leaves its picks out of the agents' record. When asked about
  the agents' record, exclude props_model = 'first' and say so.
Table baseline_bets: simple strategies on every finished game we priced (the comparison for the agents).
  strategy ('random' = both sides averaged, 'favorite' = moneyline side with the higher fair chance,
  'best_card' = the side with the better estimated value), league, sport, game_date, home_team, away_team,
  market, bet (NULL for random), venue, price_american, fair_prob, ev_per_100, result (NULL for random),
  return_per_100, clv_per_100.
Table logic_checks: the Logic Scout's latest sweep of linked Kalshi markets.
  check_name ('ladder', 'game_spread', 'pair'), description, pairs (pairs compared), crossed_before_fees,
  free_after_fees (pairs that paid at least $1 for less, fees included), closest_cents (how far the closest
  pair was from a free dollar, in cents; negative means it was free), and for that closest pair since Dec 4:
  closest_at (when it was seen), closest_league, closest_event (the Kalshi event ticker), closest_pair (the
  two markets, "A vs B").
Table forecasts: the Forecaster's view of each game (a language model reading team stats and injury news,
  without the odds), logged in the ledger before the start, next to the market's view at the same moment.
  forecast_at, league, sport, game_date, commence_time, home_team, away_team, home_win_prob (0-1),
  market_home_win_prob (the sportsbooks' no-vig chance), home_margin (expected home minus away points),
  market_home_margin, total_points, market_total, confidence ('low', 'medium', 'high'), status ('open' or
  'final'), home_won (1, 0, NULL for a tie or before the end), final_margin, final_total, brier and
  market_brier (squared error of each chance of a home win, lower is better; NULL until final).
Table pickem_entries: the Pick'em Scout's PrizePicks 2-pick entries (both picks must hit, paying 3x the entry;
  picks in different games), logged in the ledger before the first game, with their grade.
  seq, logged_at, game_date (of the first game), leagues ('NBA', 'NFL' or 'NBA + NFL'), bet (both picks),
  leg1, leg2 (each pick in words, e.g. 'Jayson Tatum over 25.5 points'), leg1_fair_prob, leg2_fair_prob (the
  sportsbooks' chance 0-1), leg1_result, leg2_result ('win', 'loss', 'tie', 'dnp' = didn't play, NULL until
  graded), hit_prob (chance both hit), ev_per_100 (expected profit per $100 entry), stake, status ('open',
  'graded', 'void'), result ('win', 'loss', 'partial' = one hit and one tie paying 1.5x, 'void' = refunded),
  return_per_100, profit, ev_at_close (expected value per $100 at the sportsbooks' closing lines).
  Each pick needs a 57.7% chance for an entry to break even.
Table my_mock_bets: the signed-in user's own mock (play-money) bets. Only theirs. Mock PrizePicks entries have
  market 'pickem' and venue 'prizepicks' (stake in, 3x back if both picks hit).
  placed_at, league, sport, game_date, home_team, away_team, market, bet, venue, price_american, stake
  (dollars), fair_prob, expected_profit (dollars), status ('open', 'settled', 'cancelled'), result, profit
  (dollars, NULL until settled).
Table my_swipes: the signed-in user's own swipes in the feed. Only theirs.
  swiped_at, action ('save' or 'pass'), card_kind ('edge' = agent pick, 'best' = best price card), league,
  sport, game_date, home_team, away_team, market, bet, venue, price_american, fair_prob, ev_per_100, result
  (NULL until the game is graded), return_per_100 (as if $100 were bet at the card's price).
""" + stats.SCHEMA_DOC + "\n  league         'NBA' or 'NFL'\n" + participation.SCHEMA_DOC


def _ts(v):
    """ISO text → naive UTC text DuckDB reads as TIMESTAMP."""
    return parse(v).strftime("%Y-%m-%d %H:%M:%S") if v else None


def _day(v):
    return parse(v).astimezone(ET).date().isoformat() if v else None


def pick_rows(entries: list[dict]) -> list[dict]:
    from advantagelab import scoreboard

    out = []
    for i in scoreboard.agent_items(entries):
        out.append({**i, "logged_at": _ts(i["logged_at"]), "commence_time": _ts(i["commence_time"]),
                    "game_date": _day(i["commence_time"]), "league": LEAGUE.get(i["sport"], i["sport"]),
                    "clv_per_100": None if i["clv_prob"] is None else round(100 * i["clv_prob"], 2),
                    "props_model": {"before": "first", "after": "fixed"}.get(i["period"])})
    return out


def pickem_rows(entries: list[dict]) -> list[dict]:
    from advantagelab import pickem

    items = {i["seq"]: i for i in pickem.entry_items(entries)}
    out = []
    for i in sorted(items.values(), key=lambda x: x["seq"]):
        l1, l2 = (i["legs"] + [{}, {}])[:2]
        out.append({"seq": i["seq"], "logged_at": _ts(i["logged_at"]), "game_date": _day(i["commence_time"]),
                    "leagues": " + ".join(LEAGUE.get(sp, sp) for sp in i["sports"]), "bet": i["bet"],
                    "leg1": l1.get("pick"), "leg1_fair_prob": l1.get("fair_prob"), "leg1_result": l1.get("result"),
                    "leg2": l2.get("pick"), "leg2_fair_prob": l2.get("fair_prob"), "leg2_result": l2.get("result"),
                    "hit_prob": i["hit_prob"], "ev_per_100": i["ev_per_100"], "stake": i["stake"],
                    "status": i["status"], "result": i["result"], "return_per_100": i["return_per_100"],
                    "profit": i["profit"], "ev_at_close": i["ev_at_close"]})
    return out


def baseline_rows(bench: dict | None) -> list[dict]:
    from advantagelab import scoreboard

    out = []
    games = _random_games(bench)
    for strategy, bets in scoreboard.strategies((bench or {}).get("rows", [])).items():
        for b in bets:
            g = games.get(b["event_id"], {})
            out.append({"strategy": strategy, "league": LEAGUE.get(b["sport"], b["sport"]), "sport": b["sport"],
                        "game_date": _day(b.get("commence_time") or g.get("commence_time")),
                        "home_team": b.get("home_team") or g.get("home_team"),
                        "away_team": b.get("away_team") or g.get("away_team"), "market": b["market"], "bet": b.get("bet"),
                        "venue": b.get("venue"), "price_american": b.get("price_american"),
                        "fair_prob": b.get("fair_prob"), "ev_per_100": b.get("ev_per_100"), "result": b.get("result"),
                        "return_per_100": b["return_per_100"],
                        "clv_per_100": None if b.get("clv_prob") is None else round(100 * b["clv_prob"], 2)})
    return out


def _random_games(bench: dict | None) -> dict[str, dict]:
    """event_id → the first side row (teams and start) for the 'random' rows, which carry no teams."""
    first = {}
    for r in (bench or {}).get("rows", []):
        first.setdefault(r["event_id"], r)
    return first


def mock_rows(bets: list[dict]) -> list[dict]:
    return [{**b, "placed_at": _ts(b.get("placed_at")), "game_date": _day(b.get("commence_time")),
             "league": LEAGUE.get(b.get("sport"), b.get("sport"))} for b in bets]


def swipe_rows(swipes: list[dict], results: dict[str, dict]) -> list[dict]:
    from advantagelab import referee

    out = []
    for s in swipes:
        c = s.get("card") or {}
        result = ret = None
        r = results.get(c.get("event_id"))
        if r and c.get("price_decimal"):
            try:
                result, _h, _a = referee.settle({**c, "venue_ref": None}, r)
                d = c["price_decimal"]
                ret = {"win": 100 * (d - 1), "loss": -100.0, "push": 0.0}.get(result)
            except (ValueError, KeyError):
                pass
        out.append({**c, "swiped_at": _ts(s.get("at")), "action": s.get("action"), "card_kind": c.get("kind"),
                    "game_date": _day(c.get("commence_time")), "league": LEAGUE.get(c.get("sport"), c.get("sport")),
                    "result": result, "return_per_100": ret})
    return out


def logic_rows(doc: dict | None) -> list[dict]:
    from advantagelab import scoreboard

    v = scoreboard.logic_view(doc, [])
    if not v:
        return []
    return [{"check_name": c["check"], "description": c["label"], "pairs": c["pairs"],
             "crossed_before_fees": c["crossed"], "free_after_fees": c["arbs"],
             "closest_cents": None if not c["tightest"] else round(100 * c["tightest"]["margin"], 2),
             **_closest(c["tightest"])}
            for c in v["checks"]]


def _closest(t: dict | None) -> dict:
    if not t:
        return {"closest_at": None, "closest_league": None, "closest_event": None, "closest_pair": None}
    return {"closest_at": t.get("at"), "closest_league": config.SPORTS.get(t.get("sport"), {}).get("label", t.get("sport")),
            "closest_event": t.get("event_ticker"), "closest_pair": " vs ".join(t.get("legs") or []) or None}


def forecast_rows(entries: list[dict], bench: dict | None) -> list[dict]:
    from advantagelab import forecaster

    results = (bench or {}).get("results", {})
    out = []
    for f in forecaster.stored(entries).values():
        mk = f.get("market") or {}
        g = forecaster.grade(f, results[f["event_id"]]) if f["event_id"] in results else None
        out.append({"forecast_at": _ts(f["forecast_at"]), "league": LEAGUE.get(f["sport"], f["sport"]), "sport": f["sport"],
                    "game_date": _day(f["commence_time"]), "commence_time": _ts(f["commence_time"]),
                    "home_team": f["home_team"], "away_team": f["away_team"], "home_win_prob": f["home_win_prob"],
                    "market_home_win_prob": mk.get("home_win_prob"), "home_margin": f["home_margin"],
                    "market_home_margin": mk.get("home_margin"), "total_points": f["total_points"],
                    "market_total": mk.get("total_points"), "confidence": f.get("confidence"),
                    "status": "final" if g else "open", "home_won": (g or {}).get("home_won"),
                    "final_margin": (g or {}).get("margin"), "final_total": (g or {}).get("total"),
                    "brier": (g or {}).get("brier"), "market_brier": (g or {}).get("market_brier")})
    return out


def game_rows(games: list[dict]) -> list[dict]:
    return [{**r, "league": LEAGUE.get(r["sport"], r["sport"])} for r in stats.team_rows(games)]


class AskDB:
    """One person's database: the shared tables plus only their own bets and swipes."""

    def __init__(self, data: dict):
        self.con = stats.connect()
        self.counts = {
            "picks": stats.load_table(self.con, "picks", PICKS, pick_rows(data.get("entries", []))),
            "baseline_bets": stats.load_table(self.con, "baseline_bets", BASELINES, baseline_rows(data.get("bench"))),
            "logic_checks": stats.load_table(self.con, "logic_checks", LOGIC, logic_rows(data.get("logic"))),
            "forecasts": stats.load_table(self.con, "forecasts", FORECASTS,
                                          forecast_rows(data.get("entries", []), data.get("bench"))),
            "pickem_entries": stats.load_table(self.con, "pickem_entries", PICKEM, pickem_rows(data.get("entries", []))),
            "team_games": stats.load_table(self.con, "team_games", TEAM_GAMES, game_rows(data.get("games", []))),
            "player_games": stats.load_table(self.con, "player_games", participation.COLUMNS, data.get("players") or []),
            "my_mock_bets": stats.load_table(self.con, "my_mock_bets", MOCK, mock_rows(data.get("bets", []))),
            "my_swipes": stats.load_table(self.con, "my_swipes", SWIPES,
                                          swipe_rows(data.get("swipes", []), (data.get("bench") or {}).get("results", {}))),
        }

    def query(self, sql: str) -> dict:
        return stats.run_query(self.con, sql, MAX_ROWS)

    def scalar(self, sql: str):
        return self.con.execute(sql).fetchone()[0]


def notes(db: AskDB, now: datetime) -> str:
    """Facts about the data right now, computed by code, for the prompt (dynamic instructions)."""
    c = db.counts
    lines = [f"Today is {now.astimezone(ET).date().isoformat()} (US Eastern)."]
    if c["picks"]:
        by = db.con.execute("SELECT status, COUNT(*) FROM picks GROUP BY status ORDER BY status").fetchall()
        scouts = [r[0] for r in db.con.execute("SELECT DISTINCT scout FROM picks ORDER BY 1").fetchall()]
        clv = db.scalar("SELECT COUNT(*) FROM picks WHERE clv_per_100 IS NOT NULL")
        lines.append(f"picks: {c['picks']} rows ({', '.join(f'{n} {s}' for s, n in by)}); scouts with picks: "
                     f"{', '.join(scouts)}; {clv} with a closing line value.")
    else:
        lines.append("picks: 0 rows. No agent picks have been logged yet.")
    if c["baseline_bets"]:
        lo, hi, games = db.con.execute("SELECT MIN(game_date), MAX(game_date), COUNT(DISTINCT home_team || away_team "
                                       "|| CAST(game_date AS VARCHAR)) FROM baseline_bets").fetchone()
        lines.append(f"baseline_bets: {c['baseline_bets']} rows from {games} finished games, {lo} to {hi}.")
    else:
        lines.append("baseline_bets: 0 rows. No priced game has finished yet.")
    if c["team_games"]:
        seasons = db.con.execute("SELECT league, MIN(season), MAX(season) FROM team_games GROUP BY 1 ORDER BY 1").fetchall()
        lines.append(f"team_games: {c['team_games']} rows; " + "; ".join(f"{lg} seasons {a} to {b}" for lg, a, b in seasons)
                     + ". The NFL's current season is 2026, the NBA's current season is 2026 (2026-27).")
    if c["player_games"]:
        by = db.con.execute("SELECT league, COUNT(DISTINCT player), MIN(game_date), MAX(game_date) FROM player_games "
                            "GROUP BY 1 ORDER BY 1").fetchall()
        lines.append(f"player_games: {c['player_games']} rows; " + "; ".join(f"{lg} {n} players, {a} to {b}" for lg, n, a, b in by)
                     + ". NBA covers only players Kalshi lists props for. You can't know who is in the table without "
                       "querying it: for any named player, write the query (kind sql). If it returns no rows, the answer "
                       "says we have no record of him.")
    else:
        lines.append("player_games: 0 rows. Who-played data hasn't been built yet.")
    if c["forecasts"]:
        final = db.scalar("SELECT COUNT(*) FROM forecasts WHERE status = 'final'")
        lines.append(f"forecasts: {c['forecasts']} rows, {final} final (graded against the market).")
    else:
        lines.append("forecasts: 0 rows. The Forecaster hasn't logged a forecast yet.")
    lines.append(f"logic_checks: {c['logic_checks']} rows. my_mock_bets: {c['my_mock_bets']} rows. "
                 f"my_swipes: {c['my_swipes']} rows.")
    return "\n".join(lines)


# --- the model's two jobs -------------------------------------------------------------------------------------

SQL_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["sql", "clarify", "out_of_scope"]},
        "message": {"type": "string", "description": "For clarify or out_of_scope: one or two short sentences to the user."},
        "sql": {"type": "string", "description": "One DuckDB SELECT (or WITH ... SELECT). Empty unless kind is sql."},
        "title": {"type": "string", "description": "A short title for the result, sentence case."},
        "chart": {
            "type": "object",
            "properties": {"type": {"type": "string", "enum": ["bar", "line", "none"]},
                           "x": {"type": "string", "description": "Result column for the labels (bar) or the dates (line)."},
                           "y": {"type": "string", "description": "Result column with the number to plot."}},
            "required": ["type", "x", "y"],
        },
    },
    "required": ["kind", "message", "sql", "title", "chart"],
}

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string", "description": "One to three short sentences."}},
    "required": ["answer"],
}

SQL_SYSTEM = """You turn questions about Advantage Lab's betting record into one read-only DuckDB query.
Advantage Lab is paper trading only: agents log picks before games, code grades them after.

Rules:
- kind "sql" with one SELECT for questions the tables can answer. Use only the tables and columns listed.
- kind "out_of_scope" for anything else: predictions ("who will win"), betting advice ("what should I bet"),
  other people's bets, or data we don't have. Say briefly what you can answer instead.
- kind "clarify" only if the question can't be read sensibly at all. Prefer a sensible reading.
- Name columns plainly (e.g. avg_clv_per_100, picks, win_rate). Round averages with ROUND(x, 2).
- For averages, also return the count behind them (COUNT(*) AS n) so the sample size is visible.
- Ignore rows with NULL in the column you average (e.g. WHERE clv_per_100 IS NOT NULL), and graded
  results only (status = 'graded') when you measure how picks did.
- At most 50 rows. ORDER BY something meaningful.
- With or without a player: join team_games t to player_games p ON p.league = t.league AND p.game_date =
  t.game_date AND p.team = t.team, find him with p.player_key LIKE '%lastname%', and group by whether
  p.status = 'played'. Return games, wins, losses, average margin per group, and for NBA how many of the games
  without him were 'did not play' (confirmed) vs 'not listed'. If the name could match more than one player,
  include p.player in the result.
- No comments, no semicolons, no file or system functions.
- chart: "bar" for a number per category (x = the label column, y = the number), "line" for a number over
  dates (x = a DATE column), "none" for a single number or a list. Use exact result column names."""

ANSWER_SYSTEM = f"""You write the answer to a question from the result of a SQL query that already ran.
- One to three short, plain sentences. Sentence case. No semicolons.
- Use only numbers that appear in the result or the notes. Copy them as they are (you may round them, or
  write a 0-1 fraction as a percent). Never compute new numbers, never add numbers from memory.
- When the result measures how bets did (returns, profit, closing line value, win rate, Brier score), mention
  the sample size, and call a sample under {SMALL_SAMPLE} bets "too few to tell much". Don't add that caveat to
  counts, standings, prices or other plain facts.
- If the result is empty, say plainly that there is nothing to show yet and why, using the notes.
- With or without a player: give the team's record both ways, and say how the games without him are known
  ("Kalshi confirmed he sat" for did not play, "no Kalshi market for him, so likely out" for not listed, "no
  snaps" for the NFL).
- Describe the past only. No predictions, no betting advice, never "lock", "guaranteed" or "sure thing"."""


def sql_prompt(question: str, db_notes: str, error: str | None = None, previous: str | None = None) -> str:
    out = f"Tables:\n{SCHEMA_DOC}\n\nNotes about the data right now:\n{db_notes}\n\nQuestion: {question}"
    if error:
        out += f"\n\nYour previous query:\n{previous}\nwas refused or failed: {error}\nWrite a corrected query."
    return out


def answer_prompt(question: str, sql: str, result: dict, db_notes: str) -> str:
    head = " | ".join(result["columns"])
    body = "\n".join(" | ".join("NULL" if v is None else str(v) for v in row) for row in result["rows"])
    more = "\n(more rows not shown)" if result["truncated"] else ""
    return (f"Question: {question}\n\nSQL:\n{sql}\n\nResult ({len(result['rows'])} rows):\n{head}\n{body or '(no rows)'}{more}"
            f"\n\nNotes about the data:\n{db_notes}")


# --- checks ---------------------------------------------------------------------------------------------------

ALLOWED_CONSTANTS = [100.0, float(SMALL_SAMPLE)]     # "per $100", and the sample-size rule the answer writer is given


def number_pool(result: dict, *texts: str) -> list[float]:
    """Numbers an answer may use: every value in the result (a 0-1 share also as a percent), each numeric
    column's total ("11 of 17 games"), the row count, the units and thresholds in the instructions, and
    numbers in the notes or the question. Anything else is an invented number."""
    pool = [float(len(result["rows"]))] + ALLOWED_CONSTANTS
    totals: dict[int, float] = {}
    for row in result["rows"]:
        for i, v in enumerate(row):
            if isinstance(v, bool) or v is None:
                continue
            if isinstance(v, (int, float)):
                pool += [float(v), float(v) * 100] if -1 <= v <= 1 else [float(v)]
                totals[i] = totals.get(i, 0.0) + float(v)
            elif isinstance(v, str):
                pool += [n for n, _d in cardbuilder.numbers_in(v)]
    if len(result["rows"]) > 1:
        pool += list(totals.values())
    for t in texts:
        pool += [n for n, _d in cardbuilder.numbers_in(t)]
    return pool


def check_answer(text: str, pool: list[float]) -> str | None:
    """None if the answer is fine, else why it was dropped."""
    text = (text or "").strip()
    if not text:
        return "empty"
    if len(text) > 500:
        return "too long"
    m = cardbuilder.BANNED.search(text)
    if m:
        return f"banned wording: '{m.group(0)}'"
    for value, decimals in cardbuilder.numbers_in(text):
        if not cardbuilder.number_supported(value, decimals, pool):
            return f"the number {value:g} isn't in the query result"
    return None


def chart_spec(spec: dict | None, result: dict) -> dict | None:
    """The model's chart choice, kept only if it fits the result: real columns, numbers to plot, 2+ rows."""
    if not spec or spec.get("type") not in ("bar", "line"):
        return None
    cols = result["columns"]
    x, y = spec.get("x"), spec.get("y")
    if x not in cols or y not in cols or x == y:
        return None
    xi, yi = cols.index(x), cols.index(y)
    points = [(row[xi], row[yi]) for row in result["rows"] if row[yi] is not None]
    if len(points) < 2 or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for _x, v in points):
        return None
    if spec["type"] == "line":
        if not all(isinstance(k, str) and re.match(r"^\d{4}-\d{2}-\d{2}", k) for k, _v in points):
            return None
        points.sort(key=lambda p: p[0])
    return {"type": spec["type"], "x": x, "y": y,
            "points": [{"label": "n/a" if k is None else str(k), "value": float(v)} for k, v in points[:20]]}


# --- the run ----------------------------------------------------------------------------------------------------

_answers: dict[tuple, tuple[float, list[dict]]] = {}
_answers_lock = threading.Lock()


def _stamp(data: dict) -> str:
    entries = data.get("entries", [])
    return "|".join([str(len(entries)), entries[-1]["hash"][:12] if entries else "",
                     str((data.get("bench") or {}).get("built_at")), str(len(data.get("bets", []))),
                     str(len(data.get("swipes", []))), str(len(data.get("games", [])))])


def clean_question(q: str) -> str:
    return re.sub(r"\s+", " ", (q or "")).strip()[:MAX_QUESTION_CHARS]


def run(question: str, user: str, data: dict, now: datetime):
    """Yields events for the page: step, sql, result, answer, done (or error). Every step is real.
    The whole question is one trace (when tracing is on), and "done" carries its id."""
    root = tracing.start("ask.question", question_chars=len(question or ""))
    try:
        for e in _run(question, user, data, now, root):
            if e["type"] == "done" and not e.get("cached") and (tid := tracing.trace_id(root)):
                e = {**e, "trace_id": tid}
            yield e
    finally:
        root.end()
        tracing.flush()


def _run(question: str, user: str, data: dict, now: datetime, root):
    t0 = time.time()
    question = clean_question(question)
    if len(question) < 3:
        yield {"type": "error", "message": "Type a question first."}
        return
    key = (user, question.lower(), _stamp(data))
    with _answers_lock:
        hit = _answers.get(key)
    if hit and time.time() - hit[0] < ANSWER_TTL_SECONDS:
        for e in hit[1]:
            yield {**e, "cached": True} if e["type"] == "done" else e
        return

    events: list[dict] = []

    def emit(e):
        events.append(e)
        return e

    tokens = Counter()
    yield emit({"type": "step", "step": "data", "text": "Loading the ledger, baselines and your bets"})
    with tracing.child("ask.load_data", root) as s:
        db = AskDB(data)
        db_notes = notes(db, now)
        tracing.set(s, **{f"rows.{k}": v for k, v in db.counts.items()})
    yield emit({"type": "tables", "counts": db.counts})

    plan = sql = result = None
    error = None
    for attempt, effort in enumerate(("low", "medium"), start=1):
        yield emit({"type": "step", "step": "sql", "text": "Writing the query" if attempt == 1 else
                    "Fixing the query", "thinking": effort, "attempt": attempt})
        try:
            with tracing.child("agent.sql_writer", root, attempt=attempt, reasoning_level=effort):
                plan, usage = llm.generate_json(sql_prompt(question, db_notes, error, sql), SQL_SCHEMA,
                                                system=SQL_SYSTEM, thinking=effort, timeout_ms=CALL_TIMEOUT_MS)
            tokens.update({k: usage.get(k, 0) for k in ("input", "output", "thinking")})
        except llm.LLMError as exc:
            log.warning("Ask: SQL writer failed: %s", exc)
            yield emit({"type": "error", "message": "The query writer isn't answering right now. Try again in a minute."})
            return
        if plan.get("kind") != "sql":
            msg = (plan.get("message") or "").strip() or "I can only answer questions about the recorded picks and results."
            yield emit({"type": "answer", "text": msg, "kind": plan.get("kind"), "checked": None})
            yield emit({"type": "done", "seconds": round(time.time() - t0, 1), "tokens": dict(tokens)})
            _remember(key, events)
            return
        sql = (plan.get("sql") or "").strip()
        try:
            q0 = time.time()
            with tracing.child("guardrail.read_only_query", root, attempt=attempt) as s:
                try:
                    result = db.query(sql)
                    tracing.set(s, rows=len(result["rows"]))
                except stats.SQLRefused as exc:
                    tracing.set(s, refused=str(exc))
                    raise
            result["ms"] = round(1000 * (time.time() - q0))
            break
        except stats.SQLRefused as exc:
            error = str(exc)
            yield emit({"type": "refused", "sql": sql, "reason": error, "attempt": attempt})
            result = None
    if result is None:
        yield emit({"type": "error", "message": f"I couldn't write a working query for that ({error}). "
                                                 "Try asking it another way."})
        yield emit({"type": "done", "seconds": round(time.time() - t0, 1), "tokens": dict(tokens)})
        return

    yield emit({"type": "sql", "sql": stats.check_sql(sql), "title": (plan.get("title") or "").strip()[:120]})
    yield emit({"type": "result", **result, "chart": chart_spec(plan.get("chart"), result)})

    yield emit({"type": "step", "step": "answer", "text": "Writing the answer", "thinking": "low"})
    text, why = None, None
    try:
        with tracing.child("agent.answer_writer", root, reasoning_level="low"):
            out, usage = llm.generate_json(answer_prompt(question, sql, result, db_notes), ANSWER_SCHEMA,
                                           system=ANSWER_SYSTEM, thinking="low", timeout_ms=CALL_TIMEOUT_MS)
        tokens.update({k: usage.get(k, 0) for k in ("input", "output", "thinking")})
        text = (out.get("answer") or "").strip()
        with tracing.child("guardrail.number_check", root) as s:
            why = check_answer(text, number_pool(result, db_notes, question))
            tracing.set(s, passed=why is None, reason=why)
    except llm.LLMError as exc:
        why = f"the answer writer failed ({exc.__class__.__name__})"
    if why:
        log.info("Ask: answer dropped: %s | %s", why, text)
        yield emit({"type": "answer", "text": None, "dropped": why, "checked": False})
    else:
        yield emit({"type": "answer", "text": text, "checked": True})
    yield emit({"type": "done", "seconds": round(time.time() - t0, 1), "tokens": dict(tokens)})
    log.info("Ask: %r → %d rows, %.1f s, tokens %s", question, len(result["rows"]), time.time() - t0, dict(tokens))
    _remember(key, events)


def _remember(key, events):
    with _answers_lock:
        if len(_answers) > 500:
            _answers.clear()
        _answers[key] = (time.time(), list(events))


def clear_cache() -> None:
    with _answers_lock:
        _answers.clear()


def table_summary(data: dict) -> dict:
    """What the page lists under 'What you can ask about' (row counts without building the database)."""
    bench = data.get("bench")
    counts = {"picks": len(pick_rows(data.get("entries", []))), "baseline_bets": len(baseline_rows(bench)),
              "logic_checks": len(logic_rows(data.get("logic"))),
              "forecasts": len(forecast_rows(data.get("entries", []), bench)),
              "pickem_entries": len(pickem_rows(data.get("entries", []))), "team_games": len(stats.team_rows(data.get("games", []))),
              "player_games": len(data.get("players") or []),
              "my_mock_bets": len(data.get("bets", [])), "my_swipes": len(data.get("swipes", []))}
    return {"counts": counts, "examples": EXAMPLES}
