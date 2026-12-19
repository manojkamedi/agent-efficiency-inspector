"""Meaningful state transitions.

A *meaningful state transition* is one of:

``state_change``  the task state fingerprint of an agent differs from the last one that agent
                  reported (the first observation is not a change);
``completion``    the task completion status becomes ``completed``;
``novel_result``  a successful tool or retrieval call returns a result fingerprint that has
                  not appeared earlier in the trace;
``validated``     a validation event succeeds.

LLM output alone is never progress: a model can produce different text on every call
without moving the task forward.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..graph.execution_graph import ExecutionGraph
from ..schema.models import EventType


@dataclass(frozen=True)
class Transition:
    span_id: str
    timestamp: datetime
    kind: str


class ProgressTracker:
    def __init__(self, graph: ExecutionGraph) -> None:
        self.transitions: list[Transition] = []
        self.has_telemetry = False
        last_state: dict[str, str] = {}
        seen_results: set[str] = set()
        completed = False
        for event in graph.sorted_events():
            when = event.end_or_start
            if event.state_fingerprint is not None:
                self.has_telemetry = True
                scope = graph.agent_of(event) or "<trace>"
                previous = last_state.get(scope)
                if previous is not None and previous != event.state_fingerprint:
                    self.transitions.append(Transition(event.span_id, when, "state_change"))
                last_state[scope] = event.state_fingerprint
            if event.task_completion_status == "completed" and not completed:
                completed = True
                self.transitions.append(Transition(event.span_id, when, "completion"))
            if event.is_tool_like and event.tool_result_fingerprint is not None:
                self.has_telemetry = True
                succeeded = event.status not in ("error", "timeout")
                if succeeded and event.tool_result_fingerprint not in seen_results:
                    seen_results.add(event.tool_result_fingerprint)
                    self.transitions.append(Transition(event.span_id, when, "novel_result"))
            if event.event_type is EventType.VALIDATION and event.status == "ok":
                self.transitions.append(Transition(event.span_id, when, "validated"))
        self.transitions.sort(key=lambda t: t.timestamp)

    def count(self) -> int:
        return len(self.transitions)

    def count_between(self, start: datetime, end: datetime) -> int:
        """Transitions with ``start < timestamp <= end``."""
        return sum(1 for t in self.transitions if start < t.timestamp <= end)
