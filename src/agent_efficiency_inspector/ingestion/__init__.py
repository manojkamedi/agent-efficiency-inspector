"""Ingestion: file readers and the shared event pipeline."""

from .loader import IngestError, IngestResult, ingest_file, ingest_path
from .pipeline import EventPipeline, TraceBundle, merge_duplicate

__all__ = [
    "EventPipeline",
    "IngestError",
    "IngestResult",
    "TraceBundle",
    "ingest_file",
    "ingest_path",
    "merge_duplicate",
]
