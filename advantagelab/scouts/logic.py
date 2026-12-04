"""Logic Scout: Kalshi prices that contradict each other (strategy 3, logical arbitrage).

Linked markets must agree. When they don't by more than the fees, buying both sides of the contradiction
pays at least $1 whatever happens: a sure profit on paper. About $40M was taken this way on Polymarket
(Saguillo et al., https://arxiv.org/abs/2508.03474). Spotting which markets are linked is the hard part in
general, but Kalshi's sports markets are linked by their tickers, so here it's plain code (no LLM).

Three checks, each with Kalshi's exact taker fee on every leg:
  ladder      "X or more" can't cost more than "a lower X or more" (spreads, totals, player props).
              Buy YES on the lower line and NO on the higher one: pays $1, or $2 between the two lines.
  game/spread "T wins" can't cost less than "T wins by over x".
              Buy YES "T wins" and NO "T wins by over x": pays $1, or $2 if T wins by x or less.
  pair        The two teams' "wins" markets. With no ties possible (NBA, NHL, college basketball),
              exactly one pays: YES + YES, or NO + NO, must cost about $1.

A sweep on Dec 4, 2026 read 9,916 open markets (NBA and NFL games, spreads, totals and every player-prop
ladder, plus NHL and college games) and checked about 46,000 linked pairs. Four pairs of team markets
crossed before fees, none after: the closest pair was 0.42 cents short of a free bet, fees included. So
this scout is expected to find little. It reports how much it checked and the closest near-miss.
"""

from __future__ import annotations

import re
from collections import defaultdict

from pydantic import BaseModel, ConfigDict

from advantagelab import oddsmath

PROP_SERIES = re.compile(r"(PTS|REB|AST|3PT|PRA|STL|BLK|PASSYDS|RSHYDS|RECYDS|REC|TD)$")
NO_TIES = ("KXNBAGAME", "KXNHLGAME", "KXNCAAMBGAME")
CHECKS = ("ladder", "game_spread", "pair")


class Leg(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticker: str
    title: str
    contract: str            # yes or no
    price: float             # the ask, in dollars per contract
    fee: float               # taker fee per contract (for a 100-contract order)


class Finding(BaseModel):
    """Two Kalshi contracts that together pay at least $1 for less than $1, fees included."""
    model_config = ConfigDict(extra="forbid")
    check: str
    sport: str
    series: str
    event_ticker: str
    legs: list[Leg]
    cost: float              # both legs with fees, per pair of contracts
    min_payout: float = 1.0
    profit: float            # min_payout - cost, per pair
    contracts: float         # how many pairs are on offer at these prices
    close_time: str | None = None

    @property
    def key(self) -> str:
        return "|".join(sorted(f"{l.ticker}:{l.contract}" for l in self.legs))


def _fee(price: float) -> float:
    return oddsmath.kalshi_fee(100, price) / 100


def _leg(row: dict, contract: str) -> Leg | None:
    price = row.get("yes_ask") if contract == "yes" else row.get("no_ask")
    if price is None and contract == "no" and row.get("yes_bid") is not None:
        price = round(1 - row["yes_bid"], 4)            # buying NO = selling YES at the bid
    if price is None or not 0 < price < 1:
        return None
    return Leg(ticker=row["market_ticker"], title=row.get("title") or row["market_ticker"], contract=contract,
               price=price, fee=_fee(price))


def _size(row: dict, contract: str) -> float:
    # YES on offer: the ask size. NO on offer: the YES bid size (a NO buyer fills a YES bid).
    return float((row.get("yes_ask_size") if contract == "yes" else row.get("yes_bid_size")) or 0)


def ladder_key(row: dict) -> tuple | None:
    """Rows on one ladder: same series and event, same team (spreads), same player and stat (props)."""
    if row.get("strike_type") != "greater" or row.get("floor_strike") is None or not row.get("market_ticker"):
        return None
    series, last = row.get("series", ""), row["market_ticker"].rsplit("-", 1)
    if PROP_SERIES.search(series):
        return series, row["event_ticker"], last[0]                     # e.g. ...-DETPREED7 (player)
    if series.endswith("SPREAD"):
        return series, row["event_ticker"], re.sub(r"\d+$", "", last[-1])  # the team code
    if series.endswith("TOTAL"):
        return series, row["event_ticker"], "total"
    return None


class Tally:
    def __init__(self):
        self.stats = {c: {"pairs": 0, "crossed": 0, "arbs": 0, "tightest": None} for c in CHECKS}
        self.findings: list[Finding] = []

    def pair(self, check: str, a: Leg | None, b: Leg | None, rows: tuple[dict, dict], sport: str):
        if not a or not b:
            return
        s = self.stats[check]
        s["pairs"] += 1
        gross = a.price + b.price
        cost = gross + a.fee + b.fee
        if gross < 1:
            s["crossed"] += 1
        margin = round(cost - 1, 4)                       # how far from a free bet, fees included
        if s["tightest"] is None or margin < s["tightest"]["margin"]:
            s["tightest"] = {"margin": margin, "legs": [a.title, b.title], "sport": sport,
                             "event_ticker": rows[0].get("event_ticker", "")}
        if cost < 1:
            s["arbs"] += 1
            r0, r1 = rows
            self.findings.append(Finding(
                check=check, sport=sport, series=r0.get("series", ""), event_ticker=r0.get("event_ticker", ""),
                legs=[a, b], cost=round(cost, 4), profit=round(1 - cost, 4),
                contracts=min(_size(r0, a.contract), _size(r1, b.contract)),
                close_time=r0.get("close_time")))


def check(rows: list[dict]) -> dict:
    """Run every check on the newest row per Kalshi market. {stats, findings, markets}."""
    newest: dict[str, dict] = {}
    for r in rows:
        t = r.get("market_ticker")
        if t and r.get("status") in (None, "active", "open") and (t not in newest or r["ts"] > newest[t]["ts"]):
            newest[t] = r
    rows = list(newest.values())
    tally = Tally()

    ladders = defaultdict(list)
    for r in rows:
        if (k := ladder_key(r)) is not None:
            ladders[k].append(r)
    for rungs in ladders.values():
        rungs.sort(key=lambda r: float(r["floor_strike"]))
        for i, lo in enumerate(rungs):
            for hi in rungs[i + 1:]:
                if float(hi["floor_strike"]) > float(lo["floor_strike"]):
                    tally.pair("ladder", _leg(lo, "yes"), _leg(hi, "no"), (lo, hi), lo.get("sport", ""))

    games: dict[tuple, dict[str, dict]] = defaultdict(dict)   # (league, event code) → team code → game row
    for r in rows:
        if r.get("series", "").endswith("GAME") and r.get("market_ticker"):
            league = r["series"][:-4]
            games[(league, r["event_ticker"].split("-", 1)[-1])][r["market_ticker"].rsplit("-", 1)[-1]] = r
    for r in rows:
        series = r.get("series", "")
        if not series.endswith("SPREAD") or r.get("strike_type") != "greater" or not r.get("market_ticker"):
            continue
        team = re.sub(r"\d+$", "", r["market_ticker"].rsplit("-", 1)[-1])
        g = games.get((series[:-6], r["event_ticker"].split("-", 1)[-1]), {}).get(team)
        if g:
            tally.pair("game_spread", _leg(g, "yes"), _leg(r, "no"), (g, r), r.get("sport", ""))
    for (league, _code), teams in games.items():
        if f"{league}GAME" not in NO_TIES or len(teams) != 2:
            continue
        a, b = teams.values()
        tally.pair("pair", _leg(a, "yes"), _leg(b, "yes"), (a, b), a.get("sport", ""))
        tally.pair("pair", _leg(a, "no"), _leg(b, "no"), (a, b), a.get("sport", ""))
    return {"markets": len(rows), "ladders": len(ladders), "stats": tally.stats, "findings": tally.findings}
