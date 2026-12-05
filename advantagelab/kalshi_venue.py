"""Kalshi as one more venue next to the sportsbooks.

Kalshi lists each game three ways (checked against live data, Dec 4, 2026):
  KXNBAGAME-26DEC04PHIATL-PHI   "Philadelphia wins"                    YES / NO
  KXNBASPREAD-26DEC04PHIATL-ATL2  "Atlanta wins by over 1.5 points"    strike_type greater, floor_strike 1.5
  KXNBATOTAL-26DEC04PHIATL-201  "Over 200.5 points"                    strike_type greater, floor_strike 200.5
The event code is <ET date><away code><home code>. Games are matched to The Odds API by Eastern date and
the PAIR of teams (order isn't trusted), using the code tables below.

Each contract becomes a sportsbook-style row (book "kalshi") the Price Scout understands:
  winner  "T wins" YES  = T moneyline.   "T wins" NO = the other team's moneyline.
  spread  "T wins by over X" YES = T -X. NO = the other team +X.
  total   "Over X" YES = Over X.          NO = Under X.
Buying NO is the same trade as selling YES, so NO's size on offer is the YES bid size.
The price is what a taker pays: the ask, with Kalshi's fee included (per 100 contracts, rounded up to
the cent), turned into decimal odds. The row keeps the exact contract so a card can say what to buy.

Player props (prop_rows): "Chase Brown: 10+ receiving yards" has strike_type greater and floor_strike 9.5,
so YES = Over 9.5 and NO = Under 9.5. The player is matched by name to the sportsbooks' player for the same
game (advantagelab/props.py), so both venues share one bet key.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from advantagelab import config, oddsmath, props
from advantagelab.candidates import is_prop
from advantagelab.timeutil import parse

log = logging.getLogger("advantagelab.kalshi_venue")
ET = ZoneInfo("America/New_York")
VENUE = "kalshi"
FEE_CONTRACTS = 100        # fee rounding is computed for a 100-contract order
MIN_PRICE, MAX_PRICE = 0.02, 0.98

NBA = {
    "ATL": "Atlanta Hawks", "BKN": "Brooklyn Nets", "BOS": "Boston Celtics", "CHA": "Charlotte Hornets",
    "CHI": "Chicago Bulls", "CLE": "Cleveland Cavaliers", "DAL": "Dallas Mavericks", "DEN": "Denver Nuggets",
    "DET": "Detroit Pistons", "GSW": "Golden State Warriors", "HOU": "Houston Rockets", "IND": "Indiana Pacers",
    "LAC": "Los Angeles Clippers", "LAL": "Los Angeles Lakers", "MEM": "Memphis Grizzlies", "MIA": "Miami Heat",
    "MIL": "Milwaukee Bucks", "MIN": "Minnesota Timberwolves", "NOP": "New Orleans Pelicans",
    "NYK": "New York Knicks", "OKC": "Oklahoma City Thunder", "ORL": "Orlando Magic",
    "PHI": "Philadelphia 76ers", "PHX": "Phoenix Suns", "POR": "Portland Trail Blazers",
    "SAC": "Sacramento Kings", "SAS": "San Antonio Spurs", "TOR": "Toronto Raptors", "UTA": "Utah Jazz",
    "WAS": "Washington Wizards",
}
NFL = {
    "ARI": "Arizona Cardinals", "ATL": "Atlanta Falcons", "BAL": "Baltimore Ravens", "BUF": "Buffalo Bills",
    "CAR": "Carolina Panthers", "CHI": "Chicago Bears", "CIN": "Cincinnati Bengals", "CLE": "Cleveland Browns",
    "DAL": "Dallas Cowboys", "DEN": "Denver Broncos", "DET": "Detroit Lions", "GB": "Green Bay Packers",
    "HOU": "Houston Texans", "IND": "Indianapolis Colts", "JAC": "Jacksonville Jaguars",
    "KC": "Kansas City Chiefs", "LAC": "Los Angeles Chargers", "LAR": "Los Angeles Rams",
    "LV": "Las Vegas Raiders", "MIA": "Miami Dolphins", "MIN": "Minnesota Vikings",
    "NE": "New England Patriots", "NO": "New Orleans Saints", "NYG": "New York Giants", "NYJ": "New York Jets",
    "PHI": "Philadelphia Eagles", "PIT": "Pittsburgh Steelers", "SEA": "Seattle Seahawks",
    "SF": "San Francisco 49ers", "TB": "Tampa Bay Buccaneers", "TEN": "Tennessee Titans",
    "WAS": "Washington Commanders",
}
TEAMS = {"basketball_nba": NBA, "americanfootball_nfl": NFL}
MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}
_EVENT = re.compile(r"^(?P<series>[A-Z]+)-(?P<yy>\d{2})(?P<mon>[A-Z]{3})(?P<dd>\d{2})(?P<teams>[A-Z]+)$")


def parse_event_ticker(ticker: str, sport: str) -> tuple[date, tuple[str, str]] | None:
    """KXNBAGAME-26DEC04PHIATL → (2026-12-04, ("PHI", "ATL")). None if it can't be read unambiguously."""
    m = _EVENT.match(ticker or "")
    if not m or m["mon"] not in MONTHS:
        return None
    teams = TEAMS.get(sport, {})
    s = m["teams"]
    splits = [(s[:i], s[i:]) for i in range(2, len(s) - 1) if s[:i] in teams and s[i:] in teams]
    if len(splits) != 1:
        return None
    return date(2000 + int(m["yy"]), MONTHS[m["mon"]], int(m["dd"])), splits[0]


def et_date(iso_time: str) -> date:
    return parse(iso_time).astimezone(ET).date()


def match_games(odds_rows: list[dict], kalshi_rows: list[dict], sport: str) -> dict[str, dict]:
    """Kalshi event code (e.g. "26DEC04PHIATL") → the Odds API game {event_id, home_team, away_team, commence_time}."""
    games = {}
    for r in odds_rows:
        if r.get("sport") == sport and r.get("event_id"):
            games[r["event_id"]] = {k: r[k] for k in ("event_id", "home_team", "away_team", "commence_time")}
    by_key = defaultdict(list)
    for g in games.values():
        by_key[(et_date(g["commence_time"]), frozenset((g["home_team"], g["away_team"])))].append(g)
    out, teams = {}, TEAMS.get(sport, {})
    for ticker in {r.get("event_ticker") for r in kalshi_rows if r.get("sport") == sport}:
        parsed = parse_event_ticker(ticker, sport)
        if not parsed:
            continue
        day, (a, b) = parsed
        found = by_key.get((day, frozenset((teams[a], teams[b]))), [])
        if len(found) == 1:
            out[ticker.split("-", 1)[1]] = found[0]
    return out


def _price_row(game: dict, market: str, side: str, point: float | None, ask: float | None, size, ts: str,
               ticker: str, contract: str, bid: float | None) -> dict | None:
    if ask is None or not MIN_PRICE <= ask <= MAX_PRICE:
        return None
    dec = oddsmath.kalshi_effective_decimal(ask, FEE_CONTRACTS)
    fee = oddsmath.kalshi_fee(FEE_CONTRACTS, ask)
    maker = round(bid + 0.01, 2) if bid is not None and bid + 0.01 < ask else None
    return {
        "ts": ts, "source": "kalshi", "pull": "kalshi", "sport": None, "event_id": game["event_id"],
        "commence_time": game["commence_time"], "home_team": game["home_team"], "away_team": game["away_team"],
        "book": VENUE, "book_last_update": ts, "market": market, "market_last_update": ts,
        "side": side, "point": point, "price_decimal": dec, "price_american": round(oddsmath.decimal_to_american(dec)),
        "liquidity": size,
        "venue_ref": {"ticker": ticker, "contract": contract, "ask": ask, "fee_per_100": fee,
                      "maker_price": maker,
                      "maker_fee_per_100": oddsmath.kalshi_fee(FEE_CONTRACTS, maker, oddsmath.KALSHI_MAKER_RATE) if maker else None},
    }


def venue_rows(odds_rows: list[dict], kalshi_rows: list[dict]) -> list[dict]:
    """Kalshi contracts for games the sportsbooks also priced, as sportsbook-style rows (both sides of each line)."""
    out = []
    for sport, teams in TEAMS.items():
        krows = [r for r in kalshi_rows if r.get("sport") == sport and r.get("status") == "active"]
        if not krows:
            continue
        games = match_games(odds_rows, krows, sport)
        winners = defaultdict(dict)       # event code → team name → (yes row, no-of-other row) candidates
        for r in krows:
            code = (r.get("event_ticker") or "").split("-", 1)[-1]
            game = games.get(code)
            if not game:
                continue
            suffix = (r.get("market_ticker") or "").rsplit("-", 1)[-1]
            team_code = re.sub(r"\d+$", "", suffix)
            home, away = game["home_team"], game["away_team"]
            team = teams.get(team_code)
            other = (away if team == home else home) if team in (home, away) else None
            ts, tk = r["ts"], r["market_ticker"]
            series = r.get("series", "")
            rows = []
            if series.endswith("GAME") and other:
                winners[code].setdefault(team, []).append(("yes", r))
                winners[code].setdefault(other, []).append(("no", r))
                continue
            if series.endswith("SPREAD") and other and r.get("strike_type") == "greater" and r.get("floor_strike") is not None:
                x = float(r["floor_strike"])
                rows = [_price_row(game, "spreads", team, -x, r.get("yes_ask"), r.get("yes_ask_size"), ts, tk, "yes", r.get("yes_bid")),
                        _price_row(game, "spreads", other, x, r.get("no_ask"), r.get("yes_bid_size"), ts, tk, "no", r.get("no_bid"))]
            elif series.endswith("TOTAL") and r.get("strike_type") == "greater" and r.get("floor_strike") is not None:
                x = float(r["floor_strike"])
                rows = [_price_row(game, "totals", "Over", x, r.get("yes_ask"), r.get("yes_ask_size"), ts, tk, "yes", r.get("yes_bid")),
                        _price_row(game, "totals", "Under", x, r.get("no_ask"), r.get("yes_bid_size"), ts, tk, "no", r.get("no_bid"))]
            if all(rows) and rows:
                for row in rows:
                    row["sport"] = sport
                out += rows
        # winner markets: for each team, the cheaper of "team wins" YES and "other team wins" NO
        for code, by_team in winners.items():
            game = games[code]
            pair = []
            for team, options in by_team.items():
                priced = []
                for contract, r in options:
                    ask = r.get("yes_ask") if contract == "yes" else r.get("no_ask")
                    # buying NO = selling YES, so the NO contracts on offer are the YES bid size
                    size = r.get("yes_ask_size") if contract == "yes" else r.get("yes_bid_size")
                    bid = r.get("yes_bid") if contract == "yes" else r.get("no_bid")
                    row = _price_row(game, "h2h", team, None, ask, size, r["ts"], r["market_ticker"], contract, bid)
                    if row:
                        priced.append(row)
                if priced:
                    pair.append(max(priced, key=lambda x: x["price_decimal"]))
            if len(pair) == 2:
                for row in pair:
                    row["sport"] = sport
                out += pair
    return out


# Kalshi prop series → the Odds API market for the same stat.
PROP_SERIES = {
    "KXNBAPTS": "player_points", "KXNBAREB": "player_rebounds", "KXNBAAST": "player_assists",
    "KXNBA3PT": "player_threes", "KXNBAPRA": "player_points_rebounds_assists",
    "KXNFLRSHYDS": "player_rush_yds", "KXNFLRECYDS": "player_reception_yds", "KXNFLPASSYDS": "player_pass_yds",
    "KXNFLREC": "player_receptions",
}
SERIES_OF_PROP = {m: s for s, m in PROP_SERIES.items()}


def prop_series(sport: str) -> list[str]:
    """The Kalshi series for the prop markets we pull for this sport."""
    return [SERIES_OF_PROP[m] for m in config.PROP_MARKETS.get(sport, []) if m in SERIES_OF_PROP]


def kalshi_player(row: dict) -> str:
    """'Chase Brown: 10+ receiving yards' → 'Chase Brown'."""
    return (row.get("title") or row.get("yes_sub_title") or "").split(":")[0].strip()


def prop_rows(odds_rows: list[dict], kalshi_rows: list[dict]) -> tuple[list[dict], dict]:
    """Kalshi prop rungs for games and players the sportsbooks also priced, as sportsbook-style rows.
    Returns (rows, matching report: Kalshi players seen, matched, and the unmatched names)."""
    out: list[dict] = []
    report = {"players": 0, "matched": 0, "unmatched": []}
    for sport in TEAMS:
        krows = [r for r in kalshi_rows if r.get("sport") == sport and r.get("series") in PROP_SERIES
                 and r.get("status") == "active" and r.get("strike_type") == "greater"
                 and r.get("floor_strike") is not None]
        books = [r for r in odds_rows if r.get("sport") == sport and is_prop(r.get("market")) and r.get("player")
                 and r.get("book") not in config.DFS_BOOKS]       # sportsbooks only: PrizePicks has no prices
        if not krows or not books:
            continue
        games = match_games(books, krows, sport)
        names: dict[tuple, set[str]] = defaultdict(set)
        for r in books:
            names[(r["event_id"], r["market"])].add(r["player"])
        matched: dict[tuple, str | None] = {}
        for r in krows:
            game = games.get((r.get("event_ticker") or "").split("-", 1)[-1])
            if not game:
                continue
            market = PROP_SERIES[r["series"]]
            if not names.get((game["event_id"], market)):
                continue          # no sportsbook prices this stat for this game
            kname = kalshi_player(r)
            mkey = (game["event_id"], market, kname)
            if mkey not in matched:
                matched[mkey] = props.match_name(kname, names[(game["event_id"], market)])
                report["players"] += 1
                if matched[mkey]:
                    report["matched"] += 1
                else:
                    report["unmatched"].append(f"{kname} ({market})")
            player = matched[mkey]
            if not player:
                continue
            x = float(r["floor_strike"])
            tk = r["market_ticker"]
            pair = [_price_row(game, market, "Over", x, r.get("yes_ask"), r.get("yes_ask_size"), r["ts"], tk, "yes", r.get("yes_bid")),
                    _price_row(game, market, "Under", x, r.get("no_ask"), r.get("yes_bid_size"), r["ts"], tk, "no", r.get("no_bid"))]
            for row in pair:
                if row:
                    row["sport"] = sport
                    row["player"] = player
                    row["venue_ref"]["kalshi_name"] = kname
                    out.append(row)
    return out, report


def latest_by_market(kalshi_rows: list[dict]) -> list[dict]:
    """Keep only the newest row per market ticker."""
    newest = {}
    for r in kalshi_rows:
        t = r.get("market_ticker")
        if t and (t not in newest or r["ts"] > newest[t]["ts"]):
            newest[t] = r
    return list(newest.values())


def snapshot_age_minutes(rows: list[dict], now: datetime) -> float | None:
    if not rows:
        return None
    return (now - parse(max(r["ts"] for r in rows))).total_seconds() / 60
