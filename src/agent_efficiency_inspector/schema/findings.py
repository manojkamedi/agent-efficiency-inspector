"""Finding model shared by detectors, reporting and the live monitor."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

SEVERITIES = ("info", "low", "medium", "high", "critical")

STATUS_CONFIRMED = "confirmed"
STATUS_PROVISIONAL = "provisional"
STATUS_INSUFFICIENT = "insufficient_evidence"
FINDING_STATUSES = (STATUS_CONFIRMED, STATUS_PROVISIONAL, STATUS_INSUFFICIENT)


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(severity)


def escalate(severity: str, steps: int = 1) -> str:
    return SEVERITIES[min(severity_rank(severity) + steps, len(SEVERITIES) - 1)]


def confidence_label(value: float) -> str:
    if value >= 0.85:
        return "high"
    if value >= 0.6:
        return "medium"
    return "low"


@dataclass
class Evidence:
    kind: str
    detail: str
    span_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "detail": self.detail}
        if self.span_ids:
            out["span_ids"] = list(self.span_ids)
        return out


@dataclass
class AvoidableSpan:
    """The part of one span's usage that a leaner execution would not have spent.

    ``fraction`` applies to the span's actual usage. ``scope`` is ``"all"`` (input and
    output) or ``"input"`` (input side only, used for replayed context).
    """

    span_id: str
    fraction: float = 1.0
    scope: str = "all"
    basis: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "fraction": round(self.fraction, 4),
            "scope": self.scope,
            "basis": self.basis,
        }


@dataclass
class Remediation:
    title: str
    description: str
    example_code: str | None = None
    expected_impact: str | None = None
    validation_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"title": self.title, "description": self.description}
        if self.example_code:
            out["example_code"] = self.example_code
        if self.expected_impact:
            out["expected_impact"] = self.expected_impact
        if self.validation_steps:
            out["validation_steps"] = list(self.validation_steps)
        return out


@dataclass
class Finding:
    rule_id: str
    name: str
    severity: str
    confidence: float
    status: str
    trace_id: str
    summary: str
    span_ids: list[str] = field(default_factory=list)
    attempt_count: int | None = None
    evidence: list[Evidence] = field(default_factory=list)
    root_cause: str = ""
    responsible_component: str | None = None
    confidence_factors: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    avoidable: list[AvoidableSpan] = field(default_factory=list)
    repeated_input_tokens_estimate: int | None = None
    baseline_assumption: str = ""
    false_positive_considerations: list[str] = field(default_factory=list)
    missing_telemetry: list[str] = field(default_factory=list)
    remediation: list[Remediation] = field(default_factory=list)
    key: str = ""
    # Filled in by the analyzer once usage and pricing are known.
    tokens: dict[str, Any] = field(default_factory=dict)
    cost: dict[str, Any] = field(default_factory=dict)

    @property
    def finding_id(self) -> str:
        basis = f"{self.rule_id}|{self.trace_id}|{self.key or ','.join(sorted(self.span_ids))}"
        return f"{self.rule_id}-{hashlib.sha256(basis.encode()).hexdigest()[:10]}"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "finding_id": self.finding_id,
            "rule_id": self.rule_id,
            "name": self.name,
            "severity": self.severity,
            "confidence": round(self.confidence, 3),
            "confidence_label": confidence_label(self.confidence),
            "status": self.status,
            "trace_id": self.trace_id,
            "summary": self.summary,
            "span_ids": list(self.span_ids),
            "attempt_count": self.attempt_count,
            "evidence": [e.to_dict() for e in self.evidence],
            "root_cause": self.root_cause,
            "responsible_component": self.responsible_component,
            "confidence_factors": list(self.confidence_factors),
            "metrics": dict(self.metrics),
            "baseline_assumption": self.baseline_assumption,
            "false_positive_considerations": list(self.false_positive_considerations),
            "missing_telemetry": list(self.missing_telemetry),
            "remediation": [r.to_dict() for r in self.remediation],
            "tokens": dict(self.tokens),
            "cost": dict(self.cost),
        }
        if self.repeated_input_tokens_estimate is not None:
            out["repeated_input_tokens_estimate"] = self.repeated_input_tokens_estimate
        out["avoidable_spans"] = [a.to_dict() for a in self.avoidable]
        return out
