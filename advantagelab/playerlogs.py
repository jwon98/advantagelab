"""Player game logs for the stats on prop cards (free, no Odds API credits).

NBA (points, rebounds, assists): Kalshi's settled player-prop markets. NFL (rushing and receiving yards): nflverse's
weekly player stats file, because Kalshi's NFL markets before December carry no number (only "rushing_yards").

Every settled Kalshi player market carries `expiration_value`, the player's stat when that rung settled. A rung
that settles "no" settles after the game, so its value is the final. A "yes" rung can settle mid-game, so its value
is only a floor. pickem.final_stat reads the final from all of a game's rungs (the same reader PrizePicks entries
are graded with). A season of NBA points is about 20 pages of /markets. Coverage is the players and games Kalshi listed:
on Dec 8, 2026, about 341 NBA games since late October. That's the players with prop lines, which are the ones the
feed shows. nflverse lists every player: a rushing game counts when he had a carry, a receiving game when he had a
target. nflverse updates after each week's games, so the newest NFL week can be missing for a day or two.

Who played (derived/player_status.json, for Ask's player_games table, participation.py): Kalshi settles a player's
markets as "Confirmed DNP" when he sits, so the same settled markets also give the NBA games each listed player
missed. NFL: nflverse's snap counts (every player who was on the field for a snap, each game).

The log is built once with a backfill, then topped up by the collector every LOG_REFRESH_MINUTES with the markets
settled since the last top-up. It feeds the stats snapshot on the front of a prop card and the game log on its back.
Code only, no model call.

  python -m advantagelab.playerlogs            top up (or build) the log and print a summary
  python -m advantagelab.playerlogs --backfill rebuild it from the start of the season
"""

from __future__ import annotations

import argparse
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from advantagelab import config, snapshots
from advantagelab.pickem import final_stat
from advantagelab.kalshi_venue import PROP_SERIES, TEAMS, kalshi_player, parse_event_ticker
from advantagelab.props import match_name

log = logging.getLogger("advantagelab.playerlogs")
REL = "derived/player_logs.json"
STATUS_REL = "derived/player_status.json"
STATUS_VERSION = 1
VERSION = 2          # 2: the final stat from the game's "no" rungs (a "yes" rung's value can be mid-game)
LOG_REFRESH_MINUTES = 60
OVERLAP_SECONDS = 6 * 3600        # re-read a little before the last top-up, in case of late settlements
BACKFILL_FROM = {"basketball_nba": datetime(2026, 10, 15, tzinfo=timezone.utc),
                 "americanfootball_nfl": datetime(2026, 8, 25, tzinfo=timezone.utc)}
SERIES = {"basketball_nba": ["KXNBAPTS", "KXNBAREB", "KXNBAAST"]}
NFL_STATS = {"player_rush_yds": ("rushing_yards", "carries"), "player_reception_yds": ("receiving_yards", "targets")}
MAX_PAGES = 60

_lock = threading.Lock()
_cache: dict = {}


def _player_team(ticker: str, codes: tuple[str, str]) -> str | None:
    """KXNBAPTS-26DEC08BOSATL-BOSDWHITE9-10 → 'BOS': the game's team code the player segment starts with."""
    parts = (ticker or "").split("-")
    if len(parts) < 3:
        return None
    hits = [c for c in codes if parts[2].startswith(c)]
    return max(hits, key=len) if hits else None


def reduce(markets: list[dict], sport: str, series: str) -> list[dict]:
    """One row per player and game: who, which team, against whom, home or away, the ET date, and the final stat.
    The final comes from all of the player's rungs in that game (pickem.final_stat). A player who cleared every
    rung has only a floor (the big nights): it's kept with `floor: True`, shown as "40+", because leaving those
    games out would pull every average down further than counting them at the floor."""
    market = PROP_SERIES[series]
    names = TEAMS.get(sport, {})
    rungs: dict[tuple, list[dict]] = {}
    for m in markets:
        player = kalshi_player(m)
        if player and parse_event_ticker(m.get("event_ticker", ""), sport):
            rungs.setdefault((m["event_ticker"].split("-", 1)[1], player), []).append(m)
    out = []
    for key, ms in rungs.items():
        kind, v = final_stat(ms)
        if kind not in ("value", "at_least"):
            continue
        day, (away, home) = parse_event_ticker(ms[0]["event_ticker"], sport)
        team = _player_team(ms[0].get("ticker", ""), (away, home))
        if team is None:
            continue
        out.append({"sport": sport, "market": market, "player": key[1], "team": names.get(team, team),
                    "opponent": names.get(home if team == away else away), "home": team == home,
                    "date": day.isoformat(), "game": key[0], "value": v, **({"floor": True} if kind == "at_least" else {})})
    return out


def dnp_rows(markets: list[dict], sport: str) -> list[dict]:
    """One row per player and game where Kalshi settled the player's markets as "Confirmed DNP"."""
    names = TEAMS.get(sport, {})
    rungs: dict[tuple, list[dict]] = {}
    for m in markets:
        player = kalshi_player(m)
        if player and parse_event_ticker(m.get("event_ticker", ""), sport):
            rungs.setdefault((m["event_ticker"].split("-", 1)[1], player), []).append(m)
    out = []
    for (game, player), ms in rungs.items():
        if final_stat(ms)[0] != "dnp":
            continue
        day, (away, home) = parse_event_ticker(ms[0]["event_ticker"], sport)
        team = _player_team(ms[0].get("ticker", ""), (away, home))
        if team is None:
            continue
        out.append({"sport": sport, "player": player, "team": names.get(team, team),
                    "opponent": names.get(home if team == away else away), "home": team == home,
                    "date": day.isoformat(), "game": game})
    return out


def snap_rows(text: str, games: list[dict]) -> list[dict]:
    """nflverse snap counts → one row per player and game he was on the field for, dated from the results table."""
    import csv
    import io

    from advantagelab.sources.nflverse import TEAMS as NFL_CODES

    by_id = {g["game_id"]: g for g in games if g.get("game_id")}
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        g = by_id.get(r.get("game_id"))
        team = NFL_CODES.get(r.get("team", ""))
        if not g or not team or not r.get("player") or r.get("game_type") not in ("REG", "WC", "DIV", "CON", "SB", "POST"):
            continue

        def num(col: str) -> float:
            try:
                return float(r.get(col) or 0)
            except ValueError:
                return 0.0

        home = g["home_team"] == team
        out.append({"sport": "americanfootball_nfl", "player": r["player"], "team": team,
                    "opponent": g["away_team"] if home else g["home_team"], "home": home, "date": g["game_date"],
                    "game": g["game_id"], "position": r.get("position") or None,
                    "offense_snaps": int(num("offense_snaps")), "offense_pct": round(num("offense_pct"), 3),
                    "defense_snaps": int(num("defense_snaps")), "st_snaps": int(num("st_snaps"))})
    return out


def _key(r: dict) -> str:
    return f"{r['market']}|{r['game']}|{r['player']}"


def refresh(now: datetime, client=None, backfill: bool = False, doc: dict | None = None) -> dict:
    """Top up the log with markets settled since the last top-up (or everything since BACKFILL_FROM)."""
    from advantagelab.sources.kalshi import Kalshi

    client = client or Kalshi()
    if doc is None and not backfill:
        doc = snapshots.load_json(REL)
    if not doc or backfill or doc.get("version") != VERSION:
        doc = {"version": VERSION, "rows": {}, "since": {}}
    status = None if backfill else snapshots.load_json(STATUS_REL)
    if not status or status.get("version") != STATUS_VERSION:
        status = {"version": STATUS_VERSION, "dnp": {}, "snaps": [], "since": {}}
    rows = {_key(r): r for r in _all_rows(doc)}
    added, errors = 0, {}
    try:
        from advantagelab import stats
        from advantagelab.sources import nflverse

        games = (stats.load_doc("americanfootball_nfl") or {}).get("games", [])
        try:
            snaps = snap_rows(nflverse.fetch_csv(config.NFLVERSE_SNAPS_URL), games)
            if snaps:
                status["snaps"] = snaps
        except Exception as exc:  # noqa: BLE001
            errors["snaps"] = exc.__class__.__name__
        fresh = nfl_rows(nflverse.fetch_csv(config.NFLVERSE_PLAYER_WEEK_URL), games)
        if fresh:
            rows = {k: r for k, r in rows.items() if r["sport"] != "americanfootball_nfl"}
            for r in fresh:
                rows[_key(r)] = r
            added += len(fresh)
    except Exception as exc:  # noqa: BLE001
        errors["nflverse"] = exc.__class__.__name__
    for sport, series_list in SERIES.items():
        for series in series_list:
            first = int(BACKFILL_FROM[sport].timestamp())
            starts = [first if doc["since"].get(series) is None else doc["since"][series] - OVERLAP_SECONDS,
                      first if status["since"].get(series) is None else status["since"][series] - OVERLAP_SECONDS]
            start = min(starts)            # the status file may need its own backfill (it started on Dec 10)
            markets = client._paged("/markets", {"series_ticker": series, "status": "settled", "limit": 1000,
                                                 "min_settled_ts": start}, "markets", max_pages=MAX_PAGES)
            for r in reduce(markets, sport, series):
                k = _key(r)
                added += k not in rows
                rows[k] = r
            for r in dnp_rows(markets, sport):
                status["dnp"][f"{r['game']}|{r['player']}"] = r
            doc["since"][series] = int(now.timestamp())
            status["since"][series] = int(now.timestamp())
    doc["rows"] = {}
    for r in rows.values():
        doc["rows"].setdefault(r["sport"], {}).setdefault(r["market"], []).append(r)
    for markets in doc["rows"].values():
        for lst in markets.values():
            lst.sort(key=lambda r: (r["date"], r["player"]))
    doc["updated_at"] = now.isoformat()
    doc["counts"] = {s: {m: len(v) for m, v in ms.items()} for s, ms in doc["rows"].items()}
    snapshots.save_json(REL, doc)
    status["updated_at"] = now.isoformat()
    status["counts"] = {"dnp": len(status["dnp"]), "snaps": len(status["snaps"])}
    snapshots.save_json(STATUS_REL, status)
    clear_cache()
    return {"added": added, "counts": doc["counts"], "status": status["counts"], **({"errors": errors} if errors else {})}


def nfl_rows(text: str, games: list[dict]) -> list[dict]:
    """nflverse weekly player stats → the same rows as Kalshi's, dated and placed home or away from the results
    table (game_id). Games the results table doesn't have yet are skipped."""
    import csv
    import io

    from advantagelab.sources.nflverse import TEAMS as NFL_CODES

    by_id = {g["game_id"]: g for g in games if g.get("game_id")}
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        g = by_id.get(r.get("game_id"))
        team = NFL_CODES.get(r.get("team", ""))
        name = r.get("player_display_name") or r.get("player_name")
        if not g or not team or not name or r.get("season_type") not in ("REG", "POST"):
            continue
        for market, (col, volume) in NFL_STATS.items():
            try:
                v, n = float(r.get(col) or "nan"), float(r.get(volume) or 0)
            except ValueError:
                continue
            if n <= 0 or v != v:
                continue
            home = g["home_team"] == team
            out.append({"sport": "americanfootball_nfl", "market": market, "player": name, "team": team,
                        "opponent": g["away_team"] if home else g["home_team"], "home": home,
                        "date": g["game_date"], "game": g["game_id"], "value": v})
    return out


def _all_rows(doc: dict) -> list[dict]:
    return [r for ms in (doc.get("rows") or {}).values() for lst in ms.values() for r in lst]


def refresh_safely(state: dict, now: datetime) -> dict | None:
    """The collector's hourly top-up. Never fatal: cards just show no game log."""
    if config.PLAYER_LOGS != "on":
        return None
    at = (state.get("player_logs") or {}).get("at")
    if at and now - datetime.fromisoformat(at) < timedelta(minutes=LOG_REFRESH_MINUTES):
        return None
    try:
        t0 = time.monotonic()
        out = refresh(now)
        state["player_logs"] = {"at": now.isoformat(), "added": out["added"]}
        return {**out, "seconds": round(time.monotonic() - t0, 1)}
    except Exception as exc:  # noqa: BLE001
        log.warning("Player logs not refreshed: %s", exc.__class__.__name__)
        return {"error": exc.__class__.__name__}


# --- reading ------------------------------------------------------------------------------------------------

def load(max_age: float = 600) -> dict | None:
    """The log, read at most every `max_age` seconds, with a name index per sport and market."""
    with _lock:
        hit = _cache.get("doc")
        if hit and time.monotonic() - hit[0] < max_age:
            return hit[1]
    try:
        doc = snapshots.load_json(REL)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read player logs: %s", exc.__class__.__name__)
        doc = None
    if doc:
        doc["index"] = {}
        for sport, ms in (doc.get("rows") or {}).items():
            for market, lst in ms.items():
                idx: dict[str, list[dict]] = {}
                for r in lst:
                    idx.setdefault(r["player"], []).append(r)
                doc["index"][(sport, market)] = idx
    with _lock:
        _cache["doc"] = (time.monotonic(), doc)
    return doc


def load_status(max_age: float = 600) -> dict | None:
    """Who played: Kalshi's confirmed DNPs (NBA) and nflverse snap counts (NFL). Read only by Ask."""
    with _lock:
        hit = _cache.get("status")
        if hit and time.monotonic() - hit[0] < max_age:
            return hit[1]
    try:
        doc = snapshots.load_json(STATUS_REL)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read player status: %s", exc.__class__.__name__)
        doc = None
    with _lock:
        _cache["status"] = (time.monotonic(), doc)
    return doc


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def games_for(doc: dict | None, sport: str, market: str, player: str, before: str | None = None) -> list[dict]:
    """One player's games for this stat, newest first, before the ET date `before` (YYYY-MM-DD) if given. The name
    is matched like the props scout matches Kalshi names (accents, suffixes, 'Cam' vs 'Cameron')."""
    if not doc or not player:
        return []
    idx = (doc.get("index") or {}).get((sport, market)) or {}
    name = player if player in idx else match_name(player, set(idx))
    if name is None:
        return []
    rows = [r for r in idx[name] if before is None or r["date"] < before]
    return sorted(rows, key=lambda r: r["date"], reverse=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backfill", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    out = refresh(datetime.now(timezone.utc), backfill=args.backfill)
    print(out)
    doc = load(0)
    some = next(iter((doc.get("index") or {}).values()), {}) if doc else {}
    print(f"{sum(len(v) for v in some.values())} rows for {len(some)} players in the first table")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
