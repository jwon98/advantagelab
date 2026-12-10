"""The stats snapshot on the front of a feed card: how this exact bet would have done in recent games.

Code only, from data we hold (no model call, nothing invented), and always measured against the card's own line:

  player prop   the player's last 10 games of this stat against the line (a bar each), how many cleared it, the
                season and last-5 averages, games against tonight's opponent, and the full season log for the back.
                Logs come from playerlogs.py (Kalshi results for NBA, nflverse for NFL).
  spread        the team's margins in its last 10 games against this spread, its record and home or road record,
                and the opponent's form.
  moneyline     the same with the line at 0: wins and losses by margin.
  total         both teams' last 10 games: how often the combined score went over this total, and the average.

Each kind also carries the whole season's games (newest first, with the final score) for the back of the card.

`headline` is one sentence picked by fixed rules: a run of 4+ in a row if there is one, else "N of the last 10".
Past games are context, not a prediction: the card says so.
"""

from __future__ import annotations

import math
import threading
import time
from statistics import mean, median, pstdev
from zoneinfo import ZoneInfo

from advantagelab import playerlogs, stats
from advantagelab.kalshi_venue import TEAMS as KALSHI_TEAMS
from advantagelab.candidates import PROP_STATS, is_prop
from advantagelab.timeutil import parse

ET = ZoneInfo("America/New_York")
LAST = 10
MIN_GAMES = 3
STREAK = 4

_lock = threading.Lock()
_rows_cache: dict = {}


def short(team: str | None) -> str:
    """'Boston Celtics' → 'Celtics', 'Portland Trail Blazers' → 'Trail Blazers'."""
    if not team:
        return ""
    two = {"Trail Blazers", "Red Sox", "White Sox", "Blue Jays", "Maple Leafs", "Golden Knights"}
    parts = team.split()
    return " ".join(parts[-2:]) if " ".join(parts[-2:]) in two else parts[-1]


_CODES = {sport: {name: code for code, name in teams.items()} for sport, teams in KALSHI_TEAMS.items()}


def code(sport: str, team: str | None) -> str:
    """'Boston Celtics' → 'BOS' (Kalshi's team codes), for chart labels. Falls back to the short name."""
    return _CODES.get(sport, {}).get(team or "", short(team)[:3].upper())


def prop_phrase(c: dict, line: float, side: str, stat: str) -> str:
    """The bet in the card's own words: Kalshi's "10+ points" / "under 10 points", a sportsbook's "Over 22.5 points"."""
    if c.get("venue") == "kalshi" and line % 1:
        n = math.ceil(line)
        return f"{n}+ {stat}" if side == "Over" else f"Under {n} {stat}"
    return f"{side} {_fmt(line)} {stat}"


SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"}


def surname(name: str | None) -> str:
    """A player's last name for a sentence: "Embiid", and "Jackson" for "Jaren Jackson Jr."."""
    parts = (name or "").split()
    while len(parts) > 1 and parts[-1].lower() in SUFFIXES:
        parts.pop()
    return parts[-1] if parts else ""


def player_head(who: str, phrase: str, tail: str) -> str:
    """ "Embiid has had 10+ rebounds in 4 of the last 10 games"."""
    p = phrase[:1].lower() + phrase[1:] if phrase[:5] in ("Over ", "Under") else phrase
    return f"{who} has had {p} {tail}" if who else f"{phrase} {tail}"


def possessive(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _avg(xs: list[float]) -> float | None:
    return round(mean(xs), 1) if xs else None


def _fmt(x: float) -> str:
    return f"{x:g}"


def _outcome(v: float, line: float, side: str, floor: bool = False) -> bool | None:
    """Over or Under `line`: True cleared, False missed, None landed exactly on it (a push) or can't be told.

    `floor`: `v` is only a floor (the player cleared every Kalshi line, so he had v or more). Then the result is
    known only when the floor is already past the line."""
    if floor:
        if v > line:
            return side == "Over"
        return None
    if v == line:
        return None
    return (v > line) if side == "Over" else (v < line)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def player_note(games: list[dict], line: float) -> str:
    """What the count in a player sentence leaves out, so the sentence accounts for every bar in the chart:
    " (exactly 4 in 4 of them)", " (1 game not known)". Empty when every game cleared or missed."""
    pushes = sum(1 for g in games if g["hit"] is None and not g.get("floor"))
    unknown = sum(1 for g in games if g["hit"] is None and g.get("floor"))
    parts = ([f"exactly {_fmt(line)} in {pushes} of them"] if pushes else []) + \
            ([f"{_plural(unknown, 'game')} not known"] if unknown else [])
    return f" ({', '.join(parts)})" if parts else ""


def margin_note(hits: list[bool | None], market: str, point: float) -> str:
    """The games a spread or moneyline sentence's count leaves out: a tie, or a margin exactly on the spread."""
    pushes = sum(1 for h in hits if h is None)
    if not pushes:
        return ""
    if market == "h2h":
        return f" ({_plural(pushes, 'tie')})"
    return f" ({'won' if point < 0 else 'lost'} by exactly {_fmt(abs(point))} in {pushes})"


def _streak(hits: list[bool | None]) -> int:
    """How many in a row cleared, counting back from the newest game."""
    n = 0
    for h in hits:
        if h is not True:
            break
        n += 1
    return n


# --- teams ------------------------------------------------------------------------------------------------------

def _season_rows(sport: str, day: str) -> dict[str, list[dict]]:
    """Each team's regular-season games this season before `day`, newest first. Cached per sport and day."""
    key = (sport, day)
    with _lock:
        hit = _rows_cache.get(key)
        if hit and time.monotonic() - hit[0] < 600:
            return hit[1]
    from datetime import date

    season = stats.current_season(sport, date.fromisoformat(day))
    games = (stats.load_doc(sport) or {}).get("games", [])
    by_team: dict[str, list[dict]] = {}
    for r in stats.team_rows([g for g in games if g.get("season") == season]):
        if not r["playoff"] and r["game_date"] < day:
            by_team.setdefault(r["team"], []).append(r)
    for lst in by_team.values():
        lst.sort(key=lambda r: r["game_date"], reverse=True)
    with _lock:
        _rows_cache[key] = (time.monotonic(), by_team)
    return by_team


def _record(rows: list[dict]) -> str:
    w = sum(1 for r in rows if r["won"] == 1)
    lo = sum(1 for r in rows if r["won"] == 0)
    t = sum(1 for r in rows if r["won"] is None)
    return f"{w}–{lo}" + (f"–{t}" if t else "")


def _team_line(rows: list[dict], team: str, home: bool) -> dict:
    venue = [r for r in rows if r["is_home"] == home and not r["neutral"]]
    return {"team": team, "short": short(team), "games": len(rows), "record": _record(rows),
            "venue_record": _record(venue), "venue": "at home" if home else "on the road",
            "form": ["W" if r["won"] == 1 else "L" if r["won"] == 0 else "T" for r in rows[:5]],
            "avg_margin": _avg([r["margin"] for r in rows])}


def _bar(r: dict, value: float, hit: bool | None) -> dict:
    return {"date": r["game_date"], "opp": short(r["opponent"]), "code": code(r["sport"], r["opponent"]),
            "home": r["is_home"], "value": value, "hit": hit}


def _game(r: dict, value: float, hit: bool | None) -> dict:
    """One past game for the back's chart and game log: the bar plus the final score."""
    return {**_bar(r, value, hit), "pf": r["points_for"], "pa": r["points_against"]}


def team_snapshot(c: dict, by_team: dict[str, list[dict]]) -> dict | None:
    home, away, market = c["home_team"], c["away_team"], c["market"]
    hr, ar = by_team.get(home, []), by_team.get(away, [])
    if len(hr) < MIN_GAMES and len(ar) < MIN_GAMES:
        return None
    teams = [_team_line(ar, away, False), _team_line(hr, home, True)]
    out = {"kind": "teams", "market": market, "teams": teams}
    if market in ("h2h", "spreads"):
        side = c["side"]
        rows = hr if side == home else ar if side == away else []
        if len(rows) < MIN_GAMES:
            return None
        line = 0.0 if market == "h2h" else float(c["point"])
        # Covers this spread when margin + line > 0. For a moneyline (line 0) that's a win.
        hits = [None if r["margin"] + line == 0 else r["margin"] + line > 0 for r in rows]
        last = rows[:LAST]
        n_hit = sum(1 for h in hits[:LAST] if h)
        season_hit = sum(1 for h in hits if h)
        run = _streak(hits)
        name = short(side)
        note = margin_note(hits[:LAST], market, line)
        if market == "h2h":
            head = (f"{name} have won {run} in a row" if run >= STREAK
                    else f"{name} have won {n_hit} of their last {len(last)}{note}")
        else:
            sp = _fmt(line) if line < 0 else f"+{_fmt(line)}"
            head = (f"{name} have covered {sp} in {run} straight" if run >= STREAK
                    else f"{name} have covered {sp} in {n_hit} of their last {len(last)}{note}")
        out.update({
            "focus": 1 if side == home else 0, "headline": head, "chart": "margin", "line": -line,
            "bars": [_bar(r, r["margin"], h) for r, h in zip(reversed(last), reversed(hits[:LAST]))],
            "hits": n_hit, "n_last": len(last), "season_hits": season_hit, "n_season": len(rows), "streak": run,
            "games": [_game(r, r["margin"], h) for r, h in zip(rows, hits)],          # the season, newest first
        })
        return out
    if market == "totals":
        line, side = float(c["point"]), c["side"]
        per = []
        for t, rows in ((away, ar), (home, hr)):
            last = rows[:LAST]
            every = [_outcome(r["total_points"], line, side) for r in rows]
            res = every[:LAST]
            per.append({"team": t, "short": short(t), "n": len(last), "hits": sum(1 for h in res if h),
                        "pushes": sum(1 for h in res if h is None),
                        "strip": [h for h in reversed(res)], "avg_total": _avg([r["total_points"] for r in last]),
                        "season_hits": sum(1 for h in every if h), "n_season": len(rows),
                        "season_avg": _avg([r["total_points"] for r in rows]),
                        "games": [_game(r, r["total_points"], h) for r, h in zip(rows, every)]})
        if sum(p["n"] for p in per) < MIN_GAMES:
            return None
        word = "over" if side == "Over" else "under"
        a, h = per
        exact = lambda p: f" (exactly {_fmt(line)} in {p['pushes']})" if p["pushes"] else ""  # noqa: E731
        head = (f"{side} {_fmt(line)} has hit in {a['hits']} of the {possessive(a['short'])} last {a['n']}{exact(a)} and "
                f"{h['hits']} of the {possessive(h['short'])} last {h['n']}{exact(h)}")
        out.update({"headline": head, "chart": "totals", "line": line, "side": side, "word": word, "totals": per})
        return out
    return None


# --- players ------------------------------------------------------------------------------------------------------

def player_snapshot(c: dict, doc: dict | None, day: str) -> dict | None:
    games = playerlogs.games_for(doc, c["sport"], c["market"], c.get("player"), before=day)
    if len(games) < MIN_GAMES or c.get("point") is None or c.get("side") not in ("Over", "Under"):
        return None
    line, side = float(c["point"]), c["side"]
    stat = PROP_STATS.get(c["market"], "")
    team = games[0]["team"]
    opp = c["away_team"] if team == c["home_team"] else c["home_team"] if team == c["away_team"] else None
    hits = [_outcome(g["value"], line, side, bool(g.get("floor"))) for g in games]
    last = games[:LAST]
    n_hit = sum(1 for h in hits[:LAST] if h)
    run = _streak(hits)
    values = [g["value"] for g in games]
    vs = [g for g in games if opp and g["opponent"] == opp]
    who = c["player"]
    phrase = prop_phrase(c, line, side, stat)
    note = player_note([{**g, "hit": h} for g, h in zip(last, hits)], line)
    head = player_head(surname(who), phrase, f"in {run} straight games" if run >= STREAK
                       else f"in {n_hit} of the last {len(last)} games{note}")
    home_v = [g["value"] for g in games if g["home"]]
    road_v = [g["value"] for g in games if not g["home"]]
    return {
        "kind": "player", "market": c["market"], "stat": stat, "player": who, "team": team, "line": line, "side": side,
        "headline": head, "phrase": phrase, "who": surname(who), "chart": "player", "streak": run, "hits": n_hit, "n_last": len(last),
        "season_hits": sum(1 for h in hits if h), "n_season": len(games),
        "bars": [{"date": g["date"], "opp": short(g["opponent"]), "code": code(c["sport"], g["opponent"]), "home": g["home"],
                  "value": g["value"], "floor": g.get("floor", False), "hit": h}
                 for g, h in zip(reversed(last), reversed(hits[:LAST]))],
        "season_avg": _avg(values), "last5_avg": _avg(values[:5]), "median": round(median(values), 1),
        "high": max(values), "low": min(values), "sd": round(pstdev(values), 1) if len(values) > 1 else None,
        "home_avg": _avg(home_v), "road_avg": _avg(road_v), "n_home": len(home_v), "n_road": len(road_v),
        "opponent": opp, "opp_short": short(opp),
        "vs": {"n": len(vs), "avg": _avg([g["value"] for g in vs]),
               "hits": sum(1 for g in vs if _outcome(g["value"], line, side, bool(g.get("floor"))))},
        "games": [{"date": g["date"], "opp": short(g["opponent"]), "code": code(c["sport"], g["opponent"]), "home": g["home"],
                   "value": g["value"], "floor": g.get("floor", False), "hit": h} for g, h in zip(games, hits)],
        "source": "nflverse weekly player stats" if c["sport"] == "americanfootball_nfl"
        else "Kalshi's settled player markets (each player's final stat. 40+ means he cleared every Kalshi line, so only the floor is known)",
    }


def for_card(c: dict, doc: dict | None = None) -> dict | None:
    day = parse(c["commence_time"]).astimezone(ET).date().isoformat()
    try:
        if is_prop(c.get("market")):
            return player_snapshot(c, doc, day)
        if c.get("market") in ("h2h", "spreads", "totals") and c.get("home_team"):
            return team_snapshot(c, _season_rows(c["sport"], day))
    except Exception:  # noqa: BLE001  (a card without a snapshot still works)
        return None
    return None


def attach(cards: list[dict]) -> None:
    """Add `snapshot` to each card (None when there isn't enough history)."""
    doc = playerlogs.load() if any(is_prop(c.get("market")) for c in cards) else None
    for c in cards:
        c["snapshot"] = for_card(c, doc)


def clear_cache() -> None:
    with _lock:
        _rows_cache.clear()
