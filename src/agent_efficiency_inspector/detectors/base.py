"""Rule base class and result types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..schema.findings import (
    STATUS_CONFIRMED,
    STATUS_INSUFFICIENT,
    AvoidableSpan,
    Evidence,
    Finding,
    Remediation,
)
from ..scoring.confidence import ConfidenceBuilder
from .context import DetectionContext

COVERAGE_EVALUATED = "evaluated"
COVERAGE_NOT_APPLICABLE = "not_applicable"
COVERAGE_INSUFFICIENT = "insufficient_telemetry"
COVERAGE_DISABLED = "disabled"


def has_purposes(ctx: DetectionContext) -> bool:
    return any(c.purpose for c in ctx.llm_calls)


@dataclass
class RuleResult:
    """What one rule produced for one trace."""

    findings: list[Finding] = field(default_factory=list)
    coverage: str = COVERAGE_EVALUATED
    missing_telemetry: list[str] = field(default_factory=list)
    note: str = ""
    legitimate: list[dict[str, Any]] = field(default_factory=list)

    def nothing_to_judge(self, note: str, *, missing: str | None = None) -> RuleResult:
        """End without a verdict. With ``missing``, the trace could not have shown the pattern
        even if it was there, which is not the same as the pattern not coming up."""
        self.note = note
        self.coverage = COVERAGE_INSUFFICIENT if missing else COVERAGE_NOT_APPLICABLE
        self.missing_telemetry = [missing] if missing else []
        return self


class Rule(ABC):
    """A deterministic anti-pattern detector.

    Subclasses declare their metadata as class attributes (it feeds ``rules list`` and the
    generated docs) and implement ``detect``. ``defaults`` holds every configurable
    threshold; users override them under ``rules.<id>`` in the config file.
    """

    rule_id: str
    name: str
    description: str
    detection_logic: str
    required_telemetry: tuple[str, ...]
    severity: str
    defaults: dict[str, Any]
    confidence_model: str
    false_positive_notes: tuple[str, ...]
    remediation_summary: str

    def config(self, ctx: DetectionContext) -> dict[str, Any]:
        merged = dict(self.defaults)
        merged.update(ctx.override(self.rule_id))
        return merged

    @abstractmethod
    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        """Return findings for this trace, or an explicit coverage state when it cannot judge."""

    @abstractmethod
    def remediate(self, finding: Finding) -> list[Remediation]:
        """Concrete, code-level fixes for a finding this rule produced."""

    # ---- finding construction ------------------------------------------------------------
    def finding(
        self,
        ctx: DetectionContext,
        cfg: dict[str, Any],
        *,
        summary: str,
        confidence: ConfidenceBuilder,
        span_ids: list[str],
        attempt_count: int | None,
        evidence: list[Evidence],
        root_cause: str,
        responsible: str | None,
        avoidable: list[AvoidableSpan] | None = None,
        metrics: dict[str, Any] | None = None,
        baseline: str = "",
        key: str = "",
        repeated_input_tokens: int | None = None,
    ) -> Finding:
        return Finding(
            rule_id=self.rule_id,
            name=self.name,
            severity=str(cfg.get("severity", self.severity)),
            confidence=confidence.value,
            status=STATUS_CONFIRMED,
            trace_id=ctx.trace_id,
            summary=summary,
            span_ids=list(dict.fromkeys(span_ids)),
            attempt_count=attempt_count,
            evidence=evidence,
            root_cause=root_cause,
            responsible_component=responsible,
            confidence_factors=confidence.factors,
            metrics=metrics or {},
            avoidable=avoidable or [],
            repeated_input_tokens_estimate=repeated_input_tokens,
            baseline_assumption=baseline,
            false_positive_considerations=list(self.false_positive_notes),
            key=key,
        )

    def insufficient(
        self,
        ctx: DetectionContext,
        *,
        summary: str,
        missing: list[str],
        span_ids: list[str],
        key: str,
        responsible: str | None = None,
        attempt_count: int | None = None,
    ) -> Finding:
        """An explicit 'cannot judge' finding. Raised only when a suspicious signal exists."""
        return Finding(
            rule_id=self.rule_id,
            name=self.name,
            severity="info",
            confidence=0.0,
            status=STATUS_INSUFFICIENT,
            trace_id=ctx.trace_id,
            summary=summary,
            span_ids=list(dict.fromkeys(span_ids)),
            attempt_count=attempt_count,
            evidence=[Evidence("insufficient_evidence", f"missing telemetry: {', '.join(missing)}", span_ids[:20])],
            root_cause="Cannot be determined from the supplied telemetry.",
            responsible_component=responsible,
            missing_telemetry=missing,
            false_positive_considerations=list(self.false_positive_notes),
            key=key,
            baseline_assumption="No estimate: evidence is insufficient to assert waste.",
        )

    # ---- metadata for docs and CLI ---------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "severity": self.severity,
            "description": self.description,
            "detection_logic": self.detection_logic,
            "required_telemetry": list(self.required_telemetry),
            "thresholds": self.defaults,
            "confidence_model": self.confidence_model,
            "false_positive_considerations": list(self.false_positive_notes),
            "remediation": self.remediation_summary,
        }
