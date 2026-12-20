"""Build the machine-readable report (JSON-ready dict) from a ``TraceAnalysis``.

The report never contains raw prompts, tool arguments or tool results. It carries span ids,
agent and tool names, counts, token numbers and (unless disabled) short content fingerprints.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from .. import __version__
from ..analysis.analyzer import TraceAnalysis, distinct
from ..config.settings import Settings
from ..schema.findings import STATUS_INSUFFICIENT, Finding

REPORT_SCHEMA_VERSION = "1.0"
TOOL_NAME = "agent-efficiency-inspector"
_FINGERPRINT_TOKEN = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{8,16}(?![0-9A-Za-z])")
_SIGNATURE_TOKEN = re.compile(r"\b([A-Za-z_][\w.]*):[0-9a-f]{8,12}\b")


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


def _money(value: Decimal | None) -> float | None:
    return None if value is None else float(round(value, 8))


def mask_fingerprints(text: str) -> str:
    text = _SIGNATURE_TOKEN.sub(r"\1:<sig>", text)
    return _FINGERPRINT_TOKEN.sub("<fp>", text)


def _strip_fingerprint_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_fingerprint_keys(v) for k, v in value.items() if "fingerprint" not in k}
    if isinstance(value, list):
        return [_strip_fingerprint_keys(v) for v in value]
    if isinstance(value, str):
        return mask_fingerprints(value)
    return value


def _finding_dict(finding: Finding, settings: Settings) -> dict[str, Any]:
    data = finding.to_dict()
    limit = settings.reporting.max_span_ids_per_finding
    data["span_ids_total"] = len(data["span_ids"])
    data["span_ids"] = data["span_ids"][:limit]
    for evidence in data["evidence"]:
        if "span_ids" in evidence:
            evidence["span_ids"] = evidence["span_ids"][:limit]
    data["avoidable_spans"] = data["avoidable_spans"][:limit]
    if not settings.reporting.show_fingerprints:
        for key in ("summary", "root_cause", "baseline_assumption"):
            data[key] = mask_fingerprints(data[key])
        data["evidence"] = [_strip_fingerprint_keys(e) for e in data["evidence"]]
        data["metrics"] = _strip_fingerprint_keys(data["metrics"])
        data["confidence_factors"] = _strip_fingerprint_keys(data["confidence_factors"])
    return data


def _errors(analysis: TraceAnalysis) -> dict[str, Any]:
    """Failed spans, grouped, and whether the run's last step was a failure.

    A parent that only reports its child's failure is not counted. Only the error type is
    shown: messages are fingerprinted on ingestion and not kept. The Agents SDK adapter uses
    the SDK's short error category as the type.
    """
    graph = analysis.graph
    events = graph.sorted_events()
    failed = [e for e in events if e.is_failure]
    # Walk up from each failure and stop at a span already marked, so each span is visited once.
    above_failure: set[str] = set()
    for event in failed:
        parent = graph.parent(event.span_id)
        while parent is not None and parent.span_id != event.span_id and parent.span_id not in above_failure:
            above_failure.add(parent.span_id)
            parent = graph.parent(parent.span_id)
    own = [e for e in failed if e.span_id not in above_failure]

    def label(event: Any) -> str:
        return event.tool_name or event.agent_name or analysis.ctx.agent_of(event) or event.event_type.value

    groups = Counter((e.event_type.value, label(e), e.error_type or "unknown") for e in own)
    ended_on_error = None
    # A helper the framework runs on the side can fail without ending the user's run.
    helpers = {
        e.span_id
        for run in events
        if run.attributes.get("background_run")
        for e in graph.descendants(run.span_id, include_self=True)
    }
    own_work = [e for e in own if e.span_id not in helpers]
    if own_work and analysis.final:
        last = max(own_work, key=lambda e: (e.end_or_start, e.seq))
        later_work = any(
            e.span_id != last.span_id and e.span_id not in helpers and e.timestamp >= last.end_or_start
            for e in events
            if e.is_llm or e.is_tool_like
        )
        if not later_work:
            ended_on_error = {
                "span_id": last.span_id,
                "kind": last.event_type.value,
                "name": label(last),
                "error_type": last.error_type or "unknown",
            }
    return {
        "failed_spans": len(own),
        "groups": [
            {"kind": kind, "name": name, "error_type": error_type, "count": count}
            for (kind, name, error_type), count in sorted(groups.items(), key=lambda item: (-item[1], item[0]))
        ],
        "ended_on_error": ended_on_error,
    }


def _overview(analysis: TraceAnalysis) -> dict[str, Any]:
    graph = analysis.graph
    events = graph.sorted_events()
    start, end = (graph.time_bounds() or (None, None))
    agents = distinct(
        [e.agent_name for e in events] + [e.target_agent_name for e in events]
    )
    return {
        "workflow_id": next((e.workflow_id for e in events if e.workflow_id), None),
        "trace_id": analysis.trace_id,
        "session_ids": distinct(e.session_id for e in events),
        "frameworks": distinct(e.framework_name for e in events),
        "agent_names": agents,
        "model_providers": distinct(e.model_provider for e in events),
        "models": distinct(e.model_name for e in events),
        "started_at": _iso(start),
        "ended_at": _iso(end),
        "duration_ms": None if start is None or end is None else round((end - start).total_seconds() * 1000, 1),
        "llm_requests": analysis.totals.llm_requests,
        "tool_calls": sum(1 for e in events if e.is_tool_like),
        "spans": len(events),
        "trace_complete": analysis.completeness.complete,
        "errors": _errors(analysis),
        "completeness": analysis.completeness.to_dict(),
        "mode": "final" if analysis.final else "live-provisional",
    }


def _by_label(analysis: TraceAnalysis, key: str) -> dict[str, Any]:
    return {label: totals.to_dict() for label, totals in analysis.ledger.by_key(key).items()}


def _token_section(analysis: TraceAnalysis) -> dict[str, Any]:
    totals = analysis.totals.to_dict()
    avoidable = analysis.avoidable
    return {
        "input_tokens": totals["input_tokens"],
        "output_tokens": totals["output_tokens"],
        "cached_input_tokens": totals["cached_input_tokens"],
        "cache_write_input_tokens": totals["cache_write_input_tokens"],
        "reasoning_tokens": totals["reasoning_tokens"],
        "llm_requests": totals["llm_requests"],
        "usage_complete": totals["usage_complete"],
        "calls_missing_input_usage": totals["calls_missing_input_usage"],
        "calls_missing_output_usage": totals["calls_missing_output_usage"],
        "repeated_context_estimate_tokens": analysis.repeated_context_tokens,
        "suspected_inefficient_tokens": dict(analysis.suspected_tokens),
        "estimated_avoidable_tokens": {
            "input_tokens": avoidable.input_tokens,
            "output_tokens": avoidable.output_tokens,
            "total_tokens": avoidable.total_tokens,
            "complete": not avoidable.spans_with_unknown_usage,
        },
        "tiers": {
            "observed": "tokens reported by the provider, counted once (leaf-most usage-bearing spans)",
            "detected_duplicate_context": "repeated_context_estimate_tokens: replayed segments, needs prompt segment data",
            "suspected_inefficient": "all tokens in spans implicated by a finding (an upper bound, not a saving)",
            "estimated_avoidable": "tokens a leaner run would not have spent, against each finding's stated baseline",
        },
        "by_model": _by_label(analysis, "model"),
        "by_agent": _by_label(analysis, "agent"),
    }


def _financial_section(analysis: TraceAnalysis, settings: Settings) -> dict[str, Any]:
    cost = analysis.cost
    avoid = analysis.avoidable
    pricing = settings.pricing
    assumptions = list(cost.notes)
    assumptions.append("Reasoning tokens are treated as part of output tokens and are not billed twice.")
    assumptions.append("Cached and cache-write tokens are subsets of input tokens; the uncached remainder is billed at the input rate.")
    if avoid.cost is not None:
        assumptions.append("Avoidable cost applies each finding's avoidable fraction to the span's actual cost.")
    return {
        "currency": cost.currency,
        "actual_cost": _money(cost.total),
        "estimated_avoidable_cost": _money(avoid.cost),
        "cost_complete": cost.complete,
        "avoidable_cost_complete": avoid.cost_complete,
        "by_model": {k: _money(v) for k, v in cost.by_model.items()},
        "unpriced_models": cost.unpriced_models,
        "pricing": {
            "available": pricing is not None,
            "version": pricing.version if pricing else None,
            "source": pricing.source if pricing else None,
            "models": sorted(f"{p}/{m}" for p, m in pricing.entries) if pricing else [],
        },
        "baseline": analysis.baseline,
        "assumptions": assumptions,
        "note": None if pricing else "No pricing catalog configured: tokens are reported, no monetary amount is calculated.",
    }


def _delegation_section(analysis: TraceAnalysis) -> list[dict[str, Any]]:
    groups: Counter[tuple[str | None, str | None, str | None]] = Counter()
    for d in analysis.ctx.delegations:
        groups[(d.parent_agent, d.child_agent, d.task_fingerprint)] += 1
    return [
        {"parent_agent": p, "child_agent": c, "task_fingerprint": t, "count": n}
        for (p, c, t), n in sorted(groups.items(), key=lambda kv: (-kv[1], str(kv[0])))
    ]


def _remediation_section(analysis: TraceAnalysis) -> list[dict[str, Any]]:
    out = []
    for f in analysis.actionable_findings:
        if not f.remediation:
            continue
        out.append(
            {
                "finding_id": f.finding_id,
                "rule_id": f.rule_id,
                "root_cause": f.root_cause,
                "responsible_component": f.responsible_component,
                "recommended_fix": [{"title": r.title, "description": r.description} for r in f.remediation],
                "example_code": [r.example_code for r in f.remediation if r.example_code],
                "expected_impact": [r.expected_impact for r in f.remediation if r.expected_impact],
                "validation_steps": [s for r in f.remediation for s in r.validation_steps],
            }
        )
    return out


def _data_quality(analysis: TraceAnalysis) -> dict[str, Any]:
    ledger = analysis.ledger
    totals = analysis.totals
    missing = sorted({t for c in analysis.coverage for t in c["missing_telemetry"]})
    return {
        "missing_telemetry": missing,
        "unknown_token_usage": {
            "llm_calls_missing_input": totals.calls_missing_input,
            "llm_calls_missing_output": totals.calls_missing_output,
            "totals_are_lower_bounds": not totals.complete,
        },
        "incomplete_trace": analysis.completeness.to_dict(),
        "unverified_estimates": analysis.unverified_estimates,
        "aggregate_usage_spans_ignored": len(ledger.ignored_aggregate_usage),
        "ingestion": analysis.quality.to_dict(),
        "insufficient_evidence_findings": sum(1 for f in analysis.findings if f.status == STATUS_INSUFFICIENT),
    }


def _graph_section(analysis: TraceAnalysis) -> dict[str, Any]:
    flagged: dict[str, set[str]] = {}
    for f in analysis.actionable_findings:
        for span_id in f.span_ids:
            flagged.setdefault(span_id, set()).add(f.rule_id)
    nodes = []
    events = analysis.graph.sorted_events()
    known = {x.span_id for x in events}
    for e in events:
        nodes.append(
            {
                "span_id": e.span_id,
                "parent_span_id": e.parent_span_id if e.parent_span_id in known else None,
                "event_type": e.event_type.value,
                "agent": analysis.graph.agent_of(e),
                "label": e.tool_name or e.target_agent_name or e.model_name or e.agent_name or e.event_type.value,
                "status": e.status,
                "input_tokens": e.input_tokens,
                "output_tokens": e.output_tokens,
                "start": _iso(e.timestamp),
                "end": _iso(e.end_or_start),
                "flagged_by": sorted(flagged.get(e.span_id, ())),
            }
        )
    return {"nodes": nodes}


def build_report(
    analysis: TraceAnalysis,
    settings: Settings | None = None,
    *,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    settings = settings or Settings()
    when = generated_at or datetime.now(timezone.utc)
    severities = Counter(f.severity for f in analysis.actionable_findings)
    return {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "tool": {"name": TOOL_NAME, "version": __version__, "deterministic": True, "llm_used": False},
        "generated_at": _iso(when),
        "source": {"path": analysis.source, "adapter": analysis.adapter},
        "execution_overview": _overview(analysis),
        "summary": {
            "findings": len(analysis.actionable_findings),
            "insufficient_evidence": sum(1 for f in analysis.findings if f.status == STATUS_INSUFFICIENT),
            "by_severity": dict(severities),
            "highest_severity": max(
                (f.severity for f in analysis.actionable_findings),
                key=lambda s: ["info", "low", "medium", "high", "critical"].index(s),
                default=None,
            ),
        },
        "findings": [_finding_dict(f, settings) for f in analysis.findings],
        "token_consumption": _token_section(analysis),
        "financial_impact": _financial_section(analysis, settings),
        "metrics": {name: metric.to_dict() for name, metric in analysis.metrics.items()},
        "delegation": _delegation_section(analysis),
        "remediation": _remediation_section(analysis),
        "rule_coverage": analysis.coverage,
        "legitimate_repetition": analysis.legitimate,
        "data_quality": _data_quality(analysis),
        "execution_graph": _graph_section(analysis),
        "privacy": {
            "raw_content_included": False,
            "fingerprints_included": settings.reporting.show_fingerprints,
        },
    }


def build_batch_report(reports: list[dict[str, Any]], *, generated_at: datetime | None = None) -> dict[str, Any]:
    when = generated_at or datetime.now(timezone.utc)
    by_rule: Counter[str] = Counter()
    by_severity: Counter[str] = Counter()
    totals: Counter[str] = Counter()
    currencies = {r["financial_impact"]["currency"] for r in reports if r["financial_impact"]["currency"]}
    cost = avoid_cost = Decimal(0)
    for report in reports:
        for f in report["findings"]:
            if f["status"] != "insufficient_evidence":
                by_rule[f["rule_id"]] += 1
                by_severity[f["severity"]] += 1
        tokens = report["token_consumption"]
        totals["input_tokens"] += tokens["input_tokens"]
        totals["output_tokens"] += tokens["output_tokens"]
        totals["avoidable_tokens"] += tokens["estimated_avoidable_tokens"]["total_tokens"]
        totals["llm_requests"] += tokens["llm_requests"]
        fin = report["financial_impact"]
        cost += Decimal(str(fin["actual_cost"] or 0))
        avoid_cost += Decimal(str(fin["estimated_avoidable_cost"] or 0))
    single_currency = len(currencies) == 1
    return {
        "batch": True,
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "tool": {"name": TOOL_NAME, "version": __version__, "deterministic": True, "llm_used": False},
        "generated_at": _iso(when),
        "summary": {
            "traces": len(reports),
            "traces_with_findings": sum(1 for r in reports if r["summary"]["findings"]),
            "findings_by_rule": dict(sorted(by_rule.items())),
            "findings_by_severity": dict(by_severity),
            **dict(totals),
            "currency": next(iter(currencies)) if single_currency else None,
            "actual_cost": _money(cost) if single_currency else None,
            "estimated_avoidable_cost": _money(avoid_cost) if single_currency else None,
        },
        "reports": reports,
    }
