"""Shared, lazily computed analysis state handed to every rule."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
from functools import cached_property
from typing import Any

from ..accounting.tokens import TokenLedger, build_ledger
from ..graph.delegation import Delegation, extract_delegations
from ..graph.execution_graph import Completeness, ExecutionGraph
from ..graph.retries import RetryReconstruction, reconstruct_retries
from ..schema.models import CanonicalEvent, EventType
from ..scoring.progress import ProgressTracker
from ..scoring.replay import DEFAULT_REPLAY_KINDS, ReplayStats, compute_replay


class DetectionContext:
    """One trace, with each derived structure computed once and shared across rules."""

    def __init__(
        self,
        graph: ExecutionGraph,
        rule_overrides: Mapping[str, Mapping[str, Any]] | None = None,
        replay_kinds: tuple[str, ...] = DEFAULT_REPLAY_KINDS,
    ) -> None:
        self.graph = graph
        self.trace_id = graph.trace_id
        self._overrides = rule_overrides or {}
        self._replay_kinds = replay_kinds

    # ---- configuration ----------------------------------------------------------------
    def override(self, rule_id: str) -> dict[str, Any]:
        return dict(self._overrides.get(rule_id, {}))

    # ---- derived structures -------------------------------------------------------------
    @cached_property
    def events(self) -> list[CanonicalEvent]:
        return self.graph.sorted_events()

    @cached_property
    def ledger(self) -> TokenLedger:
        return build_ledger(self.graph)

    @cached_property
    def llm_calls(self) -> list[CanonicalEvent]:
        return self.ledger.leaf_llm_calls

    @cached_property
    def tool_calls(self) -> list[CanonicalEvent]:
        return [e for e in self.events if e.is_tool_like]

    @cached_property
    def progress(self) -> ProgressTracker:
        return ProgressTracker(self.graph)

    @cached_property
    def delegations(self) -> list[Delegation]:
        return extract_delegations(self.graph)

    @cached_property
    def retries(self) -> RetryReconstruction:
        return reconstruct_retries(self.graph)

    @cached_property
    def replay(self) -> ReplayStats:
        return compute_replay(self.graph, self.llm_calls, self._replay_kinds)

    @cached_property
    def completeness(self) -> Completeness:
        return self.graph.completeness()

    @cached_property
    def accounted_ids(self) -> set[str]:
        return self.ledger.accounted_ids

    # ---- helpers ---------------------------------------------------------------------------
    def agent_of(self, event: CanonicalEvent) -> str | None:
        return self.graph.agent_of(event)

    # Both lookups run once per duplicate tool call, so they search sorted lists instead of scanning.
    @cached_property
    def _llm_calls_by_agent(self) -> dict[str | None, tuple[list[datetime], list[CanonicalEvent]]]:
        out: dict[str | None, tuple[list[datetime], list[CanonicalEvent]]] = defaultdict(lambda: ([], []))
        for call in self.llm_calls:
            times, calls = out[self.agent_of(call)]
            times.append(call.timestamp)
            calls.append(call)
        return dict(out)

    @cached_property
    def _llm_times_by_run(self) -> dict[str, list[datetime]]:
        out: dict[str, list[datetime]] = defaultdict(list)
        for call in self.llm_calls:
            out[self.graph.run_scope(call)].append(call.timestamp)
        return dict(out)

    @cached_property
    def _tool_work_by_run(self) -> dict[str, tuple[list[datetime], list[str]]]:
        out: dict[str, tuple[list[datetime], list[str]]] = defaultdict(lambda: ([], []))
        for event in self.events:
            if event.is_tool_like or event.event_type is EventType.DELEGATION:
                times, ids = out[self.graph.run_scope(event)]
                times.append(event.timestamp)
                ids.append(event.span_id)
        return dict(out)

    def last_llm_call_between(self, agent: str | None, start: datetime, end: datetime) -> CanonicalEvent | None:
        """The agent's last model call that began between two moments, both included."""
        times, calls = self._llm_calls_by_agent.get(agent, ([], []))
        index = bisect_right(times, end) - 1
        return calls[index] if index >= 0 and times[index] >= start else None

    def tool_calls_issued_by(self, call: CanonicalEvent) -> set[str]:
        """Tool calls and delegations of the same agent run between a model call and the next one."""
        scope = self.graph.run_scope(call)
        llm_times = self._llm_times_by_run.get(scope, [])
        times, ids = self._tool_work_by_run.get(scope, ([], []))
        following = bisect_right(llm_times, call.timestamp)
        end = bisect_left(times, llm_times[following]) if following < len(llm_times) else len(times)
        return set(ids[bisect_left(times, call.timestamp) : end])

    def usage_spans(self, span_ids: list[str]) -> list[str]:
        """Restrict ids to spans that carry their own countable usage, expanding containers."""
        out: list[str] = []
        seen: set[str] = set()
        for span_id in span_ids:
            candidates = (
                [span_id]
                if span_id in self.accounted_ids
                else [e.span_id for e in self.graph.descendants(span_id) if e.span_id in self.accounted_ids]
            )
            for candidate in candidates:
                if candidate not in seen:
                    seen.add(candidate)
                    out.append(candidate)
        return out
