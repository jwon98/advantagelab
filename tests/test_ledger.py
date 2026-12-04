from datetime import timedelta

import pytest

from advantagelab import ledger as L
from advantagelab import risk
from advantagelab.scouts import price
from tests.oddsrows import NOW, outlier_market, total


def a_pick(**over):
    (p,) = risk.review(price.scout(outlier_market()), NOW).picks
    return {**p, **over}


def test_chain_links_and_verifies():
    led = L.Ledger(L.MemoryBackend())
    e1 = led.append_pick(a_pick(), NOW)
    e2 = led.append_pick(a_pick(bet_key="other", bet="Other bet"), NOW)
    e3 = led.append_grade({"pick_seq": 1, "result": "win"}, NOW + timedelta(hours=10))
    assert [e["seq"] for e in (e1, e2, e3)] == [1, 2, 3]
    assert e1["prev_hash"] == L.GENESIS and e2["prev_hash"] == e1["hash"] and e3["prev_hash"] == e2["hash"]
    assert led.verify() == {"ok": True, "entries": 3, "head": e3["hash"], "broken_at": None, "problem": None}


def test_tampering_is_detected():
    backend = L.MemoryBackend()
    led = L.Ledger(backend)
    for i in range(3):
        led.append_pick(a_pick(bet_key=f"k{i}", bet=f"bet {i}"), NOW)
    backend._entries[1]["body"]["price_decimal"] = 3.0          # quietly improve a past price
    v = led.verify()
    assert not v["ok"] and v["broken_at"] == 2 and "changed" in v["problem"]

    backend._entries[1]["body"]["price_decimal"] = 2.4
    assert led.verify()["ok"]
    del backend._entries[1]                                      # quietly drop a losing pick
    v = led.verify()
    assert not v["ok"] and v["broken_at"] == 2 and "missing" in v["problem"]


def test_rewriting_a_whole_entry_still_breaks_the_next_link():
    backend = L.MemoryBackend()
    led = L.Ledger(backend)
    for i in range(2):
        led.append_pick(a_pick(bet_key=f"k{i}"), NOW)
    old = backend._entries[0]
    body = {**old["body"], "price_decimal": 3.0}
    backend._entries[0] = {**old, "body": body,
                           "hash": L.entry_hash(1, old["kind"], old["logged_at"], body, old["prev_hash"])}
    v = led.verify()
    assert not v["ok"] and v["broken_at"] == 2


def test_late_and_duplicate_picks_are_refused():
    led = L.Ledger(L.MemoryBackend())
    late = a_pick()
    with pytest.raises(L.LedgerError, match="Too late"):
        led.append_pick(late, L.parse(late["commence_time"]))
    led.append_pick(a_pick(), NOW)
    with pytest.raises(L.LedgerError, match="Already logged"):
        led.append_pick(a_pick(), NOW + timedelta(minutes=5))
    assert len(led.entries()) == 1


def test_hash_ignores_key_order_and_latest_grade_wins():
    assert L.entry_hash(1, "pick", "t", {"a": 1, "b": 2.5}, L.GENESIS) == \
        L.entry_hash(1, "pick", "t", {"b": 2.5, "a": 1}, L.GENESIS)
    led = L.Ledger(L.MemoryBackend())
    led.append_pick(a_pick(), NOW)
    led.append_grade({"pick_seq": 1, "result": "loss"}, NOW + timedelta(hours=9))
    led.append_grade({"pick_seq": 1, "result": "win", "note": "regraded"}, NOW + timedelta(hours=10))
    assert led.latest_grades()[1]["body"]["result"] == "win"
    with pytest.raises(L.LedgerError):
        led.append_grade({"result": "win"}, NOW)


def test_default_backend_is_memory_in_tests():
    assert L.Ledger().backend.name == "memory"


def test_totals_pick_round_trips_through_the_ledger():
    rows = []
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += total(b, 221.5, 1.91, 1.91)
    rows += total("fanduel", 221.5, 2.08, 1.80)
    (p,) = risk.review(price.scout(rows), NOW).picks
    led = L.Ledger(L.MemoryBackend())
    led.append_pick(p, NOW)
    assert led.picks()[0]["body"]["bet"] == "Over 221.5" and led.verify()["ok"]
