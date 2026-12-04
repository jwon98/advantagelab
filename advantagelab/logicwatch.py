"""Runs the Logic Scout on every Kalshi sports market we care about, and keeps a running tally.

The Logic Scout also runs inside the scout fan-out on each sportsbook pull, but that only sees the NBA
and NFL game, spread and total markets in our snapshot. Every LOGIC_SWEEP_MINUTES the collector also
sweeps the player-prop ladders and more sports (NHL, college football and basketball). Kalshi's public
data is free, so this costs no credits. Only the tally is saved (derived/logic.json), not the markets.

Any real contradiction is written to the ledger (kind "arb") before the markets close, with its
locked-in paper profit.
"""

from __future__ import annotations

import logging
from datetime import datetime

from advantagelab import config, snapshots
from advantagelab.ledger import Ledger, LedgerError
from advantagelab.scouts import logic
from advantagelab.sources import kalshi as kalshi_src
from advantagelab.timeutil import iso, minutes_between

log = logging.getLogger("advantagelab.logicwatch")
LOGIC_REL = "derived/logic.json"
SPORT_OF = [("KXNBA", "basketball_nba"), ("KXNFL", "americanfootball_nfl"), ("KXNHL", "icehockey_nhl"),
            ("KXNCAAF", "americanfootball_ncaaf"), ("KXNCAAMB", "basketball_ncaab")]


def sport_of(series: str) -> str:
    return next((s for prefix, s in SPORT_OF if series.startswith(prefix)), "other")


def _as_dict(f) -> dict:
    return f if isinstance(f, dict) else {**f.model_dump(), "key": f.key}


def record(report: dict, source: str, now: datetime, ledger: Ledger | None = None) -> dict:
    """Log any findings to the ledger and add this run to the running tally. Returns a short summary."""
    ledger = ledger or Ledger()
    logged = []
    for f in map(_as_dict, report.get("findings", [])):
        try:
            e = ledger.append_arb(f, now)
            logged.append({"seq": e["seq"], "profit": f["profit"], "legs": [l["title"] for l in f["legs"]]})
        except LedgerError as exc:
            log.info("Arb not logged: %s", exc)
    doc = snapshots.load_json(LOGIC_REL) or {"since": iso(now), "runs": 0, "by_source": {}, "markets": 0,
                                             "pairs": {}, "crossed": {}, "arbs": {}, "tightest": {}}
    doc["runs"] += 1
    doc["by_source"][source] = doc["by_source"].get(source, 0) + 1
    doc["markets"] += report.get("markets", 0)
    for check, s in (report.get("stats") or {}).items():
        for k in ("pairs", "crossed", "arbs"):
            doc[k][check] = doc[k].get(check, 0) + s[k]
        t = s.get("tightest")
        if t and (check not in doc["tightest"] or t["margin"] < doc["tightest"][check]["margin"]):
            doc["tightest"][check] = {**t, "at": iso(now)}
    doc["last"] = {"at": iso(now), "source": source, "markets": report.get("markets", 0),
                   "ladders": report.get("ladders", 0), "stats": report.get("stats", {})}
    doc.setdefault("last_by_source", {})[source] = doc["last"]      # a small pick-pull run doesn't hide the sweep
    snapshots.save_json(LOGIC_REL, doc)
    pairs = sum((report.get("stats") or {}).get(c, {}).get("pairs", 0) for c in logic.CHECKS)
    return {"markets": report.get("markets", 0), "pairs": pairs, "arbs": len(report.get("findings", [])),
            "logged": logged}


def sweep(now: datetime, client: kalshi_src.Kalshi | None = None) -> dict:
    client = client or kalshi_src.Kalshi()
    rows = []
    for series in config.LOGIC_SERIES:
        for m in client.open_markets(series):
            rows.append(kalshi_src.market_row(m, iso(now), sport_of(series), series))
    return logic.check(rows)


def sweep_safely(state: dict, now: datetime, client: kalshi_src.Kalshi | None = None) -> dict | None:
    """Every LOGIC_SWEEP_MINUTES. Never raises: the collector's other work matters more."""
    last = state.get("logic_sweep_at")
    if last and minutes_between(last, now) < config.LOGIC_SWEEP_MINUTES:
        return None
    state["logic_sweep_at"] = iso(now)
    try:
        return record(sweep(now, client), "sweep", now)
    except Exception as exc:  # noqa: BLE001
        log.exception("Logic sweep failed")
        return {"error": f"{exc.__class__.__name__}: {exc}"[:200]}


def load() -> dict | None:
    return snapshots.load_json(LOGIC_REL)
