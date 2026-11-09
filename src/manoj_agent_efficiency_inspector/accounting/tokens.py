"""Token accounting over an execution graph.

Which events count? A span's usage is counted only when no usage-bearing span sits below
it. OpenTelemetry instrumentations commonly put aggregate usage on agent spans and on
retry-wrapper spans as well as on the underlying LLM call, so summing everything would
double count. Counting the leaf-most usage-bearing spans does not.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..graph.execution_graph import ExecutionGraph
from ..schema.models import CanonicalEvent


@dataclass
class UsageTotals:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_input_tokens: int = 0
    reasoning_tokens: int = 0
    llm_requests: int = 0
    calls_missing_input: int = 0
    calls_missing_output: int = 0
    reasoning_reported_calls: int = 0

    @property
    def complete(self) -> bool:
        return self.calls_missing_input == 0 and self.calls_missing_output == 0

    def add(self, event: CanonicalEvent) -> None:
        if event.input_tokens is None:
            self.calls_missing_input += 1
        else:
            self.input_tokens += event.input_tokens
            self.cached_input_tokens += event.cached_input_tokens or 0
            self.cache_write_input_tokens += event.cache_write_input_tokens or 0
        if event.output_tokens is None:
            self.calls_missing_output += 1
        else:
            self.output_tokens += event.output_tokens
        if event.reasoning_tokens is not None:
            self.reasoning_tokens += event.reasoning_tokens
            self.reasoning_reported_calls += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_input_tokens": self.cache_write_input_tokens,
            "reasoning_tokens": self.reasoning_tokens if self.reasoning_reported_calls else None,
            "llm_requests": self.llm_requests,
            "calls_missing_input_usage": self.calls_missing_input,
            "calls_missing_output_usage": self.calls_missing_output,
            "usage_complete": self.complete,
        }


@dataclass
class TokenLedger:
    """Per-trace accounting result."""

    graph: ExecutionGraph
    accounted: list[CanonicalEvent] = field(default_factory=list)
    leaf_llm_calls: list[CanonicalEvent] = field(default_factory=list)
    ignored_aggregate_usage: list[str] = field(default_factory=list)

    @property
    def accounted_ids(self) -> set[str]:
        return {e.span_id for e in self.accounted}

    def totals(self, events: list[CanonicalEvent] | None = None) -> UsageTotals:
        totals = UsageTotals()
        for event in events if events is not None else self.accounted:
            totals.add(event)
        totals.llm_requests = len(self.leaf_llm_calls) if events is None else sum(
            1 for e in events if e.is_llm
        )
        return totals

    def by_key(self, key: str) -> dict[str, UsageTotals]:
        """Group totals by ``model`` or ``agent``."""
        groups: dict[str, list[CanonicalEvent]] = defaultdict(list)
        for event in self.accounted:
            if key == "model":
                label = "/".join(p for p in (event.model_provider, event.model_name) if p) or "unknown"
            else:
                label = self.graph.agent_of(event) or "unknown"
            groups[label].append(event)
        return {label: self.totals(events) for label, events in sorted(groups.items())}


def build_ledger(graph: ExecutionGraph) -> TokenLedger:
    events = graph.sorted_events()
    usage_ids = {e.span_id for e in events if e.has_usage}
    parents_with_usage_below: set[str] = set()
    for span_id in usage_ids:
        for ancestor in graph.ancestors(span_id):
            parents_with_usage_below.add(ancestor.span_id)

    ledger = TokenLedger(graph)
    llm_ids = {e.span_id for e in events if e.is_llm}
    llm_with_llm_below: set[str] = set()
    for span_id in llm_ids:
        for ancestor in graph.ancestors(span_id):
            llm_with_llm_below.add(ancestor.span_id)

    for event in events:
        if event.is_llm and event.span_id not in llm_with_llm_below:
            ledger.leaf_llm_calls.append(event)
        if not event.has_usage:
            continue
        if event.span_id in parents_with_usage_below:
            ledger.ignored_aggregate_usage.append(event.span_id)
            continue
        ledger.accounted.append(event)
    # A leaf LLM call with no usage must still be counted so "unknown" is visible.
    for call in ledger.leaf_llm_calls:
        if not call.has_usage and call.span_id not in parents_with_usage_below:
            ledger.accounted.append(call)
    ledger.accounted.sort(key=lambda e: (e.timestamp, e.seq))
    return ledger
