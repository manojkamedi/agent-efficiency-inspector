"""Shared, lazily computed analysis state handed to every rule."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
from typing import Any

from ..accounting.tokens import TokenLedger, build_ledger
from ..graph.delegation import Delegation, extract_delegations
from ..graph.execution_graph import Completeness, ExecutionGraph
from ..graph.retries import RetryReconstruction, reconstruct_retries
from ..schema.models import CanonicalEvent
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
