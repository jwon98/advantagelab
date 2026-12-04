"""The scouts run in parallel (fan-out) on the same snapshot, and each returns candidate edges.

Each scout is a plain function from ScoutInput to a list of Candidates. A scout that crashes or returns
a malformed candidate is reported and skipped; it never stops the others.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from pydantic import ValidationError

from advantagelab import kalshi_venue
from advantagelab.candidates import Candidate
from advantagelab.scouts import market, price

log = logging.getLogger("advantagelab.scouts")


@dataclass
class ScoutInput:
    now: datetime
    odds_rows: list[dict] = field(default_factory=list)      # one sportsbook pull, normalized
    kalshi_rows: list[dict] = field(default_factory=list)    # latest Kalshi snapshot (for later scouts)


def _kalshi(inp: ScoutInput) -> list[dict]:
    # Kalshi contracts for the same games, as one more venue (fee included in the price).
    return kalshi_venue.venue_rows(inp.odds_rows, kalshi_venue.latest_by_market(inp.kalshi_rows))


def _price(inp: ScoutInput) -> list[Candidate]:
    # The scout's own floor is low on purpose: the Risk Manager applies the real minimum and logs why.
    return price.scout(inp.odds_rows + _kalshi(inp), min_consensus_books=2)


def _market(inp: ScoutInput) -> list[Candidate]:
    return market.scout(inp.odds_rows + _kalshi(inp))


SCOUTS: dict[str, Callable[[ScoutInput], list]] = {"price": _price, "market": _market}


def run_all(inp: ScoutInput, scouts: dict[str, Callable[[ScoutInput], list]] | None = None
            ) -> tuple[list[Candidate], dict[str, dict]]:
    """Run every scout at once. Returns (candidates, per-scout report)."""
    scouts = scouts or SCOUTS
    report: dict[str, dict] = {}
    candidates: list[Candidate] = []

    def timed(fn):
        start = time.perf_counter()
        out = fn(inp)
        return out, time.perf_counter() - start

    with ThreadPoolExecutor(max_workers=max(1, len(scouts))) as pool:
        futures = {name: pool.submit(timed, fn) for name, fn in scouts.items()}
        for name, fut in futures.items():
            try:
                found, seconds = fut.result()
            except Exception as exc:  # noqa: BLE001
                log.warning("Scout %s failed: %s", name, exc)
                report[name] = {"candidates": 0, "error": f"{exc.__class__.__name__}: {exc}"[:300]}
                continue
            good, bad = [], 0
            for c in found:
                try:
                    good.append(c if isinstance(c, Candidate) else Candidate.model_validate(c))
                except ValidationError as exc:
                    bad += 1
                    log.warning("Scout %s returned a malformed candidate: %s", name, str(exc)[:300])
            candidates.extend(good)
            report[name] = {"candidates": len(good), "malformed": bad, "seconds": round(seconds, 3)}
    log.info("Scouts: %s", report)
    return candidates, report
