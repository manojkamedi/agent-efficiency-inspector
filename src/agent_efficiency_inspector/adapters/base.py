"""Adapter interface.

An adapter converts one parsed source document into raw, canonical-shaped event dicts.
It does NOT fingerprint or validate; the ingestion pipeline does that for every adapter
the same way. Adapters must never put raw content into attributes.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class Adapter(ABC):
    name: str = "adapter"
    description: str = ""

    @abstractmethod
    def can_handle(self, doc: Any) -> bool:
        """Cheap structural check on a parsed JSON document (or a list of JSONL documents)."""

    @abstractmethod
    def to_raw_events(self, doc: Any) -> Iterator[dict[str, Any]]:
        """Yield canonical-shaped dicts, one per source span or event."""

    def companion_files(self, path: Path) -> list[Path]:
        """Further files that belong to the same trace as ``path`` and are read with it."""
        return []

    def is_companion(self, path: Path, root: Path) -> bool:
        """Whether a scan of ``root`` should leave ``path`` to the file it belongs to."""
        return False


def as_docs(doc: Any) -> list[Any]:
    """JSONL files arrive as a list of documents; a single JSON document is wrapped."""
    return doc if isinstance(doc, list) else [doc]
