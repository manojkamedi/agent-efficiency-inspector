"""Alerts raised by the live monitor, and simple sinks to receive them."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TextIO

from ..reporting.formatting import escape_json_commands, neutralize_ci_commands

AlertSink = Callable[["Alert"], None]


@dataclass
class Alert:
    """One notification. ``status`` is ``provisional`` until the trace is finalized and complete.

    ``latency_ms`` is the time from the ingestion of the newest span that is part of the finding
    to the moment this alert was produced. It includes the monitor's evaluation batching.
    """

    kind: str  # new_finding | updated_finding | finalized
    trace_id: str
    rule_id: str
    finding_id: str
    severity: str
    confidence: float
    status: str
    message: str
    span_ids: list[str] = field(default_factory=list)
    avoidable_tokens_so_far: int = 0
    avoidable_cost_so_far: float | None = None
    currency: str | None = None
    events_seen: int = 0
    emitted_at: str = ""
    latency_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def format_line(self) -> str:
        cost = f", {self.currency} {self.avoidable_cost_so_far:.6f}" if self.avoidable_cost_so_far is not None else ""
        return (
            f"[{self.severity.upper():8}] {self.kind:15} {self.rule_id} trace={self.trace_id} {self.status} "
            f"confidence={self.confidence:.2f} avoidable~{self.avoidable_tokens_so_far} tokens{cost} :: {self.message}"
        )


class StdoutSink:
    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream or sys.stdout
        self._lock = threading.Lock()

    def __call__(self, alert: Alert) -> None:
        with self._lock:
            print(neutralize_ci_commands(alert.format_line()), file=self._stream, flush=True)


class JsonlSink:
    """Append one JSON object per alert to a file (local only)."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def __call__(self, alert: Alert) -> None:
        with self._lock, self._path.open("a", encoding="utf-8") as handle:
            handle.write(escape_json_commands(json.dumps(alert.to_dict())) + "\n")


class ListSink:
    """Collects alerts in memory; used by tests and the benchmark."""

    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def __call__(self, alert: Alert) -> None:
        self.alerts.append(alert)
