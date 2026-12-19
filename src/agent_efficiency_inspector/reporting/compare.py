"""Compare a baseline run with an optimized run."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from ..analysis.analyzer import TraceAnalysis
from ..schema.findings import STATUS_INSUFFICIENT
from ..schema.models import EventType
from .formatting import fmt_int, fmt_money, join_lines


def _formatter(key: str, money: bool, currency: str | None) -> Callable[[Any], str]:
    """Format one comparison cell: money, a count, or a ratio."""

    def fmt(value: Any) -> str:
        if money:
            if value is None and key == "cost_per_successful_task":
                return "no successful task"
            return fmt_money(value, currency)
        if isinstance(value, int) or value is None:
            return fmt_int(value)
        return f"{value:,.2f}"

    return fmt


def task_succeeded(analysis: TraceAnalysis) -> bool | None:
    """True if a root-level completion signal exists, False if the root failed, else unknown."""
    roots = analysis.graph.roots()
    if not roots:
        return None
    root_agent = analysis.graph.agent_of(roots[0])
    for e in analysis.graph.sorted_events():
        if (e.event_type is EventType.COMPLETION_SIGNAL or e.task_completion_status == "completed") and (
            e.parent_span_id is None or analysis.graph.agent_of(e) == root_agent
        ):
            return True
    if any(r.status in ("error", "timeout", "cancelled") for r in roots):
        return False
    return None


def _summary(analyses: list[TraceAnalysis]) -> dict[str, Any]:
    cost = Decimal(0)
    cost_known = bool(analyses)
    currency = None
    for a in analyses:
        if a.cost.total is None or not a.cost.complete:
            cost_known = False
        else:
            cost += a.cost.total
            currency = currency or a.cost.currency
    outcomes = [task_succeeded(a) for a in analyses]
    successes = sum(1 for o in outcomes if o is True)
    rules = sorted({f.rule_id for a in analyses for f in a.findings if f.status != STATUS_INSUFFICIENT})
    return {
        "traces": len(analyses),
        "llm_requests": sum(a.totals.llm_requests for a in analyses),
        "tool_calls": sum(len(a.ctx.tool_calls) for a in analyses),
        "input_tokens": sum(a.totals.input_tokens for a in analyses),
        "output_tokens": sum(a.totals.output_tokens for a in analyses),
        "usage_complete": all(a.totals.complete for a in analyses),
        "cost": float(round(cost, 8)) if cost_known else None,
        "currency": currency,
        "successful_tasks": successes,
        "outcome_unknown": sum(1 for o in outcomes if o is None),
        "cost_per_successful_task": float(round(cost / successes, 8)) if cost_known and successes else None,
        "rules_triggered": rules,
    }


def _delta(before: float | int | None, after: float | int | None) -> dict[str, Any]:
    if before is None or after is None:
        return {"before": before, "after": after, "change": None, "change_pct": None}
    change = after - before
    return {"before": before, "after": after, "change": change, "change_pct": round(change / before * 100, 1) if before else None}


def compare_runs(baseline: list[TraceAnalysis], optimized: list[TraceAnalysis]) -> dict[str, Any]:
    b, o = _summary(baseline), _summary(optimized)
    b_tokens = b["input_tokens"] + b["output_tokens"]
    o_tokens = o["input_tokens"] + o["output_tokens"]
    amplification = None
    if b["cost"] is not None and o["cost"]:
        amplification = round(b["cost"] / o["cost"], 3)
    return {
        "baseline": b,
        "optimized": o,
        "deltas": {
            "llm_requests": _delta(b["llm_requests"], o["llm_requests"]),
            "tool_calls": _delta(b["tool_calls"], o["tool_calls"]),
            "total_tokens": _delta(b_tokens, o_tokens),
            "cost": _delta(b["cost"], o["cost"]),
            "cost_per_successful_task": _delta(b["cost_per_successful_task"], o["cost_per_successful_task"]),
        },
        "cost_amplification": {
            "value": amplification,
            "definition": "baseline run cost / optimized run cost (the optimized run is the documented baseline)",
        },
        "findings": {
            "resolved": sorted(set(b["rules_triggered"]) - set(o["rules_triggered"])),
            "remaining": sorted(set(b["rules_triggered"]) & set(o["rules_triggered"])),
            "introduced": sorted(set(o["rules_triggered"]) - set(b["rules_triggered"])),
        },
        "caveat": "Compares two measured runs. Differences can come from causes other than the fix (different inputs, model variance).",
    }


def render_compare_text(result: dict[str, Any]) -> str:
    b, o, d = result["baseline"], result["optimized"], result["deltas"]
    cur = b["currency"] or o["currency"]

    def row(label: str, key: str, money: bool = False) -> str:
        item = d[key]
        fmt = _formatter(key, money, cur)
        pct = "n/a" if item["change_pct"] is None else f"{item['change_pct']:+.1f}%"
        return f"  {label:28} {fmt(item['before']):>16} {fmt(item['after']):>16} {pct:>10}"

    lines = [
        "BASELINE vs OPTIMIZED",
        "=" * 74,
        f"  {'':28} {'baseline':>16} {'optimized':>16} {'change':>10}",
        row("LLM requests", "llm_requests"),
        row("Tool calls", "tool_calls"),
        row("Total tokens", "total_tokens"),
        row("Cost", "cost", money=True),
        row("Cost per successful task", "cost_per_successful_task", money=True),
        "",
        f"  successful tasks: baseline {b['successful_tasks']}/{b['traces']}, optimized {o['successful_tasks']}/{o['traces']}",
        f"  cost amplification (baseline / optimized): {result['cost_amplification']['value'] if result['cost_amplification']['value'] is not None else 'n/a'}",
        f"  findings resolved: {', '.join(result['findings']['resolved']) or 'none'}",
        f"  findings remaining: {', '.join(result['findings']['remaining']) or 'none'}",
        f"  findings introduced: {', '.join(result['findings']['introduced']) or 'none'}",
        "",
        f"  note: {result['caveat']}",
    ]
    if not (b["usage_complete"] and o["usage_complete"]):
        lines.append("  note: some LLM calls report no usage, so token and cost figures are lower bounds.")
    return join_lines(lines) + "\n"


def render_compare_markdown(result: dict[str, Any]) -> str:
    b, o, d = result["baseline"], result["optimized"], result["deltas"]
    cur = b["currency"] or o["currency"]

    def cells(key: str, money: bool = False) -> list[str]:
        item = d[key]
        fmt = _formatter(key, money, cur)
        pct = "n/a" if item["change_pct"] is None else f"{item['change_pct']:+.1f}%"
        return [fmt(item["before"]), fmt(item["after"]), pct]

    rows = [
        ["LLM requests"] + cells("llm_requests"),
        ["Tool calls"] + cells("tool_calls"),
        ["Total tokens"] + cells("total_tokens"),
        ["Cost"] + cells("cost", True),
        ["Cost per successful task"] + cells("cost_per_successful_task", True),
    ]
    out = ["# Baseline vs optimized", "", "| Measure | Baseline | Optimized | Change |", "|---|---|---|---|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    out += [
        "",
        f"- Successful tasks: baseline {b['successful_tasks']}/{b['traces']}, optimized {o['successful_tasks']}/{o['traces']}",
        f"- Cost amplification (baseline / optimized): {result['cost_amplification']['value'] if result['cost_amplification']['value'] is not None else 'n/a'}",
        f"- Findings resolved: {', '.join(result['findings']['resolved']) or 'none'}",
        f"- Findings remaining: {', '.join(result['findings']['remaining']) or 'none'}",
        f"- Findings introduced: {', '.join(result['findings']['introduced']) or 'none'}",
        "",
        f"> {result['caveat']}",
        "",
    ]
    return join_lines(out)
