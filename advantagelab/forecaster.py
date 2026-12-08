"""Forecaster: the one scout that asks a language model who wins. An experiment, measured against the market.

Research basis (Prophet Arena, ICLR 2026): frontier models about tie prediction markets on Brier score,
and lose close to the start, when markets absorb news faster. To profit, a forecast has to beat the
books' price by more than their cut. So this scout is the weakest route on paper, and the point is to
measure it honestly, next to the code-only scouts.

How one forecast is made (once per game, before it starts):
  1. Code builds a fact sheet from team_games (advantagelab/stats.py): each team's record, home or road
     record, last 5 games, rest days, head to head, league context, and how widely results spread.
  2. A Google-Search-grounded call collects injury and lineup news, with its sources (FORECASTER_NEWS).
  3. The forecast call, at "high" reasoning (the hardest judgment in the app; the card writers run at
     "low"), returns the home team's chance to win, the expected margin and total, and 2-4 reasons that
     cite the facts. It never sees the odds, so its number is its own.
  4. Code checks it: the numbers in range, the chance consistent with the margin, every number in a
     reason found in the facts it cites (the same check as the cards). The market's view at that moment
     (no-vig chance, the books' main spread and total, from code) is stored next to it.
  5. The forecast goes into the hash-chained ledger before the game starts (kind "forecast"), so it can't
     be changed after the result is known. The Scoreboard grades every one against the market.

Then, on every sportsbook pull, the forecast prices the main lines (moneyline from its chance, spreads and
totals from a normal model around its margin and total, as in advantagelab/ladder.py). Where a price pays
more than the forecast says it's worth, that's a candidate, and the Risk Manager asks for a bigger edge
from this scout (FORECAST_MIN_EDGE) than from the others. A forecast whose chance and margin disagree
makes no candidates.

No leakage: these are live games after the model's training data ends, and each forecast is logged
before the start. The news search could surface a betting line in an article; the prompt says to ignore
any, but it isn't strictly blind, and the How it works page says so.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from statistics import NormalDist

from advantagelab import config, ladder, llm, oddsmath, stats, tracing
from advantagelab.candidates import Candidate, bet_key, describe_bet, make_id
from advantagelab.cardbuilder import ET, POINTS_SCHEMA, STYLE, check_point, fact
from advantagelab.scouts.price import NOT_IN_CONSENSUS, group_lines
from advantagelab.timeutil import iso, parse

log = logging.getLogger("advantagelab.forecaster")
N = NormalDist()
FORECAST_VERSION = 1
MIN_GAMES = 4                    # a team needs this many games this season for a forecast
MIN_LEAD_MINUTES = 10            # no new forecasts this close to the start
INCONSISTENT = 0.15              # chance vs margin: a bigger gap means the forecast contradicts itself
NEWS_CHARS = 1200
CALL_TIMEOUT_MS = 90_000
PLAUSIBLE = {"basketball_nba": {"margin": 30, "total": (170, 290)},
             "americanfootball_nfl": {"margin": 28, "total": (15, 80)}}


def league(sport: str) -> str:
    return config.SPORTS.get(sport, {}).get("label", sport)


# --- 1. the fact sheet (code) --------------------------------------------------------------------------------

def _one(con, sql: str, params: list) -> tuple:
    return con.cursor().execute(sql, params).fetchone()


def _games(n: int) -> str:
    return f"{n} game{'' if n == 1 else 's'}"


def _record(w, l, t) -> str:
    return f"{w}-{l}" + (f"-{t}" if t else "")


def _wlt(rows_sql: str) -> str:
    return (f"SELECT COUNT(*), SUM(CASE WHEN margin > 0 THEN 1 ELSE 0 END), SUM(CASE WHEN margin < 0 THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN margin = 0 THEN 1 ELSE 0 END), AVG(margin), AVG(points_for), AVG(points_against) FROM ({rows_sql})")


def team_facts(con, sport: str, season: int, team: str, home: bool, day: date, start: int) -> tuple[list[dict], int]:
    """Facts about one team before `day`. Returns (facts, games this season)."""
    base = ("SELECT * FROM team_games WHERE sport = ? AND season = ? AND team = ? AND game_date < ? "
            "AND NOT COALESCE(playoff, false)")
    args = [sport, season, team, day]
    n, w, l, t, m, pf, pa = _one(con, _wlt(base), args)
    if not n:
        return [], 0
    out = [fact(f"F{start}", f"{team} this season: {_record(w, l, t)} in {_games(n)}, average margin {m:+.1f}, "
                             f"{pf:.1f} points scored and {pa:.1f} allowed per game")]
    where = "at home" if home else "on the road"
    hn, hw, hl, ht, hm, _pf, _pa = _one(con, _wlt(base + " AND is_home = ? AND NOT COALESCE(neutral, false)"), args + [home])
    if hn:
        out.append(fact(f"F{start + 1}", f"{team} {where} this season: {_record(hw, hl, ht)} in {_games(hn)}, "
                                         f"average margin {hm:+.1f}"))
    ln, lw, ll, lt, lm, _pf, _pa = _one(con, _wlt(base + " ORDER BY game_date DESC LIMIT 5"), args)
    if ln:
        out.append(fact(f"F{start + 2}", f"{team} last {_games(ln)}: {_record(lw, ll, lt)}, average margin {lm:+.1f}"))
    last = _one(con, "SELECT MAX(game_date) FROM team_games WHERE sport = ? AND team = ? AND game_date < ?", [sport, team, day])[0]
    if last:
        days = (day - last).days
        out.append(fact(f"F{start + 3}", f"{team} last played {last:%b} {last.day}, {days} day{'' if days == 1 else 's'} before this game", days))
    if sport == "americanfootball_nfl":
        cn, cov = _one(con, "SELECT COUNT(*), COUNT(*) FILTER (WHERE ats = 'cover') FROM team_games WHERE sport = ? AND "
                            "season = ? AND team = ? AND game_date < ? AND ats IS NOT NULL", args)
        if cn:
            out.append(fact(f"F{start + 4}", f"{team} covered the spread in {cov} of {_games(cn)} this season"))
    return out, n


def fact_sheet(con, game: dict, season: int) -> list[dict]:
    """Everything the Forecaster may use, from code. Raises ValueError if a team has too few games."""
    sport, home, away = game["sport"], game["home_team"], game["away_team"]
    start = parse(game["commence_time"]).astimezone(ET)
    day = start.date()
    clock = start.strftime("%I:%M %p").lstrip("0")
    facts = [fact("F1", f"Game: {away} (away) at {home} (home), {league(sport)}, {start:%a %b} {start.day}, {clock} ET")]
    hf, hn = team_facts(con, sport, season, home, True, day, 2)
    af, an = team_facts(con, sport, season, away, False, day, 8)
    if min(hn, an) < MIN_GAMES:
        raise ValueError(f"too few games this season ({home}: {hn}, {away}: {an}, need {MIN_GAMES})")
    facts += hf + af
    g, hw, avg_total = _one(con, "SELECT COUNT(*), AVG(won), AVG(total_points) FROM team_games WHERE sport = ? AND "
                                 "season = ? AND is_home AND NOT COALESCE(neutral, false) AND game_date < ?",
                            [sport, season, day])
    if g:
        facts.append(fact("F14", f"Home teams in the {league(sport)} this season: won {100 * hw:.1f}% of {g} games, "
                                 f"{avg_total:.1f} total points per game on average"))
    hh, hhw, hhl, hht, _m, _pf, _pa = _one(con, _wlt(
        "SELECT * FROM team_games WHERE sport = ? AND season >= ? AND team = ? AND opponent = ? AND game_date < ?"),
        [sport, season - 1, home, away, day])
    if hh:
        facts.append(fact("F15", f"Head to head since the {season - 1} season: {home} {_record(hhw, hhl, hht)} "
                                 f"against {away} ({_games(hh)})"))
    sd = ladder.SD.get(sport, {})
    if sd:
        facts.append(fact("F16", f"How widely results spread in the {league(sport)}: the final margin lands about "
                                 f"{sd['spreads']:g} points from a good forecast, and the total about {sd['totals']:g} "
                                 f"points (one standard deviation)"))
    return facts


# --- 2. news (grounded search) --------------------------------------------------------------------------------

NEWS_SYSTEM = ("You collect injury and lineup news for one game, from a web search. Plain short bullet points, "
               "one per player or item. Say who is out, doubtful or questionable for each team, and any other "
               "lineup news. No betting odds, no predictions. If you find nothing recent, say so.")


def news(game: dict) -> dict:
    start = parse(game["commence_time"]).astimezone(ET)
    prompt = (f"Injury report and lineup news for the {league(game['sport'])} game {game['away_team']} at "
              f"{game['home_team']} on {start:%A, %B} {start.day}, {start.year}, as of today.")
    text, sources, usage = llm.grounded_text(prompt, system=NEWS_SYSTEM, thinking="low", timeout_ms=45_000)
    html = usage.pop("search_html", "")
    return {"text": text[:NEWS_CHARS], "sources": sources, "search_html": html, "usage": usage}


# --- 3. the forecast (LLM) -------------------------------------------------------------------------------------

SCHEMA = {
    "type": "object",
    "properties": {
        "home_win_prob": {"type": "number", "description": "Chance the home team wins, 0.03 to 0.97."},
        "home_margin": {"type": "number", "description": "Expected home points minus away points."},
        "total_points": {"type": "number", "description": "Expected combined points."},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "reasons": POINTS_SCHEMA["properties"]["points"],
    },
    "required": ["home_win_prob", "home_margin", "total_points", "confidence", "reasons"],
}

SYSTEM = f"""You are the Forecaster on a sports research team. Estimate one game's outcome from a fact sheet of
team stats (F facts) and, when given, injury news from a web search (N1).
You do NOT see betting odds, on purpose: the test is whether your own estimate beats the market's.
Return:
- home_win_prob: the home team's chance to win, between 0.03 and 0.97. Be calibrated: 0.60 means the home
  team wins about 6 of 10 games like this one.
- home_margin: expected home points minus away points (negative when the away team is better). Keep it
  consistent with home_win_prob, given how widely results spread (the facts say how much).
- total_points: expected combined points.
- confidence: how much the facts and news tell you (low, medium or high).
- reasons: 2 to 4 points behind your estimate. A reason may cite N1 for who is injured, but any number it
  states must come from an F fact it cites. Ignore any betting line the news mentions.
{STYLE}"""


def _prompt(facts: list[dict], news_doc: dict | None) -> str:
    sheet = "\n".join(f"{f['id']}: {f['text']}" for f in facts)
    n = f"\nN1 (injury news from a web search, not checked by code): {news_doc['text']}" if news_doc and news_doc.get("text") else ""
    return f"Fact sheet:\n{sheet}{n}\n\nForecast this game."


def validate(out: dict, sport: str, facts: dict[str, dict]) -> tuple[dict, list[str]]:
    """Code checks on the model's forecast. Returns (cleaned, problems). A problem in the numbers raises."""
    try:
        p, m, t = float(out["home_win_prob"]), float(out["home_margin"]), float(out["total_points"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"missing or non-numeric forecast ({exc})") from exc
    if not 0 < p < 1:
        raise ValueError(f"home_win_prob {p} is not a chance")
    lim = PLAUSIBLE.get(sport, {"margin": 40, "total": (0, 400)})
    if abs(m) > lim["margin"] or not lim["total"][0] <= t <= lim["total"][1]:
        raise ValueError(f"implausible margin {m} or total {t}")
    p = min(0.97, max(0.03, p))
    sd = ladder.SD.get(sport, {}).get("spreads", 12.0)
    from_margin = N.cdf(m / sd)
    problems = []
    consistent = abs(from_margin - p) <= INCONSISTENT
    if not consistent:
        problems.append(f"its chance ({p:.0%}) and its margin ({m:+.1f}, about {from_margin:.0%}) disagree")
    reasons, dropped = [], []
    for r in out.get("reasons") or []:
        why = check_point(r, facts)
        if why:
            dropped.append({"text": r.get("text"), "why": why})
        else:
            reasons.append({"text": r["text"].strip(), "facts": [f for f in r["facts"] if f in facts]})
    return {"home_win_prob": round(p, 4), "home_margin": round(m, 1), "total_points": round(t, 1),
            "confidence": out.get("confidence") if out.get("confidence") in ("low", "medium", "high") else "low",
            "consistent": consistent, "margin_prob": round(from_margin, 4), "reasons": reasons,
            "dropped": dropped}, problems


# --- 4. the market at that moment (code) ------------------------------------------------------------------------

def market_view(rows: list[dict], event_id: str, home: str) -> dict:
    """The sportsbooks' view when the forecast was made: no-vig chance of a home win, and the centers of
    the margin and total from the main lines (ladder.centers). Kalshi never counts."""
    rows = [r for r in rows if r["event_id"] == event_id and r["book"] not in NOT_IN_CONSENSUS]
    out = {"home_win_prob": None, "home_margin": None, "total_points": None, "spread_line": None,
           "total_line": None, "books": 0}
    probs = []
    for (_e, market, _line), books in group_lines(rows).items():
        if market != "h2h":
            continue
        for sides in books.values():
            names = sorted(sides)
            if len(names) == 2 and home in names:
                probs.append(dict(zip(names, oddsmath.no_vig_probs([sides[n]["price_decimal"] for n in names])))[home])
    if len(probs) >= 2:
        out["home_win_prob"], out["books"] = round(sum(probs) / len(probs), 4), len(probs)
    cs = ladder.centers(rows)
    if (event_id, "spreads") in cs:
        c = cs[(event_id, "spreads")]
        out["home_margin"], out["spread_line"] = round(c.mu, 2), c.line
    if (event_id, "totals") in cs:
        c = cs[(event_id, "totals")]
        out["total_points"], out["total_line"] = round(c.mu, 2), c.line
    return out


# --- the whole forecast for one game ---------------------------------------------------------------------------

def make_forecast(game: dict, odds_rows: list[dict], db, now: datetime, use_news: bool = True) -> dict:
    """One game's forecast record (the ledger body). Raises ValueError or llm.LLMError when it can't."""
    sport = game["sport"]
    season = stats.current_season(sport, parse(game["commence_time"]).astimezone(ET).date())
    facts = fact_sheet(db.con, game, season)
    usage = {}
    news_doc = None
    if use_news:
        with tracing.span("agent.news_search") as s:
            try:
                news_doc = news(game)
                usage["news"] = news_doc.pop("usage")
                tracing.set(s, sources=len(news_doc["sources"]))
            except llm.LLMError as exc:
                log.warning("No news for %s: %s", game["event_id"], exc)
                news_doc = {"text": "", "sources": [], "error": str(exc)[:200]}
    by_id = {f["id"]: f for f in facts}
    if news_doc and news_doc.get("text"):
        by_id["N1"] = {"id": "N1", "text": news_doc["text"], "values": []}   # names and statuses only, no numbers
    with tracing.span("agent.forecaster", reasoning_level="high", facts=len(facts)) as s:
        out, u = llm.generate_json(_prompt(facts, news_doc), SCHEMA, system=SYSTEM, thinking="high",
                                   timeout_ms=CALL_TIMEOUT_MS)
        usage["forecast"] = u
        clean, problems = validate(out, sport, by_id)
        tracing.set(s, home_win_prob=clean["home_win_prob"], consistent=clean["consistent"],
                    reasons_kept=len(clean["reasons"]), reasons_dropped=len(clean["dropped"]))
    return {
        "version": FORECAST_VERSION, "sport": sport, "event_id": game["event_id"],
        "commence_time": game["commence_time"], "home_team": game["home_team"], "away_team": game["away_team"],
        "forecast_at": iso(now), **clean, "problems": problems,
        "market": market_view(odds_rows, game["event_id"], game["home_team"]),
        "facts": [{"id": f["id"], "text": f["text"]} for f in facts],
        "news": news_doc, "model": u.get("model"), "thinking": "high",
        "tokens": {k: sum(v.get(k, 0) or 0 for v in usage.values()) for k in ("input", "output", "thinking")},
        "search_queries": (usage.get("news") or {}).get("search_queries", 0),
    }


# --- pricing bets from a forecast --------------------------------------------------------------------------------

def chance(fc: dict, market: str, side: str, point: float | None) -> float | None:
    """The forecast's chance that this bet wins."""
    home = fc["home_team"]
    if market == "h2h":
        return fc["home_win_prob"] if side == home else 1 - fc["home_win_prob"]
    sd = ladder.SD.get(fc["sport"], {}).get(market)
    if sd is None or point is None:
        return None
    mu = fc["home_margin"] if market == "spreads" else fc["total_points"]
    c = ladder.Center(fc["sport"], fc["event_id"], market, 0.0, 0.5, (), mu, sd, home)
    return ladder.fair(c, side, point)


def candidates(fc: dict, rows: list[dict]) -> list[Candidate]:
    """Candidates from one forecast, on the lines at least two sportsbooks price (so the referee can find a
    closing price), at every venue in `rows` (sportsbooks and Kalshi)."""
    if not fc.get("consistent"):
        return []
    rows = [r for r in rows if r["event_id"] == fc["event_id"]]
    consensus: dict[str, list[str]] = {}
    for (_e, _m, _l), books in group_lines([r for r in rows if r["book"] not in NOT_IN_CONSENSUS]).items():
        if len(books) < 2:
            continue
        for sides in books.values():
            for r in sides.values():
                consensus.setdefault(bet_key(r["event_id"], r["market"], r["side"], r.get("point")), sorted(books))
    out = []
    for r in rows:
        key = bet_key(r["event_id"], r["market"], r["side"], r.get("point"))
        if key not in consensus:
            continue
        p = chance(fc, r["market"], r["side"], r.get("point"))
        if p is None or not 0 < p < 1:
            continue
        price = r["price_decimal"]
        ev = oddsmath.ev_per_100(p, price)
        if ev <= 0:
            continue
        point = r.get("point")
        out.append(Candidate(
            candidate_id=make_id("forecaster", r["event_id"], r["market"], r["side"], point, r["book"], r["ts"]),
            scout="forecaster", sport=r["sport"], event_id=r["event_id"], commence_time=r["commence_time"],
            home_team=r["home_team"], away_team=r["away_team"], market=r["market"], side=r["side"], point=point,
            bet=describe_bet(r["market"], r["side"], point), venue=r["book"], price_decimal=price,
            price_american=int(r["price_american"]), priced_at=r["ts"], price_updated_at=r.get("market_last_update"),
            fair_prob=p, implied_prob=oddsmath.implied_prob(price), edge=ev / 100, ev_per_100=ev,
            consensus_books=[b for b in consensus[key] if b != r["book"]], sharp_prob=None,
            method=describe(fc), liquidity=r.get("liquidity"),
            venue_ref={**(r.get("venue_ref") or {}), "fair_source": "forecaster", "forecast_at": fc["forecast_at"],
                       "forecast_home_win_prob": fc["home_win_prob"], "forecast_margin": fc["home_margin"],
                       "forecast_total": fc["total_points"]},
        ))
    return out


def describe(fc: dict) -> str:
    return (f"The Forecaster's own estimate, not the market's: a language model read team stats"
            f"{' and injury news' if (fc.get('news') or {}).get('text') else ''} without seeing any odds, and gave "
            f"{fc['home_team']} a {100 * fc['home_win_prob']:.0f}% chance to win, a margin of {fc['home_margin']:+.1f} "
            f"and a total of {fc['total_points']:.1f}. Spreads and totals use a normal model around those.")


# --- the scout -----------------------------------------------------------------------------------------------------

def stored(entries: list[dict]) -> dict[str, dict]:
    """event_id → its forecast (the current version) from ledger entries."""
    out = {}
    for e in entries:
        if e["kind"] == "forecast" and e["body"].get("version") == FORECAST_VERSION:
            out[e["body"]["event_id"]] = {**e["body"], "seq": e["seq"], "hash": e["hash"]}
    return out


def games_due(rows: list[dict], have: set[str], now: datetime) -> list[dict]:
    games = {}
    for r in rows:
        if r["book"] == "kalshi" or r["event_id"] in have or r["event_id"] in games:
            continue
        start = parse(r["commence_time"])
        if now + timedelta(minutes=MIN_LEAD_MINUTES) < start <= now + timedelta(hours=config.FORECAST_HOURS):
            games[r["event_id"]] = {k: r[k] for k in ("sport", "event_id", "commence_time", "home_team", "away_team")}
    return sorted(games.values(), key=lambda g: g["commence_time"])


def scout(rows: list[dict], now: datetime, ledger=None, allow_new: bool = True, db_for=None) -> dict:
    """The Forecaster's turn in the fan-out: forecast games that have none yet (logged to the ledger), then
    price this pull's lines with every forecast. Returns {"candidates", ...report}."""
    entries = ledger.entries() if ledger is not None else []
    have = stored(entries)
    report = {"forecasts_new": 0, "forecasts_used": 0, "failed": [], "tokens": {"input": 0, "output": 0, "thinking": 0},
              "search_queries": 0}
    if allow_new and config.FORECASTER == "on" and ledger is not None:
        due = games_due(rows, set(have), now)[:config.FORECAST_MAX_PER_RUN]
        if due:
            made = _forecast_many(due, rows, now, db_for or _db_for(), report)
            for body in made:
                try:
                    e = ledger.append_forecast(body, now)
                    have[body["event_id"]] = {**body, "seq": e["seq"], "hash": e["hash"]}
                    report["forecasts_new"] += 1
                except Exception as exc:  # noqa: BLE001  e.g. the game started while we were thinking
                    report["failed"].append({"event_id": body["event_id"], "why": f"not logged: {exc}"[:200]})
    out = []
    events = {r["event_id"] for r in rows}
    for event_id in events & set(have):
        fc = have[event_id]
        if parse(fc["commence_time"]) <= now:
            continue
        report["forecasts_used"] += 1
        out += candidates(fc, rows)
    report["candidates"] = out
    return report


def _db_for():
    dbs, lock = {}, threading.Lock()

    def get(sport):
        with lock:
            if sport not in dbs:
                dbs[sport] = stats.StatsDB.from_saved(sport)
            return dbs[sport]
    return get


def _forecast_many(games: list[dict], rows: list[dict], now: datetime, db_for, report: dict) -> list[dict]:
    t0 = time.monotonic()
    made = []

    def one(g):
        if time.monotonic() - t0 > config.FORECAST_BUDGET_SECONDS:
            return None, "out of time this run (next pull)"
        with tracing.span("forecaster.game", game=f"{g['away_team']} at {g['home_team']}") as s:
            try:
                return make_forecast(g, rows, db_for(g["sport"]), now, use_news=config.FORECASTER_NEWS == "on"), None
            except (ValueError, llm.LLMError) as exc:
                tracing.set(s, failed=str(exc)[:200])
                return None, str(exc)[:200]

    with ThreadPoolExecutor(max_workers=4) as pool:
        for g, (body, why) in zip(games, pool.map(tracing.wrap(one), games)):
            if body:
                made.append(body)
                for k in report["tokens"]:
                    report["tokens"][k] += body["tokens"].get(k, 0)
                report["search_queries"] += body.get("search_queries", 0)
            else:
                report["failed"].append({"event_id": g["event_id"], "game": f"{g['away_team']} at {g['home_team']}",
                                         "why": why})
    return made


# --- grading (the Scoreboard) -------------------------------------------------------------------------------------

def grade(fc: dict, result: dict) -> dict | None:
    """A finished game's forecast vs the market. None if the score row is for other teams."""
    if {result.get("home_team"), result.get("away_team")} != {fc["home_team"], fc["away_team"]}:
        return None
    hs, as_ = int(result["home_score"]), int(result["away_score"])
    if result.get("home_team") != fc["home_team"]:
        hs, as_ = as_, hs
    margin, total = hs - as_, hs + as_
    won = None if margin == 0 else int(margin > 0)
    mk = fc.get("market") or {}
    out = {"event_id": fc["event_id"], "sport": fc["sport"], "game": f"{fc['away_team']} at {fc['home_team']}",
           "commence_time": fc["commence_time"], "home_won": won, "margin": margin, "total": total,
           "forecast": fc["home_win_prob"], "market": mk.get("home_win_prob"),
           "margin_error": round(abs(fc["home_margin"] - margin), 2),
           "market_margin_error": None if mk.get("home_margin") is None else round(abs(mk["home_margin"] - margin), 2),
           "total_error": round(abs(fc["total_points"] - total), 2),
           "market_total_error": None if mk.get("total_points") is None else round(abs(mk["total_points"] - total), 2)}
    if won is not None:
        out["brier"] = round((fc["home_win_prob"] - won) ** 2, 4)
        out["market_brier"] = None if mk.get("home_win_prob") is None else round((mk["home_win_prob"] - won) ** 2, 4)
    return out


def view(entries: list[dict], results: dict[str, dict], sport: str | None = None) -> dict:
    """The Scoreboard's Forecaster section: every forecast, and the graded ones against the market."""
    fcs = [f for f in stored(entries).values() if sport in (None, "all") or f["sport"] == sport]
    graded = [g for f in fcs if f["event_id"] in results and (g := grade(f, results[f["event_id"]]))]
    both = [g for g in graded if g.get("brier") is not None and g.get("market_brier") is not None]
    mm = [g for g in graded if g["market_margin_error"] is not None]
    mt = [g for g in graded if g["market_total_error"] is not None]

    def avg(xs):
        return round(sum(xs) / len(xs), 4) if xs else None

    return {
        "forecasts": len(fcs), "graded": len(graded), "open": sum(1 for f in fcs if f["event_id"] not in results),
        "compared": len(both),
        "brier": avg([g["brier"] for g in both]), "market_brier": avg([g["market_brier"] for g in both]),
        "closer_win": sum(1 for g in both if g["brier"] < g["market_brier"]),
        "margin_error": avg([g["margin_error"] for g in mm]), "market_margin_error": avg([g["market_margin_error"] for g in mm]),
        "closer_margin": sum(1 for g in mm if g["margin_error"] < g["market_margin_error"]), "margin_games": len(mm),
        "total_error": avg([g["total_error"] for g in mt]), "market_total_error": avg([g["market_total_error"] for g in mt]),
        "closer_total": sum(1 for g in mt if g["total_error"] < g["market_total_error"]), "total_games": len(mt),
        "inconsistent": sum(1 for f in fcs if not f.get("consistent")),
        "recent": [public(f, results.get(f["event_id"])) for f in sorted(fcs, key=lambda f: f["commence_time"], reverse=True)[:12]],
    }


def public(fc: dict, result: dict | None = None) -> dict:
    """What the app shows of one forecast."""
    g = grade(fc, result) if result else None
    mk = fc.get("market") or {}
    return {"event_id": fc["event_id"], "sport": fc["sport"], "home_team": fc["home_team"], "away_team": fc["away_team"],
            "commence_time": fc["commence_time"], "forecast_at": fc["forecast_at"], "seq": fc.get("seq"),
            "hash": (fc.get("hash") or "")[:12], "home_win_prob": fc["home_win_prob"], "home_margin": fc["home_margin"],
            "total_points": fc["total_points"], "confidence": fc.get("confidence"), "consistent": fc.get("consistent"),
            "problems": fc.get("problems") or [], "market": {k: mk.get(k) for k in ("home_win_prob", "home_margin", "total_points",
                                                                                     "spread_line", "total_line")},
            "reasons": fc.get("reasons") or [], "facts": fc.get("facts") or [],
            "news": {"text": (fc.get("news") or {}).get("text") or "", "sources": (fc.get("news") or {}).get("sources") or [],
                     "search_html": (fc.get("news") or {}).get("search_html") or ""},
            "result": g}
