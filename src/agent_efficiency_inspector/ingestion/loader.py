"""Read trace files (JSON, JSONL, directories) into trace bundles."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..adapters import ADAPTERS, Adapter, as_docs, detect_adapter, get_adapter
from ..logging_utils import event as log_event
from ..normalization import DataQuality
from .pipeline import EventPipeline, TraceBundle

log = logging.getLogger(__name__)
TRACE_SUFFIXES = (".json", ".jsonl", ".ndjson")


class IngestError(Exception):
    """The input could not be read or its format was not recognized."""


@dataclass
class IngestResult:
    path: Path
    adapter: str
    traces: list[TraceBundle] = field(default_factory=list)
    quality: DataQuality = field(default_factory=DataQuality)


def read_documents(path: Path, quality: DataQuality) -> Any:
    """Parse a file into one JSON document, or a list of documents for JSONL."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise IngestError(f"{path}: not valid UTF-8") from None
    suffix = path.suffix.lower()
    if suffix not in (".jsonl", ".ndjson"):
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            pass  # may be JSONL saved with a .json extension
    docs: list[Any] = []
    # Not splitlines(): it also breaks at U+2028 and others, which JSON strings may contain.
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            docs.append(json.loads(line))
        except (ValueError, RecursionError):
            quality.invalid_events += 1
            quality.note(f"invalid JSON on line {number} skipped")
    if not docs:
        raise IngestError(f"{path}: no valid JSON found")
    return docs


def ingest_file(path: str | Path, pipeline: EventPipeline, adapter_name: str | None = None) -> IngestResult:
    file_path = Path(path)
    if not file_path.is_file():
        raise IngestError(f"{file_path}: file not found")
    quality = DataQuality()
    doc = read_documents(file_path, quality)
    adapter: Adapter | None = get_adapter(adapter_name) if adapter_name else detect_adapter(doc)
    if adapter is None:
        raise IngestError(
            f"{file_path}: unrecognized trace format. Supported: canonical JSON/JSONL, "
            "OTLP/JSON, OpenAI Agents SDK export, Claude Code session. See docs/architecture.md."
        )
    companions = adapter.companion_files(file_path)
    if companions:
        doc = list(as_docs(doc))
    for companion in companions:
        try:
            doc.extend(as_docs(read_documents(companion, quality)))
        except (IngestError, OSError) as exc:
            quality.note(f"{companion.name} skipped: {type(exc).__name__}")
    bundles = pipeline.build_bundles(
        adapter.to_raw_events(doc), source=str(file_path), adapter=adapter.name, file_quality=quality
    )
    events = sum(len(b.events) for b in bundles)
    log_event(log, logging.INFO, "file ingested", path=str(file_path), adapter=adapter.name, traces=len(bundles), events=events, unreadable_lines=quality.invalid_events)
    return IngestResult(file_path, adapter.name, bundles, quality)


def iter_trace_files(path: Path) -> Iterator[Path]:
    if path.is_file():
        yield path
        return
    for candidate in sorted(path.rglob("*")):
        if candidate.is_file() and candidate.suffix.lower() in TRACE_SUFFIXES:
            if any(adapter.is_companion(candidate, path) for adapter in ADAPTERS):
                continue
            yield candidate


def ingest_path(
    path: str | Path, pipeline: EventPipeline | None = None, adapter_name: str | None = None
) -> list[IngestResult]:
    """Ingest one file or every trace file under a directory.

    In directory mode, files in an unrecognized format are skipped with a note on the
    returned results rather than aborting the batch.
    """
    root = Path(path)
    if not root.exists():
        raise IngestError(f"{root}: path not found")
    pipeline = pipeline or EventPipeline()
    if root.is_file():
        return [ingest_file(root, pipeline, adapter_name)]
    results: list[IngestResult] = []
    for file_path in iter_trace_files(root):
        try:
            results.append(ingest_file(file_path, pipeline, adapter_name))
        except IngestError as exc:
            log_event(log, logging.WARNING, "file skipped", path=str(file_path), reason=str(exc))
            skipped = IngestResult(file_path, "unrecognized")
            skipped.quality.note(f"skipped: {exc}")
            results.append(skipped)
    if not results:
        raise IngestError(f"{root}: no .json, .jsonl or .ndjson files found")
    return results
