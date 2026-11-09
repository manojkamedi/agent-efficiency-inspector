"""Run the benchmark suite and write machine-readable results.

    python -m benchmarks.run_benchmarks            # writes benchmarks/results/*
    python -m benchmarks.run_benchmarks --check    # also exit 1 if a regression floor is missed

What is measured, and how (see docs/benchmarks.md for the caveats):

* Detection quality: expected findings from ground truth vs reported findings, matched by rule
  and span overlap. Precision, recall, F1 and a false-positive rate over (scenario, rule) pairs.
* Token and cost accuracy: analyzer totals vs ground truth computed independently in
  benchmarks/common.py.
* Live latency: each scenario is replayed through the live monitor in timestamp order.
* Overhead: wall time to analyze large synthetic traces.
* Optimized vs unoptimized: cost per successful task for two matched pairs.

The scenarios were written together with the rules. This suite checks regressions and internal
consistency. It is not evidence of accuracy on real production traces.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from manoj_agent_efficiency_inspector import __version__
from manoj_agent_efficiency_inspector.accounting import PricingCatalog
from manoj_agent_efficiency_inspector.analysis import (
    Analyzer,
    TraceAnalysis,
    analyze_raw_events,
    make_pipeline,
)
from manoj_agent_efficiency_inspector.config import Settings
from manoj_agent_efficiency_inspector.monitoring import ListSink, LiveMonitor, replay
from manoj_agent_efficiency_inspector.reporting import compare_runs
from manoj_agent_efficiency_inspector.testing import TraceBuilder, seg

from .common import Scenario
from .scenarios import all_scenarios

ROOT = Path(__file__).resolve().parent
PRICING = ROOT / "pricing.yaml"
TARGETS = {"precision": 0.95, "recall": 0.90, "token_accounting_accuracy": 0.99, "live_latency_seconds": 2.0}
PAIRS = [
    ("multi_agent_research_loop", "multi_agent_research_optimized"),
    ("repeated_document_retrieval", "repeated_document_retrieval_optimized"),
]


def settings_for_benchmark() -> Settings:
    settings = Settings()
    settings.pricing = PricingCatalog.from_file(PRICING)
    return settings


def _actionable(analysis: TraceAnalysis) -> list[Any]:
    return [f for f in analysis.findings if f.status != "insufficient_evidence"]


# ---- detection ---------------------------------------------------------------------------------
def score_detection(scenarios: list[Scenario], analyses: dict[str, TraceAnalysis]) -> dict[str, Any]:
    tp = fp = fn = 0
    span_p: list[float] = []
    span_r: list[float] = []
    status_ok = status_total = 0
    negatives = fp_pairs = 0
    per_rule: dict[str, dict[str, int]] = {}
    insufficient_expected = insufficient_hit = unexpected_insufficient = 0
    details: list[dict[str, Any]] = []
    all_rules = sorted({f.rule_id for a in analyses.values() for f in a.findings} | {e["rule_id"] for s in scenarios for e in s.expected})
    from manoj_agent_efficiency_inspector.detectors import RULES

    for scenario in scenarios:
        analysis = analyses[scenario.name]
        reported = _actionable(analysis)
        used: set[int] = set()
        scenario_fp_rules: set[str] = set()
        scenario_detail: dict[str, Any] = {"scenario": scenario.name, "matched": [], "missed": [], "unexpected": []}
        for expected in scenario.expected:
            want = set(expected["span_ids"])
            best, best_overlap = None, 0.0
            for index, finding in enumerate(reported):
                if index in used or finding.rule_id != expected["rule_id"]:
                    continue
                overlap = len(want & set(finding.span_ids)) / len(want) if want else 0.0
                if overlap > best_overlap:
                    best, best_overlap = index, overlap
            rule_stats = per_rule.setdefault(expected["rule_id"], {"tp": 0, "fp": 0, "fn": 0})
            if best is not None and best_overlap >= 0.5:
                used.add(best)
                tp += 1
                rule_stats["tp"] += 1
                got = set(reported[best].span_ids)
                span_p.append(len(want & got) / len(got) if got else 0.0)
                span_r.append(len(want & got) / len(want))
                status_total += 1
                status_ok += reported[best].status == expected["status"]
                scenario_detail["matched"].append({"rule_id": expected["rule_id"], "span_recall": round(span_r[-1], 3), "span_precision": round(span_p[-1], 3), "status": reported[best].status})
            else:
                fn += 1
                rule_stats["fn"] += 1
                scenario_detail["missed"].append(expected["rule_id"])
        for index, finding in enumerate(reported):
            if index in used or finding.rule_id in scenario.tolerated_rules:
                continue
            fp += 1
            per_rule.setdefault(finding.rule_id, {"tp": 0, "fp": 0, "fn": 0})["fp"] += 1
            scenario_fp_rules.add(finding.rule_id)
            scenario_detail["unexpected"].append({"rule_id": finding.rule_id, "summary": finding.summary})
        expected_rules = {e["rule_id"] for e in scenario.expected}
        for rule_id in RULES:
            if rule_id not in expected_rules:
                negatives += 1
                fp_pairs += rule_id in scenario_fp_rules
        reported_insufficient = {f.rule_id for f in analysis.findings if f.status == "insufficient_evidence"}
        for rule_id in scenario.expected_insufficient:
            insufficient_expected += 1
            insufficient_hit += rule_id in reported_insufficient
        unexpected_insufficient += len(reported_insufficient - set(scenario.expected_insufficient))
        details.append(scenario_detail)

    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "scenarios": len(scenarios),
        "expected_findings": tp + fn,
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "false_positive_rate": round(fp_pairs / negatives, 4) if negatives else 0.0,
        "false_positive_rate_basis": f"{fp_pairs} false-positive (scenario, rule) pairs out of {negatives} negative pairs",
        "span_level": {
            "mean_precision": round(statistics.fmean(span_p), 4) if span_p else None,
            "mean_recall": round(statistics.fmean(span_r), 4) if span_r else None,
        },
        "status_correct": f"{status_ok}/{status_total}",
        "insufficient_evidence": {
            "expected": insufficient_expected,
            "reported_as_expected": insufficient_hit,
            "unexpected_insufficient_findings": unexpected_insufficient,
        },
        "per_rule": {k: per_rule[k] for k in sorted(per_rule)},
        "rules_covered_by_positive_scenarios": sorted({e["rule_id"] for s in scenarios for e in s.expected}),
        "rules_without_a_positive_scenario": sorted(set(RULES) - {e["rule_id"] for s in scenarios for e in s.expected}),
        "scenario_details": details,
        "all_rules_seen": all_rules,
    }


# ---- tokens and cost ------------------------------------------------------------------------------
def score_accounting(scenarios: list[Scenario], analyses: dict[str, TraceAnalysis]) -> dict[str, Any]:
    pairs = exact = 0
    abs_rel: list[float] = []
    cost_checked = cost_exact = 0
    cost_errors: list[float] = []
    unknown_ok = unknown_total = 0
    avoid_report: dict[str, Any] | None = None
    for scenario in scenarios:
        truth = scenario.truth()
        analysis = analyses[scenario.name]
        totals = analysis.totals
        got = {
            "input_tokens": totals.input_tokens,
            "output_tokens": totals.output_tokens,
            "cached_input_tokens": totals.cached_input_tokens,
            "llm_requests": totals.llm_requests,
        }
        for key, want in ((k, truth["tokens"][k]) for k in got):
            pairs += 1
            exact += got[key] == want
            abs_rel.append(abs(got[key] - want) / want if want else float(got[key] != 0))
        if not scenario.usage_known:
            unknown_total += 1
            unknown_ok += (not totals.complete) and analysis.cost.complete is False
            continue
        cost_checked += 1
        want_cost = truth["cost"]["actual"]
        got_cost = float(analysis.cost.total) if analysis.cost.total is not None else None
        error = abs(got_cost - want_cost) if got_cost is not None else float("inf")
        cost_errors.append(error)
        cost_exact += error < 1e-9
        if "avoidable" in truth:
            a = truth["avoidable"]
            avoid = analysis.avoidable
            avoid_report = {
                "scenario": scenario.name,
                "baseline": a["baseline"],
                "truth": {"input_tokens": a["input_tokens"], "output_tokens": a["output_tokens"], "cost": a["cost"]},
                "reported": {
                    "input_tokens": avoid.input_tokens,
                    "output_tokens": avoid.output_tokens,
                    "cost": float(avoid.cost) if avoid.cost is not None else None,
                },
                "tokens_match": (avoid.input_tokens, avoid.output_tokens) == (a["input_tokens"], a["output_tokens"]),
                "cost_abs_error": abs(float(avoid.cost) - a["cost"]) if avoid.cost is not None else None,
            }
    accuracy = 1 - statistics.fmean(abs_rel) if abs_rel else 1.0
    return {
        "token_pairs_checked": pairs,
        "token_pairs_exact": exact,
        "token_accounting_accuracy": round(accuracy, 6),
        "cost_scenarios_checked": cost_checked,
        "cost_exact_matches": cost_exact,
        "cost_max_abs_error": max(cost_errors) if cost_errors else None,
        "unknown_usage_scenarios_correctly_flagged": f"{unknown_ok}/{unknown_total}",
        "avoidable_estimate_vs_truth": avoid_report,
        "note": "Truth is computed in benchmarks/common.py by plain arithmetic, independent of the analyzer. Avoidable truth encodes the same modeled baseline the analyzer documents.",
    }


# ---- live ---------------------------------------------------------------------------------------------
def score_live(scenarios: list[Scenario], settings: Settings, batch_every: int = 5) -> dict[str, Any]:
    latencies: list[float] = []
    lags: list[int] = []
    early = detected = 0
    provisional_ok = provisional_total = 0
    per_scenario: list[dict[str, Any]] = []
    live_settings = Settings(pricing=settings.pricing)
    live_settings.monitor.eval_every_n_events = batch_every
    for scenario in scenarios:
        raw = sorted(scenario.builder.events, key=lambda e: e["timestamp"])
        order = {e["span_id"]: i for i, e in enumerate(raw)}
        sink = ListSink()
        monitor = LiveMonitor(live_settings, sinks=[sink])
        replay(monitor, raw)
        analyses = monitor.finalize_all()
        first_alert: dict[str, Any] = {}
        for alert in sink.alerts:
            first_alert.setdefault(alert.rule_id, alert)
        for expected in scenario.expected:
            rule_id = expected["rule_id"]
            alert = first_alert.get(rule_id)
            if alert is None:
                continue
            detected += 1
            if alert.latency_ms is not None:
                latencies.append(alert.latency_ms)
            last_evidence = max(order.get(s, 0) for s in expected["span_ids"])
            lag = max(alert.events_seen - 1 - last_evidence, 0)
            lags.append(lag)
            early += alert.status == "provisional" and alert.kind == "new_finding"
        if not scenario.complete_trace and scenario.expected:
            provisional_total += 1
            final = [f for a in analyses for f in a.actionable_findings]
            provisional_ok += bool(final) and all(f.status == "provisional" for f in final)
        per_scenario.append({"scenario": scenario.name, "alerts": len(sink.alerts), "rules_alerted": sorted(first_alert)})
    return {
        "eval_every_n_events": batch_every,
        "expected_findings_alerted": detected,
        "alert_latency_ms": {
            "p50": round(statistics.median(latencies), 3) if latencies else None,
            "p95": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 3) if latencies else None,
            "max": round(max(latencies), 3) if latencies else None,
        },
        "event_lag": {"median": statistics.median(lags) if lags else None, "max": max(lags) if lags else None},
        "alerts_raised_provisional_first": early,
        "incomplete_traces_stay_provisional": f"{provisional_ok}/{provisional_total}",
        "target_seconds": TARGETS["live_latency_seconds"],
        "per_scenario": per_scenario,
        "note": "Latency is processing time from ingesting the newest evidence span to emitting the alert, replayed in-process. Network and exporter delay are not included.",
    }


# ---- overhead ------------------------------------------------------------------------------------------
def _large_trace(steps: int) -> list[dict[str, Any]]:
    b = TraceBuilder("trace-large-001", workflow_id="overhead")
    with b.agent_run("analyst"):
        history: list[dict[str, Any]] = []
        for step in range(steps):
            segs = [seg("system", "sys", 300), seg("user", "task", 200)] + history[-6:]
            b.llm("analyst", input_tokens=sum(s["tokens"] for s in segs), output_tokens=150, purpose="act", segments=segs, output=f"o{step}", task_state=f"s{step}")
            b.tool("analyst", "run_query", {"q": step}, result={"rows": step})
            history.append(seg("tool_result", f"r{step}", 400))
    return b.events


def score_overhead(settings: Settings) -> dict[str, Any]:
    results = []
    for steps in (250, 1000, 2500):
        events = _large_trace(steps)
        pipeline = make_pipeline(settings)
        start = time.perf_counter()
        bundles = pipeline.build_bundles(events, source="memory")
        ingest_s = time.perf_counter() - start
        analyzer = Analyzer(settings)
        start = time.perf_counter()
        analyzer.analyze_bundle(bundles[0])
        analyze_s = time.perf_counter() - start
        results.append(
            {
                "events": len(events),
                "ingest_validate_normalize_seconds": round(ingest_s, 4),
                "analyze_seconds": round(analyze_s, 4),
                "analyze_ms_per_1000_events": round(analyze_s / len(events) * 1_000_000, 2),
                "events_per_second_end_to_end": round(len(events) / (ingest_s + analyze_s)),
            }
        )
    return {"runs": results, "note": "Single process, single thread, schema validation on. Timings vary by machine."}


# ---- optimized vs unoptimized ----------------------------------------------------------------------------
def score_pairs(analyses: dict[str, TraceAnalysis]) -> list[dict[str, Any]]:
    out = []
    for before, after in PAIRS:
        result = compare_runs([analyses[before]], [analyses[after]])
        out.append(
            {
                "baseline_scenario": before,
                "optimized_scenario": after,
                "baseline": result["baseline"],
                "optimized": result["optimized"],
                "deltas": result["deltas"],
                "cost_amplification": result["cost_amplification"],
                "findings": result["findings"],
            }
        )
    return out


# ---- driver ------------------------------------------------------------------------------------------------
def run(*, include_timing: bool = True) -> dict[str, Any]:
    settings = settings_for_benchmark()
    scenarios = all_scenarios()
    analyses = {s.name: analyze_raw_events(s.builder.events, settings)[0] for s in scenarios}
    detection = score_detection(scenarios, analyses)
    accounting = score_accounting(scenarios, analyses)
    live = score_live(scenarios, settings)
    result: dict[str, Any] = {
        "tool_version": __version__,
        "python": platform.python_version(),
        "scenario_count": len(scenarios),
        "targets_are_goals_not_achievements": TARGETS,
        "detection": detection,
        "accounting": accounting,
        "live": live,
        "optimized_vs_unoptimized": score_pairs(analyses),
        "limitations": [
            "Scenarios were authored together with the rules; this measures regressions and consistency, not accuracy on real traces.",
            "Ground truth for avoidable spend encodes the documented modeled baseline, not a measured optimized run.",
            "Latency is in-process replay; it excludes exporter and network delay.",
            "Precision and recall are per expected finding over 23 small scenarios; confidence intervals would be wide.",
        ],
    }
    if include_timing:
        result["overhead"] = score_overhead(settings)
    p95 = live["alert_latency_ms"]["p95"]
    result["targets_check"] = {
        "precision": {"target": TARGETS["precision"], "measured": detection["precision"], "met": detection["precision"] >= TARGETS["precision"]},
        "recall": {"target": TARGETS["recall"], "measured": detection["recall"], "met": detection["recall"] >= TARGETS["recall"]},
        "token_accounting_accuracy": {"target": TARGETS["token_accounting_accuracy"], "measured": accounting["token_accounting_accuracy"], "met": accounting["token_accounting_accuracy"] >= TARGETS["token_accounting_accuracy"]},
        "live_latency_p95_seconds": {"target": TARGETS["live_latency_seconds"], "measured": None if p95 is None else round(p95 / 1000, 4), "met": p95 is not None and p95 / 1000 < TARGETS["live_latency_seconds"]},
    }
    return result


def to_markdown(result: dict[str, Any]) -> str:
    d, a, live = result["detection"], result["accounting"], result["live"]
    lines = [
        "# Benchmark results",
        "",
        f"Tool {result['tool_version']}, Python {result['python']}, {result['scenario_count']} synthetic scenarios.",
        "These are synthetic, self-authored scenarios. They guard against regressions; they are not evidence of real-world accuracy.",
        "",
        "## Targets (goals, not claims)",
        "",
        "| Measure | Target | Measured | Met |",
        "|---|---|---|---|",
    ]
    for name, item in result["targets_check"].items():
        lines.append(f"| {name} | {item['target']} | {item['measured']} | {'yes' if item['met'] else 'NO'} |")
    lines += [
        "",
        "## Detection",
        "",
        f"- Expected findings: {d['expected_findings']}; true positives {d['true_positives']}, false positives {d['false_positives']}, false negatives {d['false_negatives']}",
        f"- Precision {d['precision']}, recall {d['recall']}, F1 {d['f1']}",
        f"- False-positive rate {d['false_positive_rate']} ({d['false_positive_rate_basis']})",
        f"- Span-level mean precision {d['span_level']['mean_precision']}, mean recall {d['span_level']['mean_recall']}",
        f"- Insufficient-evidence results: {d['insufficient_evidence']}",
        f"- Rules without a positive scenario: {d['rules_without_a_positive_scenario'] or 'none'}",
        "",
        "| Rule | TP | FP | FN |",
        "|---|---|---|---|",
    ]
    lines += [f"| {rule} | {s['tp']} | {s['fp']} | {s['fn']} |" for rule, s in d["per_rule"].items()]
    avoid = a["avoidable_estimate_vs_truth"]
    lines += [
        "",
        "## Token and cost accounting",
        "",
        f"- Token accounting accuracy {a['token_accounting_accuracy']} ({a['token_pairs_exact']}/{a['token_pairs_checked']} values exact)",
        f"- Cost exact in {a['cost_exact_matches']}/{a['cost_scenarios_checked']} scenarios, max absolute error {a['cost_max_abs_error']}",
        f"- Unknown-usage scenarios flagged correctly: {a['unknown_usage_scenarios_correctly_flagged']}",
    ]
    if avoid:
        lines += [
            f"- Primary scenario avoidable estimate: reported {avoid['reported']} vs truth {avoid['truth']} (tokens match: {avoid['tokens_match']})",
            f"  - Baseline: {avoid['baseline']}",
        ]
    lines += [
        "",
        "## Live monitoring",
        "",
        f"- Alerts for {live['expected_findings_alerted']} expected findings; latency ms p50 {live['alert_latency_ms']['p50']}, p95 {live['alert_latency_ms']['p95']}, max {live['alert_latency_ms']['max']}",
        f"- Event lag after the last evidence span: median {live['event_lag']['median']}, max {live['event_lag']['max']} event(s)",
        f"- Incomplete traces kept provisional: {live['incomplete_traces_stay_provisional']}",
        f"- {live['note']}",
    ]
    if "overhead" in result:
        lines += ["", "## Analyzer overhead", "", "| Events | Analyze (s) | ms per 1k events | Events/s end to end |", "|---|---|---|---|"]
        lines += [
            f"| {r['events']} | {r['analyze_seconds']} | {r['analyze_ms_per_1000_events']} | {r['events_per_second_end_to_end']} |"
            for r in result["overhead"]["runs"]
        ]
    lines += ["", "## Optimized vs unoptimized", ""]
    for pair in result["optimized_vs_unoptimized"]:
        b, o, dl = pair["baseline"], pair["optimized"], pair["deltas"]
        lines += [
            f"### {pair['baseline_scenario']} vs {pair['optimized_scenario']}",
            "",
            f"- LLM requests {dl['llm_requests']['before']} to {dl['llm_requests']['after']}; total tokens {dl['total_tokens']['before']:,} to {dl['total_tokens']['after']:,}",
            f"- Cost {dl['cost']['before']} to {dl['cost']['after']} USD; cost amplification {pair['cost_amplification']['value']}",
            f"- Successful tasks: baseline {b['successful_tasks']}/{b['traces']}, optimized {o['successful_tasks']}/{o['traces']}; cost per successful task: baseline {b['cost_per_successful_task']}, optimized {o['cost_per_successful_task']}",
            f"- Findings resolved: {', '.join(pair['findings']['resolved']) or 'none'}",
            "",
        ]
    lines += ["## Limitations", ""] + [f"- {x}" for x in result["limitations"]] + [""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Manoj Agent Efficiency Inspector benchmark suite.")
    parser.add_argument("--check", action="store_true", help="exit 1 if a regression floor is missed")
    parser.add_argument("--no-timing", action="store_true", help="skip the (non-deterministic) overhead runs")
    parser.add_argument("--out", default=str(ROOT / "results"))
    args = parser.parse_args(argv)
    result = run(include_timing=not args.no_timing)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "benchmark_results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    (out / "benchmark_results.md").write_text(to_markdown(result), encoding="utf-8", newline="\n")
    print(to_markdown(result))
    if args.check:
        missed = [name for name, item in result["targets_check"].items() if not item["met"]]
        if missed:
            print(f"targets missed: {', '.join(missed)}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
