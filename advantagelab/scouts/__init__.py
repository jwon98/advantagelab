"""The scouts run in parallel (fan-out) on the same snapshot, and each returns candidate edges.

Each scout is a plain function from ScoutInput to a list of Candidates, or to a dict with "candidates"
plus anything else worth reporting (the Logic Scout returns its checks and findings that way). A scout
that crashes or returns a malformed candidate is reported and skipped; it never stops the others.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from pydantic import ValidationError

from advantagelab import forecaster, kalshi_venue, tracing
from advantagelab.candidates import Candidate
from advantagelab.scouts import logic, market, price
from advantagelab.scouts import props as props_scout

log = logging.getLogger("advantagelab.scouts")


@dataclass
class ScoutInput:
    now: datetime
    odds_rows: list[dict] = field(default_factory=list)      # one sportsbook pull, normalized
    kalshi_rows: list[dict] = field(default_factory=list)    # latest Kalshi snapshot (for later scouts)
    ledger: object = None                                     # the Forecaster logs its forecasts here
    allow_llm: bool = False                                   # dry runs and tests never make new forecasts


def _kalshi(inp: ScoutInput) -> list[dict]:
    # Kalshi contracts for the same games, as one more venue (fee included in the price).
    return kalshi_venue.venue_rows(inp.odds_rows, kalshi_venue.latest_by_market(inp.kalshi_rows))


def _price(inp: ScoutInput) -> list[Candidate]:
    # The scout's own floor is low on purpose: the Risk Manager applies the real minimum and logs why.
    return price.scout(inp.odds_rows + _kalshi(inp), min_consensus_books=2)


def _market(inp: ScoutInput) -> list[Candidate]:
    return market.scout(inp.odds_rows + _kalshi(inp))


def _logic(inp: ScoutInput) -> dict:
    # No candidates in the single-bet sense: findings are two-leg trades, logged separately.
    out = logic.check(inp.kalshi_rows)
    return {"candidates": [], "markets": out["markets"], "ladders": out["ladders"], "stats": out["stats"],
            "findings": [{**f.model_dump(), "key": f.key} for f in out["findings"]]}


def _forecaster(inp: ScoutInput) -> dict:
    # The one LLM scout: new forecasts for games without one (logged first), then prices this pull with all.
    return forecaster.scout(inp.odds_rows + _kalshi(inp), inp.now, ledger=inp.ledger, allow_new=inp.allow_llm)


def _props(inp: ScoutInput) -> dict:
    # Player props: Kalshi's ladders matched by player name to the sportsbooks' prop lines.
    venue, matching = kalshi_venue.prop_rows(inp.odds_rows, kalshi_venue.latest_by_market(inp.kalshi_rows))
    return {"candidates": props_scout.scout(inp.odds_rows + venue), "kalshi_rows": len(venue),
            "players": matching["players"], "matched": matching["matched"],
            "unmatched": matching["unmatched"][:20]}


SCOUTS: dict[str, Callable[[ScoutInput], list | dict]] = {"price": _price, "market": _market, "logic": _logic,
                                                          "forecaster": _forecaster}
# Prop pulls (one game at a time, prop markets only) get their own scout.
PROP_SCOUTS: dict[str, Callable[[ScoutInput], list | dict]] = {"props": _props}


def run_all(inp: ScoutInput, scouts: dict[str, Callable[[ScoutInput], list]] | None = None
            ) -> tuple[list[Candidate], dict[str, dict]]:
    """Run every scout at once. Returns (candidates, per-scout report)."""
    scouts = scouts or SCOUTS
    report: dict[str, dict] = {}
    candidates: list[Candidate] = []

    def timed(name, fn):
        start = time.perf_counter()
        with tracing.span(f"scout.{name}") as s:
            out = fn(inp)
            found = out.get("candidates", []) if isinstance(out, dict) else out
            tracing.set(s, candidates=len(found))
        return out, time.perf_counter() - start

    with (tracing.span("scouts.fan_out", scouts=",".join(scouts)),
          ThreadPoolExecutor(max_workers=max(1, len(scouts))) as pool):
        futures = {name: pool.submit(tracing.wrap(timed), name, fn) for name, fn in scouts.items()}
        for name, fut in futures.items():
            try:
                found, seconds = fut.result()
            except Exception as exc:  # noqa: BLE001
                log.warning("Scout %s failed: %s", name, exc)
                report[name] = {"candidates": 0, "error": f"{exc.__class__.__name__}: {exc}"[:300]}
                continue
            extra = {}
            if isinstance(found, dict):
                extra = {k: v for k, v in found.items() if k != "candidates"}
                found = found.get("candidates", [])
            good, bad = [], 0
            for c in found:
                try:
                    good.append(c if isinstance(c, Candidate) else Candidate.model_validate(c))
                except ValidationError as exc:
                    bad += 1
                    log.warning("Scout %s returned a malformed candidate: %s", name, str(exc)[:300])
            candidates.extend(good)
            report[name] = {"candidates": len(good), "malformed": bad, "seconds": round(seconds, 3), **extra}
    log.info("Scouts: %s", {n: {k: v for k, v in r.items() if k not in ("findings", "stats", "failed", "unmatched")} for n, r in report.items()})
    return candidates, report
