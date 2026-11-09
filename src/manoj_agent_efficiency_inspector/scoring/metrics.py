"""The seven efficiency metrics (see docs/detection-methodology.md for the formulas).

Each metric reports its value, whether it could be computed, the counts behind it, and why
it is unavailable when it is. A metric is never computed from guessed inputs.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..accounting.tokens import TokenLedger
from ..graph.execution_graph import ExecutionGraph
from ..graph.retries import RetryReconstruction
from ..schema.models import CanonicalEvent
from .progress import ProgressTracker
from .replay import ReplayStats

DEFINITIONS = {
    "RAR": "Retry Amplification Ratio = underlying attempts / unique logical operations",
    "CGR": "Context Growth Ratio = current input tokens / baseline input tokens (first call), per agent",
    "DTCR": "Duplicate Tool-Call Ratio = repeated equivalent tool calls / total tool calls",
    "ERR": "Error Recurrence Ratio = repeated error signatures / total error events",
    "TRR": "Token Replay Ratio = estimated repeated input tokens / total input tokens (needs prompt segments)",
    "PE": "Progress Efficiency = meaningful state transitions / LLM calls",
    "CA": "Cost Amplification = actual execution cost / documented baseline execution cost",
}


@dataclass
class MetricResult:
    name: str
    value: float | None
    available: bool
    inputs: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "value": None if self.value is None else round(self.value, 4),
            "available": self.available,
            "definition": DEFINITIONS[self.name],
            "inputs": self.inputs,
        }
        if self.reason:
            out["reason"] = self.reason
        return out


def _unavailable(name: str, reason: str, **inputs: Any) -> MetricResult:
    return MetricResult(name, None, False, inputs, reason)


def retry_amplification(retries: RetryReconstruction) -> MetricResult:
    ratio = retries.amplification_ratio
    if ratio is None:
        return _unavailable("RAR", "no operation-like events (llm, tool, retrieval, http) in the trace")
    return MetricResult(
        "RAR",
        ratio,
        True,
        {"underlying_attempts": retries.total_attempts, "unique_logical_operations": retries.logical_operations},
    )


def context_growth(graph: ExecutionGraph, ledger: TokenLedger) -> MetricResult:
    by_scope: dict[str, tuple[str, list[int]]] = {}
    for call in ledger.leaf_llm_calls:
        if call.input_tokens is not None:
            agent = graph.agent_of(call) or "unknown"
            by_scope.setdefault(graph.run_scope(call), (agent, []))[1].append(call.input_tokens)
    per_agent: dict[str, Any] = {}
    best: float | None = None
    for agent, series in by_scope.values():
        if len(series) < 2 or series[0] <= 0:
            continue
        ratio = series[-1] / series[0]
        if agent in per_agent and per_agent[agent]["ratio"] >= round(ratio, 3):
            continue
        per_agent[agent] = {
            "baseline_input_tokens": series[0],
            "current_input_tokens": series[-1],
            "peak_input_tokens": max(series),
            "calls": len(series),
            "ratio": round(ratio, 3),
        }
        best = ratio if best is None else max(best, ratio)
    if best is None:
        return _unavailable("CGR", "need at least two LLM calls with known input tokens inside one agent run")
    return MetricResult(
        "CGR", best, True, {"by_agent": per_agent, "baseline": "first LLM call of each agent run (largest run per agent shown)"}
    )


def duplicate_tool_calls(graph: ExecutionGraph) -> MetricResult:
    tools = [e for e in graph.sorted_events() if e.is_tool_like]
    known = [e for e in tools if e.tool_arguments_fingerprint]
    if not tools:
        return _unavailable("DTCR", "no tool calls in the trace")
    if not known:
        return _unavailable("DTCR", "tool argument fingerprints are not available", total_tool_calls=len(tools))
    counts = Counter((e.tool_name, e.tool_arguments_fingerprint) for e in known)
    repeated = sum(n - 1 for n in counts.values())
    return MetricResult(
        "DTCR",
        repeated / len(known),
        True,
        {"repeated_calls": repeated, "tool_calls_with_fingerprint": len(known), "total_tool_calls": len(tools)},
    )


def _is_propagated_error(graph: ExecutionGraph, event: CanonicalEvent, error_ids: set[str]) -> bool:
    return any(d.span_id in error_ids for d in graph.descendants(event.span_id))


def error_recurrence(graph: ExecutionGraph) -> MetricResult:
    errors = [e for e in graph.sorted_events() if e.is_failure]
    error_ids = {e.span_id for e in errors}
    leaf_errors = [e for e in errors if not _is_propagated_error(graph, e, error_ids)]
    signed = [e for e in leaf_errors if e.error_signature or e.error_type]
    if not leaf_errors:
        return _unavailable("ERR", "no error events in the trace")
    if not signed:
        return _unavailable("ERR", "error events carry no signature or type", error_events=len(leaf_errors))
    counts = Counter(e.error_signature or e.error_type for e in signed)
    repeated = sum(n - 1 for n in counts.values())
    return MetricResult(
        "ERR",
        repeated / len(signed),
        True,
        {"repeated_errors": repeated, "error_events": len(signed), "propagated_errors_excluded": len(errors) - len(leaf_errors)},
    )


def token_replay(replay: ReplayStats) -> MetricResult:
    if not replay.available or replay.ratio is None:
        return _unavailable("TRR", "prompt segment fingerprints and tokens are not available", llm_calls=replay.llm_calls_total)
    return MetricResult(
        "TRR",
        replay.ratio,
        True,
        {
            "estimated_repeated_input_tokens": replay.repeated_tokens,
            "input_tokens_in_scope": replay.basis_tokens,
            "llm_calls_with_segments": replay.calls_with_segments,
            "llm_calls_total": replay.llm_calls_total,
            "segment_coverage": round(replay.coverage, 3),
            "note": "only replayed document, tool-result and agent-output segments count; static prompt parts are excluded",
        },
    )


def progress_efficiency(progress: ProgressTracker, ledger: TokenLedger) -> MetricResult:
    calls = len(ledger.leaf_llm_calls)
    if calls == 0:
        return _unavailable("PE", "no LLM calls in the trace")
    if not progress.has_telemetry:
        return _unavailable(
            "PE", "no state fingerprints or tool result fingerprints to judge progress", llm_calls=calls
        )
    kinds = Counter(t.kind for t in progress.transitions)
    return MetricResult(
        "PE",
        progress.count() / calls,
        True,
        {"meaningful_transitions": progress.count(), "llm_calls": calls, "transition_kinds": dict(kinds)},
    )


def cost_amplification(actual: Decimal | None, baseline: Decimal | None, baseline_description: str) -> MetricResult:
    if actual is None or baseline is None:
        return _unavailable("CA", "cost is unavailable (no pricing or unknown usage)")
    if baseline <= 0:
        return _unavailable("CA", "baseline cost is zero")
    return MetricResult(
        "CA",
        float(actual / baseline),
        True,
        {"actual_cost": float(actual), "baseline_cost": float(baseline), "baseline": baseline_description},
    )
