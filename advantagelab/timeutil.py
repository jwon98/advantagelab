"""Timestamps are ISO 8601 strings in UTC with a trailing Z, e.g. "2026-12-04T15:00:00Z"."""

from __future__ import annotations

from datetime import datetime, timezone


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def minutes_between(earlier: str | datetime, later: str | datetime) -> float:
    a = parse(earlier) if isinstance(earlier, str) else earlier
    b = parse(later) if isinstance(later, str) else later
    return (b - a).total_seconds() / 60
