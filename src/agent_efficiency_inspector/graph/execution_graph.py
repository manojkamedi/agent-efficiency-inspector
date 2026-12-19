"""Incremental execution graph.

Spans arrive in any order (OpenTelemetry exports children before parents), so the graph
supports ``add`` at any time and resolves parent links lazily. Cycles in malformed input
are tolerated: traversals stop at a revisited node.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..schema.models import CanonicalEvent, EventType

TERMINAL_STATUSES = ("ok", "error", "timeout", "cancelled")


@dataclass
class Completeness:
    """Whether the trace looks finished and fully observed."""

    has_root: bool
    orphan_count: int
    terminated: bool
    reasons: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.has_root and self.orphan_count == 0 and self.terminated

    def to_dict(self) -> dict[str, Any]:
        return {
            "complete": self.complete,
            "has_root": self.has_root,
            "orphan_spans": self.orphan_count,
            "termination_observed": self.terminated,
            "reasons": list(self.reasons),
        }


class ExecutionGraph:
    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        self._events: dict[str, CanonicalEvent] = {}
        self._version = 0
        self._cache_version = -1
        self._children: dict[str, list[CanonicalEvent]] = {}
        self._sorted: list[CanonicalEvent] = []
        self._depth: dict[str, int] = {}

    # ---- construction -----------------------------------------------------------
    @classmethod
    def from_events(cls, trace_id: str, events: Iterable[CanonicalEvent]) -> ExecutionGraph:
        graph = cls(trace_id)
        for event in events:
            graph.add(event)
        return graph

    def add(self, event: CanonicalEvent) -> None:
        self._events[event.span_id] = event
        self._version += 1

    def _ensure_cache(self) -> None:
        if self._cache_version == self._version:
            return
        self._sorted = sorted(self._events.values(), key=lambda e: (e.timestamp, e.seq))
        children: dict[str, list[CanonicalEvent]] = defaultdict(list)
        for event in self._sorted:
            if event.parent_span_id and event.parent_span_id in self._events:
                children[event.parent_span_id].append(event)
        self._children = dict(children)
        self._depth = {}
        self._cache_version = self._version

    # ---- basic queries ----------------------------------------------------------
    def __len__(self) -> int:
        return len(self._events)

    def get(self, span_id: str) -> CanonicalEvent | None:
        return self._events.get(span_id)

    def sorted_events(self) -> list[CanonicalEvent]:
        self._ensure_cache()
        return self._sorted

    def children(self, span_id: str) -> list[CanonicalEvent]:
        self._ensure_cache()
        return self._children.get(span_id, [])

    def roots(self) -> list[CanonicalEvent]:
        self._ensure_cache()
        return [e for e in self._sorted if not e.parent_span_id]

    def orphans(self) -> list[CanonicalEvent]:
        self._ensure_cache()
        return [
            e for e in self._sorted if e.parent_span_id and e.parent_span_id not in self._events
        ]

    def parent(self, span_id: str) -> CanonicalEvent | None:
        event = self._events.get(span_id)
        if event is None or not event.parent_span_id:
            return None
        return self._events.get(event.parent_span_id)

    def ancestors(self, span_id: str) -> list[CanonicalEvent]:
        """Ancestors nearest first. Stops on a cycle."""
        out: list[CanonicalEvent] = []
        seen = {span_id}
        current = self.parent(span_id)
        while current is not None and current.span_id not in seen:
            out.append(current)
            seen.add(current.span_id)
            current = self.parent(current.span_id)
        return out

    def nearest_ancestor(
        self, span_id: str, predicate: Callable[[CanonicalEvent], bool]
    ) -> CanonicalEvent | None:
        for ancestor in self.ancestors(span_id):
            if predicate(ancestor):
                return ancestor
        return None

    def descendants(self, span_id: str, *, include_self: bool = False) -> list[CanonicalEvent]:
        """Descendants in timeline order. Stops on a cycle."""
        self._ensure_cache()
        out: list[CanonicalEvent] = []
        seen = {span_id}
        stack = list(reversed(self._children.get(span_id, [])))
        while stack:
            node = stack.pop()
            if node.span_id in seen:
                continue
            seen.add(node.span_id)
            out.append(node)
            stack.extend(reversed(self._children.get(node.span_id, [])))
        if include_self and span_id in self._events:
            out.insert(0, self._events[span_id])
        return sorted(out, key=lambda e: (e.timestamp, e.seq))

    def depth(self, span_id: str) -> int:
        self._ensure_cache()
        if span_id not in self._depth:
            self._depth[span_id] = len(self.ancestors(span_id))
        return self._depth[span_id]

    def agent_of(self, event: CanonicalEvent) -> str | None:
        """The event's own agent name, else the nearest ancestor's."""
        if event.agent_name:
            return event.agent_name
        for ancestor in self.ancestors(event.span_id):
            if ancestor.agent_name:
                return ancestor.agent_name
        return None

    def run_scope(self, event: CanonicalEvent) -> str:
        """Identifies the context an event lives in: its enclosing agent run, else its agent name.

        Context growth and replay only make sense inside one run. Separate invocations of the
        same agent (for example, one per delegation) do not share a context window.
        """
        run = event if event.event_type is EventType.AGENT_RUN else self.nearest_ancestor(
            event.span_id, lambda a: a.event_type is EventType.AGENT_RUN
        )
        if run is not None:
            return f"run:{run.span_id}"
        return f"agent:{self.agent_of(event)}"

    def subtree_end(self, span_id: str) -> datetime | None:
        nodes = self.descendants(span_id, include_self=True)
        return max((n.end_or_start for n in nodes), default=None)

    # ---- trace-level properties --------------------------------------------------
    def completeness(self) -> Completeness:
        roots = self.roots()
        orphans = self.orphans()
        reasons: list[str] = []
        if not roots:
            reasons.append("no root span observed")
        if orphans:
            reasons.append(f"{len(orphans)} span(s) reference a parent that was never observed")
        terminated = bool(roots) and all(
            r.end_timestamp is not None or r.status in TERMINAL_STATUSES for r in roots
        )
        if roots and not terminated:
            reasons.append("root span has no end timestamp or terminal status")
        return Completeness(bool(roots), len(orphans), terminated, reasons)

    def time_bounds(self) -> tuple[datetime, datetime] | None:
        events = self.sorted_events()
        if not events:
            return None
        return events[0].timestamp, max(e.end_or_start for e in events)

    def timeline(self) -> list[dict[str, Any]]:
        out = []
        for event in self.sorted_events():
            out.append(
                {
                    "span_id": event.span_id,
                    "event_type": event.event_type.value,
                    "agent": self.agent_of(event),
                    "label": event.tool_name or event.model_name or event.target_agent_name or event.event_type.value,
                    "start": event.timestamp.isoformat().replace("+00:00", "Z"),
                    "end": event.end_or_start.isoformat().replace("+00:00", "Z"),
                    "status": event.status,
                }
            )
        return out

    def by_type(self, *types: EventType) -> list[CanonicalEvent]:
        wanted = set(types)
        return [e for e in self.sorted_events() if e.event_type in wanted]
