"""The analysis engine: one trace in, one ``TraceAnalysis`` out.

The same engine serves offline analysis and live monitoring. Live mode differs only in the
``final`` flag, which controls whether findings may be marked confirmed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from ..accounting import (
    AvoidableSummary,
    CostCalculator,
    CostSummary,
    TokenLedger,
    UsageTotals,
    implicated_usage,
    summarize_avoidable,
)
from ..accounting.costing import fractions_for
from ..config.settings import Settings
from ..detectors import (
    COVERAGE_DISABLED,
    COVERAGE_EVALUATED,
    COVERAGE_INSUFFICIENT,
    RULES,
    DetectionContext,
)
from ..graph import Completeness, ExecutionGraph
from ..ingestion.pipeline import TraceBundle
from ..normalization import DataQuality
from ..schema.findings import (
    STATUS_CONFIRMED,
    STATUS_INSUFFICIENT,
    STATUS_PROVISIONAL,
    Finding,
    escalate,
    severity_rank,
)
from ..schema.models import CanonicalEvent, EventType
from ..scoring import metrics as m
from ..scoring.metrics import MetricResult


@dataclass
class TraceAnalysis:
    trace_id: str
    graph: ExecutionGraph
    ctx: DetectionContext
    findings: list[Finding]
    coverage: list[dict[str, Any]]
    legitimate: list[dict[str, Any]]
    metrics: dict[str, MetricResult]
    totals: UsageTotals
    cost: CostSummary
    avoidable: AvoidableSummary
    completeness: Completeness
    quality: DataQuality
    final: bool
    pricing_info: dict[str, Any] = field(default_factory=dict)
    suspected_tokens: dict[str, int] = field(default_factory=dict)
    repeated_context_tokens: int | None = None
    baseline: dict[str, Any] = field(default_factory=dict)
    unverified_estimates: list[str] = field(default_factory=list)
    source: str | None = None
    adapter: str | None = None

    @property
    def ledger(self) -> TokenLedger:
        return self.ctx.ledger

    @property
    def actionable_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.status != STATUS_INSUFFICIENT]


class Analyzer:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.calculator = CostCalculator(self.settings.pricing)

    # ---- entry points ------------------------------------------------------------------
    def analyze_bundle(self, bundle: TraceBundle, *, final: bool = True) -> TraceAnalysis:
        graph = ExecutionGraph.from_events(bundle.trace_id, bundle.events)
        analysis = self.analyze_graph(graph, bundle.quality, final=final)
        analysis.source, analysis.adapter = bundle.source, bundle.adapter
        return analysis

    def analyze_events(self, trace_id: str, events: Iterable[CanonicalEvent], *, final: bool = True) -> TraceAnalysis:
        graph = ExecutionGraph.from_events(trace_id, events)
        return self.analyze_graph(graph, DataQuality(), final=final)

    def analyze_graph(self, graph: ExecutionGraph, quality: DataQuality, *, final: bool = True) -> TraceAnalysis:
        settings = self.settings
        ctx = DetectionContext(graph, settings.rule_overrides, settings.analysis.replay_kinds)
        findings: list[Finding] = []
        coverage: list[dict[str, Any]] = []
        legitimate: list[dict[str, Any]] = []

        for rule in RULES.values():
            cfg = rule.config(ctx)
            if not cfg.get("enabled", True):
                coverage.append({"rule_id": rule.rule_id, "name": rule.name, "state": COVERAGE_DISABLED, "missing_telemetry": [], "note": "disabled in configuration"})
                continue
            result = rule.detect(ctx, cfg)
            for finding in result.findings:
                if finding.status != STATUS_INSUFFICIENT:
                    finding.remediation = rule.remediate(finding)
                findings.append(finding)
            legitimate.extend(result.legitimate)
            state = result.coverage
            if state == COVERAGE_EVALUATED and any(f.status == STATUS_INSUFFICIENT for f in result.findings):
                state = COVERAGE_INSUFFICIENT
            coverage.append(
                {
                    "rule_id": rule.rule_id,
                    "name": rule.name,
                    "state": state,
                    "missing_telemetry": result.missing_telemetry
                    or sorted({t for f in result.findings for t in f.missing_telemetry}),
                    "note": result.note,
                }
            )

        completeness = ctx.completeness
        for finding in findings:
            if finding.status == STATUS_CONFIRMED and not (final and completeness.complete):
                finding.status = STATUS_PROVISIONAL

        ledger = ctx.ledger
        totals = ledger.totals()
        cost = self.calculator.summarize(ledger.accounted)
        total_tokens = totals.input_tokens + totals.output_tokens
        self._attach_token_and_cost(findings, ledger, total_tokens)
        findings.sort(key=lambda f: (-severity_rank(f.severity), -f.confidence, f.rule_id, f.finding_id))

        actionable = [f for f in findings if f.status != STATUS_INSUFFICIENT]
        avoidable = summarize_avoidable(fractions_for(actionable), ledger, self.calculator)
        implicated_ids = [sid for f in actionable for sid in [*f.span_ids, *(a.span_id for a in f.avoidable)]]
        suspected = implicated_usage(implicated_ids, ledger) if actionable else {"input_tokens": 0, "output_tokens": 0, "spans": 0}

        metric_results = self._metrics(ctx, ledger, cost, avoidable, actionable)
        analysis = TraceAnalysis(
            trace_id=graph.trace_id,
            graph=graph,
            ctx=ctx,
            findings=findings,
            coverage=coverage,
            legitimate=legitimate,
            metrics=metric_results,
            totals=totals,
            cost=cost,
            avoidable=avoidable,
            completeness=completeness,
            quality=quality,
            final=final,
            pricing_info=self.settings.pricing.describe() if self.settings.pricing else {},
            suspected_tokens=suspected,
            repeated_context_tokens=ctx.replay.repeated_tokens if ctx.replay.available else None,
        )
        analysis.baseline = self._baseline(analysis)
        analysis.unverified_estimates = self._unverified(analysis)
        return analysis

    # ---- helpers ------------------------------------------------------------------------
    def _attach_token_and_cost(self, findings: list[Finding], ledger: TokenLedger, total_tokens: int) -> None:
        escalation = self.settings.analysis.severity_escalation_ratio
        for finding in findings:
            if finding.status == STATUS_INSUFFICIENT:
                continue
            involved = implicated_usage([*finding.span_ids, *(a.span_id for a in finding.avoidable)], ledger)
            avoidable = summarize_avoidable(finding.avoidable, ledger, self.calculator)
            finding.tokens = {
                "observed_in_scope": {"input_tokens": involved["input_tokens"], "output_tokens": involved["output_tokens"]},
                "estimated_avoidable": {"input_tokens": avoidable.input_tokens, "output_tokens": avoidable.output_tokens},
                "usage_complete": not avoidable.spans_with_unknown_usage,
            }
            finding.cost = {
                "estimated_avoidable": None if avoidable.cost is None else float(round(avoidable.cost, 8)),
                "currency": avoidable.currency,
                "complete": avoidable.cost_complete,
            }
            overridden = "severity" in self.settings.rule_config(finding.rule_id)
            if total_tokens > 0 and not overridden and avoidable.total_tokens / total_tokens >= escalation:
                finding.severity = escalate(finding.severity)

    def _metrics(
        self,
        ctx: DetectionContext,
        ledger: TokenLedger,
        cost: CostSummary,
        avoidable: AvoidableSummary,
        ctx_findings: list[Finding],
    ) -> dict[str, MetricResult]:
        graph = ctx.graph
        results = {
            "RAR": m.retry_amplification(ctx.retries),
            "CGR": m.context_growth(graph, ledger),
            "DTCR": m.duplicate_tool_calls(graph),
            "ERR": m.error_recurrence(graph),
            "TRR": m.token_replay(ctx.replay),
            "PE": m.progress_efficiency(ctx.progress, ledger),
        }
        baseline_cost: Decimal | None = None
        nothing_avoidable = not any(f.avoidable for f in ctx_findings)
        if cost.total is not None and cost.complete:
            if nothing_avoidable:
                baseline_cost = cost.total
            elif avoidable.cost is not None and avoidable.cost_complete:
                baseline_cost = cost.total - avoidable.cost
        results["CA"] = m.cost_amplification(
            cost.total if cost.complete else None,
            baseline_cost,
            "modeled baseline = actual cost minus estimated avoidable cost (see each finding's baseline assumption)",
        )
        return results

    @staticmethod
    def _baseline(analysis: TraceAnalysis) -> dict[str, Any]:
        return {
            "kind": "modeled",
            "description": (
                "Modeled baseline: the same workflow with each avoidable span removed. Each finding states its own "
                "baseline assumption. No measured optimized run was supplied."
            ),
        }

    @staticmethod
    def _unverified(analysis: TraceAnalysis) -> list[str]:
        notes: list[str] = []
        if any(f.avoidable for f in analysis.actionable_findings):
            notes.append("Avoidable tokens and cost are estimates against a modeled baseline, not measurements of an optimized run.")
        if any(
            seg.tokens_estimated
            for e in analysis.graph.sorted_events()
            for seg in e.prompt_segments or []
        ):
            notes.append("Some prompt segment token counts were estimated from text length and scaled to the reported input total.")
        if any(e.attributes.get("tool_result_tokens_estimated") for e in analysis.graph.sorted_events()):
            notes.append("Some tool result token counts were estimated from content length.")
        if any(f.status == STATUS_PROVISIONAL for f in analysis.findings):
            notes.append("Findings are provisional: the trace is incomplete or still running.")
        if analysis.repeated_context_tokens is not None and analysis.ctx.replay.coverage < 1.0:
            notes.append(f"Repeated-context estimate covers {analysis.ctx.replay.coverage:.0%} of LLM calls (those with prompt segments).")
        return notes


def overview_times(graph: ExecutionGraph) -> tuple[datetime | None, datetime | None]:
    bounds = graph.time_bounds()
    return (bounds[0], bounds[1]) if bounds else (None, None)


def distinct(values: Iterable[str | None]) -> list[str]:
    return sorted({v for v in values if v})


def count_events(graph: ExecutionGraph, *types: EventType) -> int:
    return len(graph.by_type(*types))
