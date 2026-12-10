"""A frozen database for the Ask eval: the same rows every run, so scores compare across prompt versions.

Game results (team_games) are a frozen copy of real public data (evals/data/team_games_2025_2026.json).
The ledger picks, grades, baseline bets, logic sweep, mock bets, swipes and the players in player_games are
SYNTHETIC (the players are made up, with made-up names, on the frozen real game results), made from a
fixed random seed with real team names. They are only for checking that questions become the right SQL.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from advantagelab import oddsmath, participation, stats
from advantagelab.candidates import bet_key, describe_bet
from advantagelab.ledger import Ledger, MemoryBackend
from advantagelab.timeutil import iso

HERE = Path(__file__).parent
GAMES_FILE = HERE / "data" / "team_games_2025_2026.json"
USER = "eval-user@example.edu"
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
NBA = ["Miami Heat", "Boston Celtics", "New York Knicks", "Denver Nuggets", "Phoenix Suns", "Atlanta Hawks",
       "Dallas Mavericks", "Chicago Bulls"]
NFL = ["Kansas City Chiefs", "Buffalo Bills", "Detroit Lions", "Philadelphia Eagles"]


def _games(rng):
    out = []
    for k in range(16):
        sport, teams = ("basketball_nba", NBA) if k < 12 else ("americanfootball_nfl", NFL)
        home, away = rng.sample(teams, 2)
        start = datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc) + timedelta(days=k % 5, hours=k % 3)
        out.append({"event_id": f"g{k:02d}", "sport": sport, "home_team": home, "away_team": away,
                    "commence_time": iso(start)})
    return out


def _price(rng):
    return round(rng.uniform(1.55, 2.6), 2)


# Made-up players for player_games (Ask's "how did X do without Y" questions). Fictional names, one with accents
# so the eval checks the accent-free matching. Which games each one missed is fixed by game number.
FAKE_PLAYERS = [
    ("basketball_nba", "Boston Celtics", "Tomás Ríos", {3: "dnp", 7: "dnp", 8: "gone", 9: "gone", 15: "dnp"}),
    ("basketball_nba", "Miami Heat", "Marcus Vale", {5: "dnp"}),
    ("americanfootball_nfl", "Kansas City Chiefs", "Dane Whitlock", {4: "gone", 5: "gone"}),
]


def _players(real_games: list[dict], rng) -> list[dict]:
    """player_games rows for FAKE_PLAYERS, built through the same code as the real table (participation.rows):
    a played game has a stat line (NBA) or snaps (NFL), "dnp" is a confirmed DNP, "gone" has no row at all."""
    team_rows = [r for r in stats.team_rows(real_games) if r["season"] == 2026]
    logs = {"rows": {"basketball_nba": {"player_points": [], "player_rebounds": []}}}
    status = {"dnp": {}, "snaps": []}
    for sport, team, name, missed in FAKE_PLAYERS:
        mine = sorted((r for r in team_rows if r["sport"] == sport and r["team"] == team), key=lambda r: r["game_date"])
        for r in mine:
            kind = missed.get(r["game_no"])
            base = {"sport": sport, "player": name, "team": team, "opponent": r["opponent"], "home": r["is_home"],
                    "date": r["game_date"], "game": f"{r['game_date']}-{team}"}
            if kind == "dnp":
                status["dnp"][f"{base['game']}|{name}"] = base
            elif kind is None and sport == "basketball_nba":
                logs["rows"][sport]["player_points"].append({**base, "value": float(rng.randint(12, 38))})
                logs["rows"][sport]["player_rebounds"].append({**base, "value": float(rng.randint(2, 12))})
            elif kind is None:
                status["snaps"].append({**base, "position": "QB", "offense_snaps": rng.randint(55, 75),
                                        "offense_pct": 1.0, "defense_snaps": 0, "st_snaps": 0})
    return participation.rows(logs, status, team_rows)


def build() -> dict:
    """The data dict ask.AskDB takes: entries, bench, logic, games, bets, swipes."""
    rng = random.Random(20261209)
    games = _games(rng)
    led = Ledger(MemoryBackend())
    scouts = ["market"] * 9 + ["price"] * 5
    for i, scout in enumerate(scouts):
        g = games[i % len(games)]
        market = "spreads" if scout == "market" else rng.choice(["h2h", "spreads"])
        side = rng.choice([g["home_team"], g["away_team"]])
        point = None if market == "h2h" else rng.choice([-6.5, -3.5, 2.5, 4.5])
        d = _price(rng)
        fair = round(min(0.95, 1 / d + rng.uniform(0.02, 0.05)), 4)
        pick = {**g, "scout": scout, "market": market, "side": side, "point": point,
                "bet": describe_bet(market, side, point), "bet_key": bet_key(g["event_id"], market, side, point),
                "venue": "kalshi" if scout == "market" else rng.choice(["fanduel", "draftkings", "betmgm"]),
                "price_decimal": d, "price_american": round(oddsmath.decimal_to_american(d)), "fair_prob": fair,
                "ev_per_100": round(oddsmath.ev_per_100(fair, d), 2), "stake": round(rng.uniform(5, 20), 2)}
        logged = datetime.fromisoformat(g["commence_time"].replace("Z", "+00:00")) - timedelta(hours=3)
        e = led.append_pick(pick, logged)
        if i in (3, 11):                     # two still waiting for a result
            continue
        won = rng.random() < 0.55
        led.append_grade({"pick_seq": e["seq"], "result": "win" if won else "loss", "outcome": int(won),
                          "return_per_100": round(100 * (d - 1), 2) if won else -100.0,
                          "profit": round(pick["stake"] * (d - 1), 2) if won else -pick["stake"],
                          "clv_prob": round(rng.uniform(-0.04, 0.06), 4)}, logged + timedelta(hours=8))

    rows, results = [], {}
    for g in games[:12]:                      # the finished games in the baselines
        hs, as_ = rng.randint(95, 125), rng.randint(95, 125)
        if hs == as_:
            hs += 1
        results[g["event_id"]] = {**g, "home_score": hs, "away_score": as_, "completed": True}
        for market in ("h2h", "spreads"):
            point = None if market == "h2h" else rng.choice([-4.5, -2.5, 3.5])
            p_home = round(rng.uniform(0.3, 0.7), 4)
            for side, fair in ((g["home_team"], p_home), (g["away_team"], round(1 - p_home, 4))):
                pt = None if point is None else (point if side == g["home_team"] else -point)
                margin = (hs - as_) if side == g["home_team"] else (as_ - hs)
                won = margin + (pt or 0) > 0
                d = round(1 / fair * rng.uniform(0.93, 0.98), 2)
                rows.append({**g, "market": market, "side": side, "point": pt, "bet": describe_bet(market, side, pt),
                             "venue": rng.choice(["fanduel", "draftkings"]), "price_decimal": d,
                             "price_american": round(oddsmath.decimal_to_american(d)), "fair_prob": fair,
                             "ev_per_100": round(oddsmath.ev_per_100(fair, d), 2), "result": "win" if won else "loss",
                             "return_per_100": round(100 * (d - 1), 2) if won else -100.0,
                             "clv_prob": round(rng.uniform(-0.03, 0.03), 4)})

    bets, swipes = [], []
    for k, g in enumerate(games[:6]):
        d = _price(rng)
        settled = k < 4
        won = settled and k % 2 == 0
        stake = float([10, 25, 50, 20, 15, 30][k])
        bets.append({"id": f"b{k}", "user": USER, "placed_at": iso(NOW - timedelta(days=5 - k)), "sport": g["sport"],
                     "commence_time": g["commence_time"], "home_team": g["home_team"], "away_team": g["away_team"],
                     "market": "h2h", "bet": describe_bet("h2h", g["home_team"], None), "venue": "fanduel",
                     "price_american": round(oddsmath.decimal_to_american(d)), "stake": stake, "fair_prob": 0.5,
                     "expected_profit": round(stake * (0.5 * d - 1), 2),
                     "status": "settled" if settled else "open", "result": ("win" if won else "loss") if settled else None,
                     "profit": (round(stake * (d - 1), 2) if won else -stake) if settled else None})
    for k, g in enumerate(games[:10]):
        swipes.append({"at": iso(NOW - timedelta(days=4, minutes=-k)), "action": "save" if k % 3 == 0 else "pass",
                       "card": {**g, "kind": "edge" if k < 3 else "best", "market": "h2h", "side": g["home_team"],
                                "point": None, "bet": describe_bet("h2h", g["home_team"], None), "venue": "fanduel",
                                "price_decimal": 1.91, "price_american": -110, "fair_prob": 0.5, "ev_per_100": -4.5}})

    logic = {"since": "2026-12-04T23:00:00Z", "runs": 40, "last_by_source": {"sweep": {
        "at": "2026-12-09T14:30:00Z", "source": "sweep", "markets": 10194, "ladders": 1374,
        "stats": {"ladder": {"pairs": 44694, "crossed": 0, "arbs": 0, "tightest": {"margin": 0.0068, "legs": ["a", "b"]}},
                  "game_spread": {"pairs": 2200, "crossed": 0, "arbs": 0, "tightest": {"margin": 0.0315, "legs": ["a", "b"]}},
                  "pair": {"pairs": 480, "crossed": 3, "arbs": 0, "tightest": {"margin": 0.0042, "legs": ["a", "b"]}}}}},
        "tightest": {"ladder": {"margin": 0.0068, "legs": ["a", "b"]}, "game_spread": {"margin": 0.0315, "legs": ["a", "b"]},
                     "pair": {"margin": 0.0042, "legs": ["a", "b"]}}}
    real_games = json.loads(GAMES_FILE.read_text(encoding="utf-8"))["games"]
    return {"entries": led.entries(), "bench": {"rows": rows, "results": results, "built_at": "fixture"},
            "logic": logic, "games": real_games, "bets": bets, "swipes": swipes,
            "players": _players(real_games, random.Random(20261210))}
