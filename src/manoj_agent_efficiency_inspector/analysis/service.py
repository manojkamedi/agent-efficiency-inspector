"""High-level helpers: analyze files, directories and in-memory events."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config.settings import Settings
from ..ingestion import EventPipeline, IngestResult, ingest_path
from ..normalization import DataQuality, Normalizer
from .analyzer import Analyzer, TraceAnalysis


@dataclass
class BatchResult:
    analyses: list[TraceAnalysis] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    quality: DataQuality = field(default_factory=DataQuality)


def make_pipeline(settings: Settings, *, validate: bool = True) -> EventPipeline:
    return EventPipeline(Normalizer(settings.normalizer), validate=validate)


def analyze_path(
    path: str | Path,
    settings: Settings | None = None,
    *,
    adapter: str | None = None,
    validate: bool = True,
) -> BatchResult:
    """Analyze a trace file, or every trace file in a directory."""
    settings = settings or Settings()
    analyzer = Analyzer(settings)
    results: list[IngestResult] = ingest_path(path, make_pipeline(settings, validate=validate), adapter)
    batch = BatchResult()
    for ingested in results:
        batch.quality.merge(ingested.quality)
        if ingested.adapter == "unrecognized":
            batch.skipped.append(f"{ingested.path}: {'; '.join(ingested.quality.rendered_notes())}")
            continue
        for bundle in ingested.traces:
            batch.analyses.append(analyzer.analyze_bundle(bundle))
    return batch


def analyze_raw_events(
    raw_events: Iterable[Mapping[str, Any]],
    settings: Settings | None = None,
    *,
    validate: bool = True,
) -> list[TraceAnalysis]:
    """Analyze canonical-shaped dicts already in memory (one analysis per trace_id)."""
    settings = settings or Settings()
    bundles = make_pipeline(settings, validate=validate).build_bundles(raw_events, source="memory")
    analyzer = Analyzer(settings)
    return [analyzer.analyze_bundle(b) for b in bundles]
