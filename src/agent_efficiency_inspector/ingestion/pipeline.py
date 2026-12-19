"""Validate, normalize and de-duplicate raw events into per-trace bundles."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ..normalization import DataQuality, NormalizationError, Normalizer
from ..schema import CanonicalEvent, EventValidator


@dataclass
class TraceBundle:
    """All normalized events of one trace, plus how clean the input was."""

    trace_id: str
    events: list[CanonicalEvent]
    quality: DataQuality = field(default_factory=DataQuality)
    source: str | None = None
    adapter: str = "canonical"


def merge_duplicate(existing: CanonicalEvent, incoming: CanonicalEvent, quality: DataQuality) -> None:
    """Fold a repeated span into the first copy. Identical copies are simply dropped."""
    if existing.to_dict() == incoming.to_dict():
        quality.duplicates_dropped += 1
        return
    filled = False
    for key, value in incoming.__dict__.items():
        if key in ("seq", "attributes", "source"):
            continue
        current = getattr(existing, key)
        if value is not None and value not in ([], {}) and (current is None or current in ([], {})):
            setattr(existing, key, value)
            filled = True
    quality.duplicates_merged += 1
    quality.note(
        "conflicting duplicate span_id: first copy kept"
        + ("; missing fields filled from later copy" if filled else "")
    )


class EventPipeline:
    """Shared by offline ingestion and the live monitor so both normalize identically."""

    def __init__(self, normalizer: Normalizer | None = None, *, validate: bool = True) -> None:
        self.normalizer = normalizer or Normalizer()
        self._validator = EventValidator() if validate else None

    def process_one(
        self, raw: Mapping[str, Any], quality: DataQuality, *, source: str | None, seq: int
    ) -> CanonicalEvent | None:
        """Return one normalized event, or None (and a quality note) if it is unusable."""
        if self._validator is not None:
            problem = self._validator.problem(raw)
            if problem is not None:
                quality.invalid_events += 1
                quality.note(f"schema violation, event skipped: {problem}")
                return None
        try:
            result = self.normalizer.normalize(raw, source=source, seq=seq)
        except NormalizationError as exc:
            quality.invalid_events += 1
            quality.note(f"event skipped: {exc}")
            return None
        except (ArithmeticError, AttributeError, TypeError, ValueError) as exc:
            # Out-of-range timestamps, lone surrogates and the like: one bad event must not stop
            # the batch. Only the error type is noted, because messages can quote the value.
            quality.invalid_events += 1
            quality.note(f"event skipped: unusable value ({type(exc).__name__})")
            return None
        for note in result.notes:
            quality.note(note)
        if result.assumed_utc:
            quality.naive_timestamps += 1
            quality.note("timestamp without timezone assumed to be UTC")
        return result.event

    def build_bundles(
        self,
        raw_events: Iterable[Mapping[str, Any]],
        *,
        source: str | None = None,
        adapter: str = "canonical",
        file_quality: DataQuality | None = None,
    ) -> list[TraceBundle]:
        by_trace: dict[str, dict[str, CanonicalEvent]] = defaultdict(dict)
        quality_by_trace: dict[str, DataQuality] = defaultdict(DataQuality)
        orphan_quality = file_quality or DataQuality()
        for seq, raw in enumerate(raw_events):
            trace_hint = str(raw.get("trace_id") or "")
            quality = quality_by_trace[trace_hint] if trace_hint else orphan_quality
            event = self.process_one(raw, quality, source=source, seq=seq)
            if event is None:
                continue
            bucket = by_trace[event.trace_id]
            existing = bucket.get(event.span_id)
            if existing is None:
                bucket[event.span_id] = event
            else:
                merge_duplicate(existing, event, quality_by_trace[event.trace_id])
        bundles = []
        for trace_id, events_by_span in by_trace.items():
            quality = quality_by_trace[trace_id]
            if file_quality is not None:
                quality.merge(file_quality)
            ordered = sorted(events_by_span.values(), key=lambda e: (e.timestamp, e.seq))
            bundles.append(TraceBundle(trace_id, ordered, quality, source, adapter))
        return bundles
