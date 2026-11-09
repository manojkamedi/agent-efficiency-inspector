"""Small helpers shared by tests."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from manoj_agent_efficiency_inspector.analysis import TraceAnalysis, analyze_raw_events
from manoj_agent_efficiency_inspector.config import Settings
from manoj_agent_efficiency_inspector.schema import Finding
from manoj_agent_efficiency_inspector.testing import TraceBuilder


def analyze(source: TraceBuilder | Iterable[dict[str, Any]], settings: Settings | None = None, **overrides: dict[str, Any]) -> TraceAnalysis:
    events = source.events if isinstance(source, TraceBuilder) else list(source)
    cfg = settings or Settings()
    for rule_id, values in overrides.items():
        cfg.rule_overrides[rule_id.replace("_", "-")] = values
    return analyze_raw_events(events, cfg)[0]


def by_rule(analysis: TraceAnalysis, rule_id: str, *, include_insufficient: bool = False) -> list[Finding]:
    return [
        f
        for f in analysis.findings
        if f.rule_id == rule_id and (include_insufficient or f.status != "insufficient_evidence")
    ]


def rule_ids(analysis: TraceAnalysis) -> set[str]:
    return {f.rule_id for f in analysis.findings if f.status != "insufficient_evidence"}
