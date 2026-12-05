"""From a fresh sportsbook pull to logged picks: scouts (in parallel) → Risk Manager → ledger.

Runs inside the collector right after each paid odds pull, so picks are made with prices that are
minutes old and logged before the games start. Each run's report (every candidate's fate, including
every rejection and its reasons) is saved next to the snapshots as source "pipeline", so DuckDB and
the app can read it.
"""

from __future__ import annotations

import logging
from datetime import datetime

from advantagelab import logicwatch, risk, snapshots, tracing
from advantagelab.ledger import Ledger, LedgerError
from advantagelab.scouts import ScoutInput, run_all
from advantagelab.timeutil import iso

log = logging.getLogger("advantagelab.pipeline")


def process_pull(odds_rows: list[dict], now: datetime, sport: str, ledger: Ledger | None = None,
                 limits: risk.Limits | None = None, save: bool = True, kalshi_rows: list[dict] | None = None,
                 scouts: dict | None = None, label: str = "review") -> dict:
    """`scouts`: which scouts to run (default: the game-line scouts; prop pulls pass PROP_SCOUTS)."""
    ledger = ledger or Ledger()
    kalshi_rows = [r for r in (kalshi_rows or []) if r.get("sport") == sport]
    candidates, scout_report = run_all(ScoutInput(now=now, odds_rows=odds_rows, kalshi_rows=kalshi_rows,
                                                  ledger=ledger, allow_llm=save), scouts)
    if save and "logic" in scout_report and "error" not in scout_report["logic"]:
        try:
            scout_report["logic"]["recorded"] = logicwatch.record(scout_report["logic"], "pick pull", now, ledger)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not record the Logic Scout's checks: %s", exc)
    with tracing.span("risk_manager.review", candidates=len(candidates)) as s:
        reviewed = risk.review(candidates, now, limits)
        tracing.set(s, passed=len(reviewed.picks), rejected=len(reviewed.rejections))

    logged, already = [], []
    known = ledger.bet_keys()
    for pick in reviewed.picks:
        if pick["bet_key"] in known:
            already.append(pick["bet"])
            continue
        try:
            entry = ledger.append_pick(pick, now)
            logged.append({"seq": entry["seq"], "bet": pick["bet"], "venue": pick["venue"], "event_id": pick["event_id"],
                           "price_american": pick["price_american"], "ev_per_100": pick["ev_per_100"],
                           "hash": entry["hash"][:12]})
        except LedgerError as exc:
            already.append(pick["bet"])
            log.info("Not logged: %s", exc)

    report = {
        "at": iso(now), "sport": sport, "rows": len(odds_rows), "scouts": scout_report,
        "candidates": reviewed.checked, "passed": len(reviewed.picks), "rejected": len(reviewed.rejections),
        "logged": logged, "already_logged": already, "rejections": reviewed.rejections,
    }
    if save:
        try:
            check = ledger.verify()
            report["ledger"] = {"entries": check["entries"], "ok": check["ok"], "head": check["head"]}
            rows = ([{**r, "outcome": "rejected"} for r in reviewed.rejections]
                    + [{"reviewed_at": iso(now), "candidate_id": p["candidate_id"], "scout": p["scout"],
                        "sport": p["sport"], "event_id": p["event_id"], "bet": p["bet"], "venue": p["venue"],
                        "price_american": p["price_american"], "edge": p["edge"], "fair_prob": p["fair_prob"],
                        "rules_failed": [], "reasons": [], "outcome": "pick"} for p in reviewed.picks])
            snapshots.save("pipeline", sport, label, now, report, rows)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not save the pipeline report: %s", exc)
    return report


def summary(report: dict) -> str:
    return (f"{report['candidates']} candidates, {report['passed']} passed the Risk Manager, "
            f"{len(report['logged'])} new picks logged")
