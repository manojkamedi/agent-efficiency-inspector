"""Cost of observed usage and of estimated avoidable usage."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ..schema.findings import AvoidableSpan, Finding
from ..schema.models import CanonicalEvent
from .pricing import CostResult, PricingCatalog
from .tokens import TokenLedger


def _money(value: Decimal | None) -> float | None:
    return None if value is None else float(round(value, 8))


def model_label(event: CanonicalEvent) -> str:
    return "/".join(p for p in (event.model_provider, event.model_name) if p) or "unknown"


@dataclass
class CostSummary:
    currency: str | None = None
    total: Decimal | None = None
    complete: bool = True
    by_model: dict[str, Decimal] = field(default_factory=dict)
    unpriced_models: list[str] = field(default_factory=list)
    unknown_usage_calls: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "total": _money(self.total),
            "complete": self.complete,
            "by_model": {k: _money(v) for k, v in self.by_model.items()},
            "unpriced_models": self.unpriced_models,
            "calls_with_unknown_usage": self.unknown_usage_calls,
            "notes": self.notes,
        }


class CostCalculator:
    """Prices events against a catalog. With no catalog, every cost is unavailable."""

    def __init__(self, catalog: PricingCatalog | None) -> None:
        self.catalog = catalog
        self._cache: dict[str, CostResult | None] = {}
        self._notes: dict[str, str] = {}

    @property
    def available(self) -> bool:
        return self.catalog is not None

    def event_cost(self, event: CanonicalEvent) -> CostResult | None:
        if self.catalog is None:
            return None
        if event.span_id in self._cache:
            return self._cache[event.span_id]
        lookup = self.catalog.lookup(event.model_provider, event.model_name, event.timestamp)
        result = None
        if lookup.entry is not None:
            result = self.catalog.price(
                lookup.entry,
                event.input_tokens,
                event.output_tokens,
                event.cached_input_tokens,
                event.cache_write_input_tokens,
            )
        elif lookup.note:
            self._notes[model_label(event)] = lookup.note
        self._cache[event.span_id] = result
        return result

    def summarize(self, events: Iterable[CanonicalEvent]) -> CostSummary:
        summary = CostSummary()
        if self.catalog is None:
            summary.complete = False
            summary.notes.append("no pricing catalog configured: monetary cost not calculated")
            return summary
        total = Decimal(0)
        priced_any = False
        for event in events:
            if not (event.is_llm or event.has_usage):
                continue
            result = self.event_cost(event)
            label = model_label(event)
            if result is None:
                summary.complete = False
                if not event.has_usage:
                    summary.unknown_usage_calls += 1
                elif label not in summary.unpriced_models:
                    summary.unpriced_models.append(label)
                continue
            if summary.currency is None:
                summary.currency = result.currency
            elif summary.currency != result.currency:
                summary.complete = False
                summary.notes.append("mixed currencies in catalog: only the first currency is summed")
                continue
            if not result.complete:
                summary.complete = False
            priced_any = True
            total += result.total
            summary.by_model[label] = summary.by_model.get(label, Decimal(0)) + result.total
            for assumption in result.assumptions:
                if assumption not in summary.notes:
                    summary.notes.append(assumption)
        summary.total = total if priced_any else None
        for label in summary.unpriced_models:
            note = self._notes.get(label)
            if note and note not in summary.notes:
                summary.notes.append(note)
        if summary.unknown_usage_calls:
            summary.notes.append(f"{summary.unknown_usage_calls} LLM call(s) have no usage: cost excludes them")
        return summary


@dataclass
class AvoidableSummary:
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal | None = None
    currency: str | None = None
    spans_counted: int = 0
    spans_with_unknown_usage: list[str] = field(default_factory=list)
    cost_complete: bool = True

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "cost": _money(self.cost),
            "currency": self.currency,
            "spans_counted": self.spans_counted,
            "spans_with_unknown_usage": list(self.spans_with_unknown_usage),
            "cost_complete": self.cost_complete,
        }


def fractions_for(findings: Iterable[Finding]) -> dict[str, tuple[float, float]]:
    """Union of avoidable fractions: per span, the largest input and output fraction claimed
    by any finding. Taking the maximum (not the sum) is what prevents double counting when
    several rules implicate the same span."""
    merged: dict[str, tuple[float, float]] = {}
    for finding in findings:
        for item in finding.avoidable:
            current_in, current_out = merged.get(item.span_id, (0.0, 0.0))
            merged[item.span_id] = (
                max(current_in, item.fraction),
                max(current_out, item.fraction if item.scope == "all" else 0.0),
            )
    return merged


def summarize_avoidable(
    avoidable: Iterable[AvoidableSpan] | dict[str, tuple[float, float]],
    ledger: TokenLedger,
    calculator: CostCalculator,
) -> AvoidableSummary:
    """Tokens and cost a leaner execution would not have spent.

    Fractions that point at a span with no usage of its own (an agent span, a retry wrapper)
    are applied to the usage-bearing spans beneath it.
    """
    if isinstance(avoidable, dict):
        fractions = dict(avoidable)
    else:
        fractions = fractions_for([Finding("", "", "info", 0, "confirmed", "", "", avoidable=list(avoidable))])
    accounted = {e.span_id: e for e in ledger.accounted}
    expanded: dict[str, tuple[float, float]] = {}
    for span_id, (f_in, f_out) in fractions.items():
        targets = [span_id] if span_id in accounted else [
            e.span_id for e in ledger.graph.descendants(span_id) if e.span_id in accounted
        ]
        for target in targets:
            cur_in, cur_out = expanded.get(target, (0.0, 0.0))
            expanded[target] = (max(cur_in, f_in), max(cur_out, f_out))

    summary = AvoidableSummary()
    in_tokens = out_tokens = 0.0
    cost = Decimal(0)
    priced = False
    for span_id, (f_in, f_out) in expanded.items():
        event = accounted[span_id]
        if event.input_tokens is None and event.output_tokens is None:
            summary.spans_with_unknown_usage.append(span_id)
            continue
        summary.spans_counted += 1
        in_tokens += (event.input_tokens or 0) * f_in
        out_tokens += (event.output_tokens or 0) * f_out
        result = calculator.event_cost(event)
        if result is None:
            summary.cost_complete = False
            continue
        if not result.complete:
            summary.cost_complete = False
        priced = True
        summary.currency = summary.currency or result.currency
        cost += (result.input_cost + result.cached_cost + result.cache_write_cost) * Decimal(str(f_in))
        cost += result.output_cost * Decimal(str(f_out))
    summary.input_tokens = round(in_tokens)
    summary.output_tokens = round(out_tokens)
    summary.cost = cost if priced and calculator.available else None
    if summary.spans_with_unknown_usage:
        summary.cost_complete = False
    return summary


def implicated_usage(span_ids: Iterable[str], ledger: TokenLedger) -> dict[str, int]:
    """Observed tokens of every usage-bearing span touched by the given span ids."""
    accounted = {e.span_id: e for e in ledger.accounted}
    seen: set[str] = set()
    for span_id in span_ids:
        if span_id in accounted:
            seen.add(span_id)
        else:
            seen.update(e.span_id for e in ledger.graph.descendants(span_id) if e.span_id in accounted)
    input_tokens = sum(accounted[s].input_tokens or 0 for s in seen)
    output_tokens = sum(accounted[s].output_tokens or 0 for s in seen)
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "spans": len(seen)}
