"""Small helpers shared by rule implementations."""

from __future__ import annotations

from collections.abc import Sequence

from ..schema.models import CanonicalEvent


def short(fingerprint: str | None, width: int = 8) -> str:
    return (fingerprint or "n/a")[:width]


def seconds_between(earlier: CanonicalEvent, later: CanonicalEvent) -> float:
    return (later.timestamp - earlier.end_or_start).total_seconds()


def gaps(events: Sequence[CanonicalEvent]) -> list[float]:
    return [seconds_between(a, b) for a, b in zip(events, events[1:], strict=False)]


def backoff_growing(events: Sequence[CanonicalEvent], growth: float) -> bool:
    """True if the waits between attempts grow by at least ``growth`` each time."""
    waits = gaps(events)
    if len(waits) < 2 or waits[0] <= 0:
        return False
    return all(later >= earlier * growth for earlier, later in zip(waits, waits[1:], strict=False))


def label(event: CanonicalEvent) -> str:
    return event.tool_name or event.model_name or event.target_agent_name or event.event_type.value


def fmt_seconds(values: Sequence[float]) -> str:
    return ", ".join(f"{v:.2f}s" for v in values)
