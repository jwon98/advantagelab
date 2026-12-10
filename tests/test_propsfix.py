"""Props Scout before and after the Dec 6 model fix: the split by time, the re-pricing of earlier picks with the
fixed model on their own stored pull, the Scoreboard rows, and the Ask column."""

from datetime import timedelta

import pytest

from advantagelab import ask, collector, feed, propsfix, referee, risk, scoreboard, snapshots
from advantagelab.ledger import Ledger, MemoryBackend
from advantagelab.scouts import props as props_scout
from advantagelab.timeutil import iso, parse
from tests.test_props import EV, NBA, START, T_PICK, book_rows, kalshi_row, scout_rows, settled_row

FIX = parse(propsfix.FIX_AT)


def logged(ledger):
    """The Props Scout's pick on the synthetic pull (Tatum 23+ at 58 cents, true chance about 64%), graded a win."""
    (pick,) = risk.review(props_scout.scout(scout_rows()), T_PICK).picks
    entry = ledger.append_pick(pick, T_PICK)
    referee.run(START + timedelta(hours=4), ledger=ledger, which="props",
                settlements={entry["body"]["venue_ref"]["ticker"]: settled_row("yes")},
                prop_prices=lambda p, s, n: (book_rows(), [kalshi_row(23, 0.60, 0.42)]))
    return entry


def test_period_splits_at_the_first_run_on_the_fixed_model():
    assert propsfix.period({"priced_at": iso(FIX - timedelta(seconds=1))}) == "before"
    assert propsfix.period({"priced_at": iso(FIX)}) == "after"
    assert propsfix.period({"priced_at": iso(T_PICK)}) == "before"        # the test pull is Dec 5


def test_reprice_keeps_a_real_edge_and_drops_the_rest():
    entry = logged(Ledger(MemoryBackend()))
    pick = entry["body"]
    kept = propsfix.reprice(pick, book_rows())
    assert kept["verdict"] == "kept" and kept["fixed_fair"] == pytest.approx(pick["fair_prob"], abs=0.005)
    # the same rung at a fair price: under the minimum edge
    fair_price = {**pick, "price_decimal": 1 / kept["fixed_fair"]}
    low = propsfix.reprice(fair_price, book_rows())
    assert low["verdict"] == "dropped" and abs(low["fixed_ev_per_100"]) < 0.5 and "under the minimum" in low["why"]
    # far outside the lines the books offer: the fixed model gives no fair chance at all
    far = propsfix.reprice({**pick, "point": 49.5}, book_rows())
    assert far["verdict"] == "dropped" and far["fixed_fair"] is None and "no fair chance" in far["why"]


def test_rebuild_uses_the_pick_pull_saves_once_and_skips_later_picks(monkeypatch):
    led = Ledger(MemoryBackend())
    entry = logged(led)
    # the pull at pick time, and a later one with different prices that must not be used
    snapshots.save("odds_api", NBA, f"props_pick_{EV}", T_PICK, [], book_rows())
    snapshots.save("odds_api", NBA, f"props_closing_{EV}", T_PICK + timedelta(hours=2), [], book_rows(mu=30.0))
    doc = propsfix.rebuild(led.entries(), START)
    assert doc["picks"][str(entry["seq"])]["verdict"] == "kept"
    assert doc["picks"][str(entry["seq"])]["old_ev_per_100"] == entry["body"]["ev_per_100"]
    assert propsfix.load()["picks"] == doc["picks"]

    monkeypatch.setattr(feed, "ledger_entries", led.entries)
    state = {}
    assert collector.refresh_props_refit(state, START) == {"kept": 1, "dropped": 0, "unknown": 0}
    assert state["props_refit"]["version"] == propsfix.REFIT_VERSION
    assert collector.refresh_props_refit(state, START) is None               # once only


def test_rebuild_marks_a_pick_without_its_pull_unknown():
    led = Ledger(MemoryBackend())
    entry = logged(led)
    doc = propsfix.rebuild(led.entries(), START)
    assert doc["picks"][str(entry["seq"])]["verdict"] == "unknown"


def after_fix_copy(entry, seq):
    """The same pick as if the fixed model had made it (only what the scoreboard reads)."""
    body = {**entry["body"], "priced_at": iso(FIX + timedelta(minutes=30)), "commence_time": iso(FIX + timedelta(hours=3))}
    return {**entry, "seq": seq, "body": body}


def test_scoreboard_retires_the_first_props_model_and_shows_kept_and_dropped():
    led = Ledger(MemoryBackend())
    entry = logged(led)
    entries = led.entries() + [after_fix_copy(entry, 99)]
    refit = {"version": propsfix.REFIT_VERSION, "picks": {str(entry["seq"]): {
        "verdict": "dropped", "fixed_fair": 0.6, "fixed_ev_per_100": -1.0, "why": "x", "old_ev_per_100": 9.0}}}
    v = scoreboard.view(entries, None, [], [], START + timedelta(hours=5), props_refit=refit)
    rows = {r["key"]: r for r in v["by_sport"]["all"]["rows"]}
    # The retired first model has no row and doesn't count in the agents' record. Only the fixed model does.
    assert "scout:props_v1" not in rows
    assert (rows["scout:props"]["n"], rows["scout:props"]["open"]) == (0, 1)       # the after-fix pick is open
    assert "agents" not in rows                                                    # one live agent, no total row
    assert [p["retired"] for p in sorted(v["picks"], key=lambda p: p["seq"])] == [True, False]

    f = v["by_sport"]["all"]["props_fix"]
    got = {r["key"]: (r["picks"], r["n"], r["open"]) for r in f["rows"]}
    assert got == {"props:before": (1, 1, 0), "props:kept": (0, 0, 0), "props:dropped": (1, 1, 0),
                   "props:after": (1, 0, 1)}
    assert f["refit_ready"] and [d["seq"] for d in f["dropped"]] == [entry["seq"]] and f["dropped"][0]["result"] == "win"
    assert v["by_sport"]["americanfootball_nfl"]["props_fix"] is None                # no NFL props picks


def test_scoreboard_without_the_refit_still_splits_by_time():
    led = Ledger(MemoryBackend())
    logged(led)
    f = scoreboard.view(led.entries(), None, [], [], START + timedelta(hours=5))["by_sport"]["all"]["props_fix"]
    assert not f["refit_ready"] and f["rows"][0]["picks"] == 1 and f["rows"][1]["picks"] == f["rows"][2]["picks"] == 0


def test_ask_picks_table_names_the_props_model():
    led = Ledger(MemoryBackend())
    entry = logged(led)
    rows = {r["seq"]: r for r in ask.pick_rows(led.entries() + [after_fix_copy(entry, 99)])}
    assert rows[entry["seq"]]["props_model"] == "first" and rows[99]["props_model"] == "fixed"
