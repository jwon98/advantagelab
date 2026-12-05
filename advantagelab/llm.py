"""Gemini on Vertex AI, for the card builder's agents. Structured output only: every call asks for JSON
that matches a schema, and the caller validates it again.

Authentication uses Application Default Credentials: locally `gcloud auth application-default login`,
on Cloud Run the service account. Each call returns its token counts so the cost per card can be measured.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time

from advantagelab import config

log = logging.getLogger("advantagelab.llm")
RETRYABLE_CODES = {408, 429, 500, 502, 503, 504}
_client = None
_client_lock = threading.Lock()
_slots = threading.BoundedSemaphore(max(1, config.GEMINI_MAX_CONCURRENT))
_unsupported_levels: set[str] = set()


class LLMError(Exception):
    pass


def client():
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                from google import genai
                from google.genai import types

                _client = genai.Client(vertexai=True, project=config.project_id(),
                                       location=config.GOOGLE_CLOUD_LOCATION,
                                       http_options=types.HttpOptions(timeout=90_000))
    return _client


def _status(exc: Exception) -> int | None:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def _retryable(exc: Exception) -> bool:
    if _status(exc) in RETRYABLE_CODES:
        return True
    msg = str(exc)
    return any(s in msg for s in ("RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED", "overloaded")) or \
        exc.__class__.__name__ in ("ReadTimeout", "ConnectTimeout", "RemoteProtocolError", "ConnectError")


def with_retries(fn, attempts: int = 6):
    """One request with a cap on concurrent calls and exponential backoff with jitter (429s included)."""
    delay = 1.5
    for attempt in range(1, attempts + 1):
        with _slots:
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001
                if attempt == attempts or not _retryable(exc):
                    raise
                log.warning("Gemini %s (attempt %d/%d), retrying in ~%.0fs",
                            _status(exc) or exc.__class__.__name__, attempt, attempts, delay)
        time.sleep(delay * random.uniform(0.7, 1.3))
        delay = min(delay * 2, 30)
    raise RuntimeError("unreachable")


def _is_thinking_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "thinking" in msg and (_status(exc) == 400 or "invalid" in msg or "not supported" in msg)


def _usage(resp) -> dict:
    u = getattr(resp, "usage_metadata", None)
    get = (lambda name: getattr(u, name, None) or 0) if u else (lambda name: 0)
    return {"input": get("prompt_token_count"), "output": get("candidates_token_count"),
            "thinking": get("thoughts_token_count")}


def _strip_fences(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    return re.sub(r"\s*```$", "", text)


def generate_json(prompt: str, schema: dict, system: str | None = None, thinking: str | None = None,
                  timeout_ms: int | None = None) -> tuple[dict, dict]:
    """(parsed JSON, usage). `thinking` is the reasoning level for this step (low, medium, ...).
    `timeout_ms` caps one request for steps a person is waiting on: a stuck call is retried instead.
    Each call is a span in the trace, with its model, reasoning level and tokens."""
    from advantagelab import tracing

    with tracing.span("gemini.generate_json", reasoning_level=thinking or config.GEMINI_THINKING,
                      prompt_chars=len(prompt)) as s:
        out, usage = _generate_json(prompt, schema, system, thinking, timeout_ms)
        tracing.tokens(s, usage)
        return out, usage


def _generate_json(prompt: str, schema: dict, system: str | None, thinking: str | None,
                   timeout_ms: int | None) -> tuple[dict, dict]:
    from google.genai import types

    t0 = time.time()
    base = types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json",
                                       response_json_schema=schema,
                                       http_options=types.HttpOptions(timeout=timeout_ms) if timeout_ms else None)
    level = thinking or config.GEMINI_THINKING
    resp = None
    try:
        if level and level != "off" and level not in _unsupported_levels:
            cfg = base.model_copy(update={"thinking_config": types.ThinkingConfig(thinking_level=level)})
            try:
                resp = with_retries(lambda: client().models.generate_content(
                    model=config.GEMINI_MODEL, contents=prompt, config=cfg))
            except Exception as exc:  # noqa: BLE001
                if not _is_thinking_error(exc):
                    raise
                _unsupported_levels.add(level)
                log.warning("Model rejected thinking_level=%s; trying without it", level)
        if resp is None:
            resp = with_retries(lambda: client().models.generate_content(
                model=config.GEMINI_MODEL, contents=prompt, config=base))
    except Exception as exc:  # noqa: BLE001
        raise LLMError(f"Gemini request failed ({exc.__class__.__name__}: {str(exc)[:200]})") from exc
    usage = {**_usage(resp), "seconds": round(time.time() - t0, 2), "thinking_level": level,
             "model": config.GEMINI_MODEL}
    try:
        return json.loads(_strip_fences(resp.text or "")), usage
    except (ValueError, TypeError) as exc:
        raise LLMError("the model returned malformed JSON") from exc


def grounded_text(prompt: str, system: str | None = None, thinking: str | None = "low",
                  timeout_ms: int | None = None) -> tuple[str, list[dict], dict]:
    """Plain text answered with Google Search grounding: (text, sources [{title, url}], usage).
    usage["search_html"] is the Search suggestions chip Google's terms require showing with the result.
    Kept apart from the JSON calls, so the search results can be shown with their sources and the next
    step's structured output never depends on a tool call."""
    from google.genai import types

    from advantagelab import tracing

    with tracing.span("gemini.grounded_search", reasoning_level=thinking) as s:
        text, sources, usage = _grounded_text(prompt, system, thinking, timeout_ms)
        tracing.tokens(s, usage)
        tracing.set(s, search_queries=usage.get("search_queries"), sources=len(sources))
        return text, sources, usage


def _grounded_text(prompt, system, thinking, timeout_ms):
    from google.genai import types

    t0 = time.time()
    cfg = types.GenerateContentConfig(system_instruction=system,
                                      tools=[types.Tool(google_search=types.GoogleSearch())],
                                      http_options=types.HttpOptions(timeout=timeout_ms) if timeout_ms else None)
    if thinking and thinking != "off" and thinking not in _unsupported_levels:
        cfg = cfg.model_copy(update={"thinking_config": types.ThinkingConfig(thinking_level=thinking)})
    try:
        resp = with_retries(lambda: client().models.generate_content(model=config.GEMINI_MODEL, contents=prompt,
                                                                     config=cfg))
    except Exception as exc:  # noqa: BLE001
        raise LLMError(f"Grounded search failed ({exc.__class__.__name__}: {str(exc)[:200]})") from exc
    sources, seen, queries, html = [], set(), [], ""
    try:
        meta = resp.candidates[0].grounding_metadata
        queries = list(getattr(meta, "web_search_queries", None) or []) if meta else []
        sep = getattr(meta, "search_entry_point", None) if meta else None
        html = (getattr(sep, "rendered_content", None) or "") if sep else ""
        for chunk in (meta.grounding_chunks or []) if meta else []:
            web = getattr(chunk, "web", None)
            if web and web.uri and web.uri not in seen:
                seen.add(web.uri)
                sources.append({"title": web.title or web.domain or "Source", "url": web.uri})
    except (AttributeError, IndexError):
        pass
    usage = {**_usage(resp), "seconds": round(time.time() - t0, 2), "thinking_level": thinking,
             "model": config.GEMINI_MODEL, "search_queries": len(queries),
             "search_html": html[:20_000]}     # Google's "Search suggestions" chip: shown wherever the result is
    return (resp.text or "").strip(), sources[:6], usage
