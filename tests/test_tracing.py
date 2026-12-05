"""Tracing: the spans form the right tree, across threads and across the Ask stream, with nothing sent anywhere."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from advantagelab import ask, cardbuilder, config, pipeline, tracing
from advantagelab.ledger import Ledger


@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "tracer", provider.get_tracer("test"))
    return exporter


def tree(exporter):
    got = exporter.get_finished_spans()
    by_id = {s.context.span_id: s for s in got}
    parent = {s.name: (by_id[s.parent.span_id].name if s.parent and s.parent.span_id in by_id else None) for s in got}
    return got, parent


def test_off_by_default_and_spans_are_no_ops():
    assert config.TRACING == "off" and tracing.setup("test") is False
    with tracing.span("x", a=1, b=None) as s:
        tracing.set(s, c=[1, 2])
        assert tracing.trace_id(s) is None
    tracing.flush()


def test_pipeline_fan_out_is_one_tree_across_threads(spans, monkeypatch):
    from advantagelab import forecaster, stats
    from tests.oddsrows import NOW
    from tests.test_forecaster import GAMES, FakeForecast, market

    FakeForecast().install(monkeypatch)
    monkeypatch.setattr(forecaster, "_db_for", lambda: (lambda sport: stats.StatsDB(GAMES)))
    with tracing.span("collector.run"):
        pipeline.process_pull(market(), NOW, "basketball_nba", ledger=Ledger(), save=True)
    got, parent = tree(spans)
    names = [s.name for s in got]
    for scout in ("price", "market", "logic", "forecaster"):
        assert parent[f"scout.{scout}"] == "scouts.fan_out"
    assert parent["scouts.fan_out"] == "collector.run" and parent["risk_manager.review"] == "collector.run"
    assert parent["forecaster.game"] == "scout.forecaster"
    assert parent["agent.news_search"] == parent["agent.forecaster"] == "forecaster.game"
    assert len({s.context.trace_id for s in got}) == 1 and "collector.run" in names
    fc = next(s for s in got if s.name == "agent.forecaster")
    assert fc.attributes["reasoning_level"] == "high" and fc.attributes["consistent"] is True


def test_card_agents_are_spans_in_order(spans):
    from tests.fake_llm import FakeLLM

    facts = [cardbuilder.fact("F6", "Expected value: +$2.10 per $100 at the fair chance.")]
    card = {"bet": "Miami Heat win", "venue_name": "FanDuel", "price_american": 140}
    with tracing.span("card"):
        cardbuilder.debate(card, facts, gen=FakeLLM())
    got, parent = tree(spans)
    agents = [s.name for s in sorted(got, key=lambda s: s.start_time) if s.name.startswith("agent.")]
    assert agents == ["agent.advocate", "agent.skeptic", "agent.editor"]
    assert all(parent[a] == "card" for a in agents)
    assert next(s for s in got if s.name == "agent.skeptic").attributes["role"] == "critic"


def test_ask_question_is_one_trace_and_the_page_gets_its_id(spans, monkeypatch):
    from tests.test_ask import FakeAsk, plan
    from evals import fixture

    q = "How many agent picks are still waiting for a result?"
    FakeAsk({q: [plan("SELECT nope FROM picks"), plan("SELECT COUNT(*) AS open_picks FROM picks WHERE status = 'open'")]},
            {q: "2 picks are still open."}).install(monkeypatch)
    events = list(ask.run(q, fixture.USER, fixture.build(), fixture.NOW))
    done = events[-1]
    assert done["type"] == "done" and len(done["trace_id"]) == 32
    got, parent = tree(spans)
    kids = [s.name for s in sorted(got, key=lambda s: s.start_time) if parent[s.name] == "ask.question"]
    assert kids == ["ask.load_data", "agent.sql_writer", "guardrail.read_only_query", "agent.sql_writer",
                    "guardrail.read_only_query", "agent.answer_writer", "guardrail.number_check"]
    writers = [s for s in got if s.name == "agent.sql_writer"]
    assert sorted(s.attributes["reasoning_level"] for s in writers) == ["low", "medium"]
    refused = [s for s in got if s.name == "guardrail.read_only_query" and "refused" in s.attributes]
    assert len(refused) == 1 and {s.context.trace_id for s in got} == {int(done["trace_id"], 16)}
    again = list(ask.run(q, fixture.USER, fixture.build(), fixture.NOW))           # cached: no new trace id
    assert again[-1].get("cached") and "trace_id" not in again[-1]
