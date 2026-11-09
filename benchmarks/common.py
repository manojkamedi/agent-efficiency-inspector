"""Shared helpers for benchmark scenarios and ground truth.

Token and cost truth is computed here with plain arithmetic over the builder's event dicts.
It deliberately does not import the analyzer, so the benchmark checks the analyzer against
an independent calculation rather than against itself.

All prices are illustrative benchmark rates (USD per million tokens), not real prices.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from manoj_agent_efficiency_inspector.testing import TraceBuilder

# model -> (input, output, cached input) per million tokens. Mirrors benchmarks/pricing.yaml.
RATES: dict[str, tuple[Decimal, Decimal, Decimal]] = {
    "example-large": (Decimal("2.00"), Decimal("8.00"), Decimal("0.50")),
    "example-small": (Decimal("0.20"), Decimal("0.80"), Decimal("0.05")),
}
MILLION = Decimal(1_000_000)


def llm_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["event_type"] == "llm_call"]


def _leaf_llm_count(events: list[dict[str, Any]]) -> int:
    """LLM calls with no LLM call beneath them (retry wrappers around a call are not requests)."""
    parent = {e["span_id"]: e.get("parent_span_id") for e in events}
    with_llm_below: set[str] = set()
    for e in llm_events(events):
        cursor = parent.get(e["span_id"])
        while cursor is not None:
            with_llm_below.add(cursor)
            cursor = parent.get(cursor)
    return sum(1 for e in llm_events(events) if e["span_id"] not in with_llm_below)


def truth_tokens(events: list[dict[str, Any]]) -> dict[str, int]:
    calls = llm_events(events)
    return {
        "input_tokens": sum(e.get("input_tokens") or 0 for e in calls),
        "output_tokens": sum(e.get("output_tokens") or 0 for e in calls),
        "cached_input_tokens": sum(e.get("cached_input_tokens") or 0 for e in calls),
        "llm_requests": _leaf_llm_count(events),
        "tool_calls": sum(1 for e in events if e["event_type"] in ("tool_call", "retrieval")),
    }


def call_cost(event: dict[str, Any], input_fraction: float = 1.0, output_fraction: float = 1.0) -> Decimal:
    in_rate, out_rate, cached_rate = RATES[event["model_name"]]
    cached = event.get("cached_input_tokens") or 0
    uncached = (event.get("input_tokens") or 0) - cached
    input_cost = (Decimal(uncached) * in_rate + Decimal(cached) * cached_rate) / MILLION
    output_cost = Decimal(event.get("output_tokens") or 0) * out_rate / MILLION
    return input_cost * Decimal(str(input_fraction)) + output_cost * Decimal(str(output_fraction))


def truth_cost(events: list[dict[str, Any]]) -> float:
    if any(e.get("input_tokens") is None or e.get("output_tokens") is None for e in llm_events(events)):
        raise ValueError("cost truth needs known usage on every LLM call")
    return float(round(sum((call_cost(e) for e in llm_events(events)), Decimal(0)), 8))


@dataclass
class Scenario:
    name: str
    description: str
    category: str  # positive | negative | insufficient
    builder: TraceBuilder
    expected: list[dict[str, Any]] = field(default_factory=list)
    expected_insufficient: list[str] = field(default_factory=list)
    tolerated_rules: list[str] = field(default_factory=list)
    task_success: bool = False
    avoidable: dict[str, Any] | None = None
    details: dict[str, Any] = field(default_factory=dict)
    usage_known: bool = True
    complete_trace: bool = True

    def truth(self) -> dict[str, Any]:
        events = self.builder.events
        out: dict[str, Any] = {
            "scenario": self.name,
            "description": self.description,
            "category": self.category,
            "trace_file": f"{self.name}.json",
            "expected_findings": self.expected,
            "expected_insufficient_evidence": self.expected_insufficient,
            "tolerated_rules": self.tolerated_rules,
            "task_success": self.task_success,
            "trace_complete": self.complete_trace,
            "tokens": truth_tokens(events),
        }
        if self.usage_known:
            out["cost"] = {"currency": "USD", "actual": truth_cost(events)}
        if self.avoidable is not None:
            out["avoidable"] = self.avoidable
        if self.details:
            out["details"] = self.details
        return out


def expect(rule_id: str, span_ids: list[str], note: str = "") -> dict[str, Any]:
    return {"rule_id": rule_id, "status": "confirmed", "span_ids": sorted(set(span_ids)), "note": note}
