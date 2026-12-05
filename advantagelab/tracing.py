"""Tracing with OpenTelemetry, exported to Google Cloud Trace.

One collector run, or one Ask question, becomes one trace: a tree of timed spans. In Cloud Trace the
collector's trace shows the scouts running side by side (the parallel fan-out), the Risk Manager, each
Forecaster game, and each card's Trend agent, Advocate, Skeptic and Editor in turn (generator and critic).
Every Gemini call is a span with its model, reasoning level and token counts, so cost and latency can be
read per agent.

Off unless TRACING=on (set on the Cloud Run service and job). When off, every span is OpenTelemetry's
no-op span, so the code paths are the same in tests and on a laptop.

Threads: OpenTelemetry keeps the current span in a context variable, which a thread pool doesn't carry
over. wrap(fn) captures the caller's context and attaches it inside the worker, so a scout's span is a
child of the fan-out span. Streaming responses step a generator across threads, so the Ask code starts
its spans with an explicit parent (start / use) instead of relying on the current context there.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry import trace

from advantagelab import config

log = logging.getLogger("advantagelab.tracing")
_provider = None
tracer = trace.get_tracer("advantagelab")


def setup(service: str) -> bool:
    """Send spans to Cloud Trace when TRACING=on. Safe to call more than once. Returns True if on."""
    global _provider
    if _provider is not None:
        return True
    if config.TRACING != "on":
        return False
    try:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": service}))
        provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter(project_id=config.project_id())))
        trace.set_tracer_provider(provider)
        _provider = provider
        log.info("Tracing to Cloud Trace as %s", service)
        return True
    except Exception as exc:  # noqa: BLE001  tracing must never stop the app
        log.warning("Tracing is off: %s", exc)
        return False


def _attrs(attrs: dict) -> dict:
    """OpenTelemetry takes str, bool, int, float (or lists of them). Drop None, stringify the rest."""
    out = {}
    for k, v in attrs.items():
        if v is None:
            continue
        out[k] = v if isinstance(v, (str, bool, int, float)) else str(v)[:500]
    return out


@contextmanager
def span(name: str, **attrs):
    """A child of the current span (or a new trace). Exceptions are recorded on the span and re-raised."""
    with tracer.start_as_current_span(name, attributes=_attrs(attrs)) as s:
        yield s


def set(s, **attrs) -> None:  # noqa: A001  reads well at call sites: tracing.set(span, tokens=...)
    try:
        s.set_attributes(_attrs(attrs))
    except Exception:  # noqa: BLE001
        pass


def tokens(s, usage: dict | None) -> None:
    """A Gemini call's usage on its span."""
    u = usage or {}
    set(s, **{"gen_ai.request.model": u.get("model"), "gen_ai.usage.input_tokens": u.get("input"),
              "gen_ai.usage.output_tokens": u.get("output"), "gen_ai.usage.thinking_tokens": u.get("thinking"),
              "reasoning_level": u.get("thinking_level"), "seconds": u.get("seconds")})


def wrap(fn):
    """fn, run in another thread with the caller's current span as its parent."""
    ctx = otel_context.get_current()

    def run(*args, **kwargs):
        token = otel_context.attach(ctx)
        try:
            return fn(*args, **kwargs)
        finally:
            otel_context.detach(token)
    return run


def start(name: str, parent=None, **attrs):
    """A span that the caller ends itself (span.end()), with an explicit parent span or a new trace."""
    ctx = trace.set_span_in_context(parent) if parent is not None else None
    return tracer.start_span(name, context=ctx, attributes=_attrs(attrs))


@contextmanager
def use(s):
    """Make `s` the current span for a block that doesn't cross a generator yield."""
    token = otel_context.attach(trace.set_span_in_context(s))
    try:
        yield s
    finally:
        otel_context.detach(token)


@contextmanager
def child(name: str, parent, **attrs):
    """A span under an explicit parent, current for the block (which must not yield across threads)."""
    s = start(name, parent, **attrs)
    try:
        with use(s):
            yield s
    except Exception as exc:
        s.record_exception(exc)
        raise
    finally:
        s.end()


def trace_id(s=None) -> str | None:
    """The hex trace id of `s` (or the current span) when it's being recorded, else None."""
    s = s or trace.get_current_span()
    ctx = s.get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid and s.is_recording() else None


def flush(timeout_ms: int = 5000) -> None:
    """Send pending spans now. Cloud Run only gives CPU during a request, and a job exits at the end."""
    if _provider is not None:
        try:
            _provider.force_flush(timeout_ms)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not flush spans: %s", exc)
