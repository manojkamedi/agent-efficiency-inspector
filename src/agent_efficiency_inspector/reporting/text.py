"""Plain-text report for the terminal."""

from __future__ import annotations

import textwrap
from typing import Any

from .formatting import (
    coverage_lines,
    fmt_duration,
    fmt_int,
    fmt_metric,
    fmt_money,
    fmt_output,
    fmt_pct,
    join_lines,
    status_label,
)


def _wrap(text: str, indent: str, width: int = 100) -> list[str]:
    return textwrap.wrap(text, width=width, initial_indent=indent, subsequent_indent=indent) or [indent.rstrip()]


def _error_lines(errors: dict[str, Any] | None) -> list[str]:
    if not errors or not errors["failed_spans"]:
        return []
    groups = "; ".join(f"{g['name']} x{g['count']} ({g['error_type']})" for g in errors["groups"][:5])
    out = _wrap(f"Failed spans: {errors['failed_spans']}  |  {groups}", "")
    end = errors["ended_on_error"]
    if end:
        out += _wrap(
            f"RUN ENDED ON AN ERROR: {end['error_type']} ({end['name']}). No model or tool call followed it, "
            "so the run may have produced no result.",
            "",
        )
    return out


def render_text(report: dict[str, Any], *, verbose: bool = False) -> str:
    out: list[str] = []
    ov = report["execution_overview"]
    out.append(f"{report['tool']['name']} {report['tool']['version']}  (deterministic analysis, no LLM used)")
    out.append("=" * 100)
    out.append(
        f"Trace {ov['trace_id']}  |  workflow {ov['workflow_id'] or 'n/a'}  |  framework {', '.join(ov['frameworks']) or 'n/a'}"
    )
    out.append(f"Agents: {', '.join(ov['agent_names']) or 'n/a'}")
    out.append(f"Providers: {', '.join(ov['model_providers']) or 'n/a'}  |  Models: {', '.join(ov['models']) or 'n/a'}")
    out.append(
        f"Duration {fmt_duration(ov['duration_ms'])}  |  LLM requests {ov['llm_requests']}  |  tool calls {ov['tool_calls']}  "
        f"|  spans {ov['spans']}  |  trace complete: {'yes' if ov['trace_complete'] else 'NO'}"
    )
    out += _error_lines(ov.get("errors"))

    findings = report["findings"]
    actionable = [f for f in findings if f["status"] != "insufficient_evidence"]
    insufficient = [f for f in findings if f["status"] == "insufficient_evidence"]
    out += ["", f"DETECTED INEFFICIENCIES ({len(actionable)})", "-" * 100]
    if not actionable:
        out += _wrap(f"None found, but only {coverage_lines(report)[0]}. This does not show that nothing was wasted.", "  ")
    for f in actionable:
        out.append(f"  [{f['severity'].upper():8}] {f['rule_id']}  {f['name']}  confidence {f['confidence']:.2f} ({f['confidence_label']})  {status_label(f['status'])}")
        out += _wrap(f["summary"], "      ")
        out.append(f"      attempts: {f['attempt_count'] if f['attempt_count'] is not None else 'n/a'}  |  spans: {f.get('span_ids_total', len(f['span_ids']))}  |  responsible: {f['responsible_component'] or 'n/a'}")
        out.append(f"      spans: {', '.join(f['span_ids'][:8])}{' ...' if f.get('span_ids_total', 0) > 8 else ''}")
        out.append("      evidence:")
        for e in f["evidence"][: (None if verbose else 3)]:
            out += _wrap(f"- {e['detail']}", "        ")
        out.append("      root cause:")
        out += _wrap(f["root_cause"], "        ")
        avoid = f["tokens"].get("estimated_avoidable", {})
        if avoid:
            total = avoid.get("input_tokens", 0) + avoid.get("output_tokens", 0)
            cost = f["cost"].get("estimated_avoidable")
            out.append(f"      estimated avoidable: {fmt_int(total)} tokens" + (f", {fmt_money(cost, f['cost'].get('currency'))}" if cost is not None else ""))
        if verbose:
            out.append("      confidence factors: " + "; ".join(f"{c['factor']} {c['delta']:+.2f}" for c in f["confidence_factors"]))
            out.append(f"      baseline: {f['baseline_assumption']}")
        out.append("")
    if insufficient:
        out += [f"INSUFFICIENT EVIDENCE ({len(insufficient)})", "-" * 100]
        for f in insufficient:
            out.append(f"  {f['rule_id']}  {f['name']}")
            out += _wrap(f["summary"], "      ")
            out.append(f"      missing: {', '.join(f['missing_telemetry'])}")
        out.append("")

    heading, groups = coverage_lines(report)
    if not (actionable or insufficient):
        out.append("")
    out += [f"WHAT WAS CHECKED ({heading})", "-" * 100]
    for label, rules in groups:
        out += _wrap(f"{label}: {rules}", "  ")
    out.append("")

    tc = report["token_consumption"]
    out += ["TOKEN CONSUMPTION", "-" * 100]
    out.append(
        f"  observed   input {fmt_int(tc['input_tokens'])}  output {fmt_output(tc)}  cached input {fmt_int(tc['cached_input_tokens'])}  "
        f"reasoning {fmt_int(tc['reasoning_tokens'])}" + ("" if tc["usage_complete"] else "   (LOWER BOUND: some calls report no usage)")
    )
    avoid = tc["estimated_avoidable_tokens"]
    total_tokens = tc["input_tokens"] + tc["output_tokens"]
    out.append(f"  repeated context estimate   {fmt_int(tc['repeated_context_estimate_tokens'])} input tokens")
    sus = tc["suspected_inefficient_tokens"]
    out.append(f"  suspected inefficient       {fmt_int(sus.get('input_tokens', 0) + sus.get('output_tokens', 0))} tokens in {sus.get('spans', 0)} implicated spans (upper bound)")
    out.append(f"  estimated avoidable         {fmt_int(avoid['total_tokens'])} tokens ({fmt_pct(avoid['total_tokens'], total_tokens)} of observed)  [modeled baseline]")

    fin = report["financial_impact"]
    out += ["", "FINANCIAL IMPACT", "-" * 100]
    if fin["pricing"]["available"]:
        out.append(f"  actual cost {fmt_money(fin['actual_cost'], fin['currency'])}  |  estimated avoidable {fmt_money(fin['estimated_avoidable_cost'], fin['currency'])} ({fmt_pct(fin['estimated_avoidable_cost'], fin['actual_cost'])})")
        out.append(f"  pricing version {fin['pricing']['version'] or 'n/a'}  |  source {fin['pricing']['source'] or 'n/a'}")
        for model, value in fin["by_model"].items():
            out.append(f"    {model}: {fmt_money(value, fin['currency'])}")
        if fin["unpriced_models"]:
            out.append(f"  no price for: {', '.join(fin['unpriced_models'])}")
    else:
        out.append("  No pricing catalog configured: tokens reported, no monetary amount calculated (use --pricing).")

    out += ["", "METRICS", "-" * 100]
    for name, metric in report["metrics"].items():
        out.append(f"  {name:5} {fmt_metric(metric)}")

    if actionable:
        out += ["", "REMEDIATION", "-" * 100]
        for item in report["remediation"]:
            out.append(f"  {item['rule_id']}: {item['recommended_fix'][0]['title']}")
            out += _wrap(item["recommended_fix"][0]["description"], "      ")
            for impact in item["expected_impact"][:1]:
                out.append(f"      expected impact: {impact}")
        out.append("  (run with --format markdown for example code and validation steps)")

    dq = report["data_quality"]
    out += ["", "DATA QUALITY", "-" * 100]
    out.append(f"  missing telemetry: {', '.join(dq['missing_telemetry']) or 'none'}")
    unknown = dq["unknown_token_usage"]
    out.append(f"  LLM calls without usage: input {unknown['llm_calls_missing_input']}, output {unknown['llm_calls_missing_output']}")
    if not dq["incomplete_trace"]["complete"]:
        out.append(f"  trace incomplete: {'; '.join(dq['incomplete_trace']['reasons']) or 'no termination observed'}")
    for note in dq["unverified_estimates"]:
        out += _wrap(f"- {note}", "  ")
    for note in dq["ingestion"]["notes"][:5]:
        out += _wrap(f"- ingestion: {note}", "  ")
    out.append("")
    return join_lines(out)


def render_batch_text(batch: dict[str, Any], *, verbose: bool = False) -> str:
    s = batch["summary"]
    lines = [
        f"{batch['tool']['name']} {batch['tool']['version']}  (batch of {s['traces']} traces)",
        "=" * 100,
        f"traces with findings: {s['traces_with_findings']}/{s['traces']}   LLM requests: {s.get('llm_requests', 0)}",
        f"tokens: input {fmt_int(s.get('input_tokens'))}  output {fmt_int(s.get('output_tokens'))}  estimated avoidable {fmt_int(s.get('avoidable_tokens'))}",
        f"cost: {fmt_money(s.get('actual_cost'), s.get('currency'))}  estimated avoidable {fmt_money(s.get('estimated_avoidable_cost'), s.get('currency'))}",
        "findings by rule: " + (", ".join(f"{k} x{v}" for k, v in s["findings_by_rule"].items()) or "none"),
        "",
    ]
    for report in batch["reports"]:
        lines.append(render_text(report, verbose=verbose))
    return join_lines(lines)
