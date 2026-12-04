import gzip
import json
from datetime import timedelta

from advantagelab import collector, pipeline, snapshots
from advantagelab.ledger import Ledger
from tests.oddsrows import NOW, outlier_market, total


def rows_with_a_rejection():
    rows = outlier_market()
    for b in ["pinnacle", "draftkings", "betmgm", "betrivers"]:
        rows += total(b, 221.5, 1.91, 1.91)
    rows += total("bovada", 221.5, 2.08, 1.80)       # an edge at a reference-only book
    return rows


def test_pull_to_ledger_with_report_saved():
    led = Ledger()
    rep = pipeline.process_pull(rows_with_a_rejection(), NOW, "basketball_nba", ledger=led)
    assert rep["candidates"] == 2 and rep["passed"] == 1 and rep["rejected"] == 1
    assert [e["bet"] for e in rep["logged"]] == ["Washington Wizards win"]
    assert rep["rejections"][0]["rules_failed"] == ["bettable_book"]
    assert rep["ledger"]["ok"] and rep["ledger"]["entries"] == 1
    assert pipeline.summary(rep) == "2 candidates, 1 passed the Risk Manager, 1 new picks logged"

    files = list(snapshots.local_root().glob("rows/pipeline/date=2026-12-05/basketball_nba_*_review.jsonl.gz"))
    assert len(files) == 1
    saved = [json.loads(x) for x in gzip.decompress(files[0].read_bytes()).decode().splitlines()]
    assert sorted(x["outcome"] for x in saved) == ["pick", "rejected"]

    # the 3 pm pull sees the same edge: no second pick for the same bet
    rep2 = pipeline.process_pull(rows_with_a_rejection(), NOW + timedelta(hours=4), "basketball_nba", ledger=led)
    assert rep2["logged"] == [] and rep2["already_logged"] == ["Washington Wizards win"]
    assert len(led.entries()) == 1


def test_collector_survives_a_pipeline_crash(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("scouts exploded")

    monkeypatch.setattr(pipeline, "process_pull", boom)
    out = collector.make_picks_safely(outlier_market(), NOW, "basketball_nba")
    assert out["logged"] == [] and "scouts exploded" in out["summary"]
