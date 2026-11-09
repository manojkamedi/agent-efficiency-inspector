"""Adapter for the canonical trace format (JSON document, JSON array, or JSONL events)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .base import Adapter, as_docs

_TOP_LEVEL_DEFAULTS = (
    "trace_id",
    "workflow_id",
    "session_id",
    "framework_name",
    "model_provider",
    "schema_version",
)


def _looks_like_event(item: Any) -> bool:
    return isinstance(item, dict) and "event_type" in item and "span_id" in item


class CanonicalAdapter(Adapter):
    name = "canonical"
    description = "Canonical JSON/JSONL: {events: [...]}, a JSON array of events, or one event per line."

    def can_handle(self, doc: Any) -> bool:
        for item in as_docs(doc):
            if isinstance(item, dict) and isinstance(item.get("events"), list):
                return True
            if isinstance(item, dict) and isinstance(item.get("traces"), list):
                return True
            if _looks_like_event(item):
                return True
        return False

    def to_raw_events(self, doc: Any) -> Iterator[dict[str, Any]]:
        for item in as_docs(doc):
            yield from self._from_item(item)

    def _from_item(self, item: Any) -> Iterator[dict[str, Any]]:
        if not isinstance(item, dict):
            return
        if isinstance(item.get("traces"), list):
            for sub in item["traces"]:
                yield from self._from_item(sub)
            return
        if isinstance(item.get("events"), list):
            defaults = {k: item[k] for k in _TOP_LEVEL_DEFAULTS if item.get(k) is not None}
            for event in item["events"]:
                if isinstance(event, dict):
                    merged = dict(defaults)
                    merged.update({k: v for k, v in event.items() if v is not None or k in event})
                    yield merged
            return
        if _looks_like_event(item):
            yield dict(item)
