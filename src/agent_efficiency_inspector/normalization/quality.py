"""Data-quality bookkeeping shared by ingestion, analysis and reports."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

MAX_NOTES = 40


@dataclass
class DataQuality:
    """Counters and notes describing how trustworthy the input was."""

    invalid_events: int = 0
    duplicates_dropped: int = 0
    duplicates_merged: int = 0
    naive_timestamps: int = 0
    notes: list[str] = field(default_factory=list)
    counters: Counter[str] = field(default_factory=Counter)

    def note(self, message: str) -> None:
        self.counters[message] += 1
        if message not in self.notes and len(self.notes) < MAX_NOTES:
            self.notes.append(message)

    def merge(self, other: DataQuality) -> None:
        self.invalid_events += other.invalid_events
        self.duplicates_dropped += other.duplicates_dropped
        self.duplicates_merged += other.duplicates_merged
        self.naive_timestamps += other.naive_timestamps
        self.counters.update(other.counters)
        for note in other.notes:
            if note not in self.notes and len(self.notes) < MAX_NOTES:
                self.notes.append(note)

    def rendered_notes(self) -> list[str]:
        out = []
        for note in self.notes:
            count = self.counters.get(note, 1)
            out.append(f"{note} (x{count})" if count > 1 else note)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "invalid_events": self.invalid_events,
            "duplicates_dropped": self.duplicates_dropped,
            "duplicates_merged": self.duplicates_merged,
            "naive_timestamps_assumed_utc": self.naive_timestamps,
            "notes": self.rendered_notes(),
        }
