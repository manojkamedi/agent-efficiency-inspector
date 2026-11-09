"""The primary scenario end to end, and the benchmark suite as a regression gate."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from benchmarks import generate_traces
from benchmarks.run_benchmarks import run, settings_for_benchmark
from benchmarks.scenarios import all_scenarios
from manoj_agent_efficiency_inspector.analysis import analyze_path
from manoj_agent_efficiency_inspector.reporting import build_report
from tests.helpers import by_rule


@pytest.fixture(scope="module")
def primary(project_root):
    settings = settings_for_benchmark()
    analysis = analyze_path(project_root / "benchmarks" / "synthetic_traces" / "multi_agent_research_loop.json", settings).analyses[0]
    return analysis, build_report(analysis, settings), json.loads((project_root / "benchmarks" / "ground_truth" / "multi_agent_research_loop.json").read_text())


def test_primary_scenario_finds_the_exact_spans_in_ground_truth(primary):
    analysis, _, truth = primary
    for expected in truth["expected_findings"]:
        want = set(expected["span_ids"])
        matches = [f for f in by_rule(analysis, expected["rule_id"]) if set(f.span_ids) == want]
        assert matches, f"{expected['rule_id']} did not report exactly {sorted(want)}"
    assert len(analysis.actionable_findings) == len(truth["expected_findings"])


def test_primary_scenario_reports_the_diagnostic_the_spec_asks_for(primary):
    analysis, report, truth = primary
    details = truth["details"]
    delegation = next(f for f in analysis.findings if f.rule_id == "AEI-006" and f.metrics["child_agent"] == "research")
    assert delegation.metrics["delegation_cycles"] == details["delegation_cycles"] == 4
    assert by_rule(analysis, "AEI-003")[0].metrics["duplicate_calls"] == details["duplicated_retrieval_operations"] == 3
    assert by_rule(analysis, "AEI-011")[0].metrics["repeated_calls"] == details["repeated_summarization_calls"] == 3
    assert report["execution_overview"]["llm_requests"] == details["total_llm_requests"] == 16
    # actual usage, repeated context, avoidable estimate against a documented baseline, cost, root cause, remediation
    tokens = report["token_consumption"]
    assert tokens["repeated_context_estimate_tokens"] == 78300
    assert tokens["estimated_avoidable_tokens"]["total_tokens"] == truth["avoidable"]["total_tokens"]
    assert report["financial_impact"]["estimated_avoidable_cost"] == pytest.approx(truth["avoidable"]["cost"], abs=1e-8)
    assert truth["avoidable"]["baseline"] in truth["avoidable"]["baseline"] and "modeled" in report["financial_impact"]["baseline"]["kind"]
    assert all(f["root_cause"] and f["remediation"] for f in report["findings"])
    assert any("orchestrat" in (f["responsible_component"] or "") for f in report["findings"] if f["rule_id"] == "AEI-006")


def test_repeated_retrieval_is_not_called_wasteful_when_the_corpus_changed(project_root):
    path = project_root / "benchmarks" / "synthetic_traces" / "repeated_search_corpus_changed.json"
    analysis = analyze_path(path, settings_for_benchmark()).analyses[0]
    assert not analysis.actionable_findings
    assert any("changed" in item["reason"] for item in analysis.legitimate)


def test_committed_traces_and_ground_truth_are_current(project_root, tmp_path, monkeypatch):
    """Regenerating must not change a byte: the repository's benchmark data is reproducible."""
    mirror = tmp_path / "mirror"
    shutil.copytree(project_root / "benchmarks", mirror / "benchmarks", ignore=shutil.ignore_patterns("__pycache__", "results"))
    monkeypatch.setattr(generate_traces, "ROOT", mirror / "benchmarks")
    monkeypatch.setattr(generate_traces, "EXAMPLES", mirror / "examples")
    generate_traces.main()
    for sub in ("synthetic_traces", "ground_truth"):
        for committed in (project_root / "benchmarks" / sub).glob("*.json"):
            regenerated = mirror / "benchmarks" / sub / committed.name
            assert regenerated.read_text() == committed.read_text(), f"{sub}/{committed.name} is stale: run python -m benchmarks.generate_traces"
    for example in (project_root / "examples").glob("*.json"):
        assert (mirror / "examples" / example.name).read_text() == example.read_text()


def test_every_scenario_has_trace_and_ground_truth_files(project_root):
    names = {s.name for s in all_scenarios()}
    assert len(names) >= 12
    assert names == {p.stem for p in (project_root / "benchmarks" / "synthetic_traces").glob("*.json")}
    assert names == {p.stem for p in (project_root / "benchmarks" / "ground_truth").glob("*.json")}


def test_benchmark_suite_meets_the_stated_targets_and_covers_every_rule():
    result = run(include_timing=False)
    checks = result["targets_check"]
    assert all(item["met"] for item in checks.values()), checks
    detection = result["detection"]
    assert detection["false_positives"] == 0 and detection["rules_without_a_positive_scenario"] == []
    accounting = result["accounting"]
    assert accounting["cost_exact_matches"] == accounting["cost_scenarios_checked"]
    assert accounting["avoidable_estimate_vs_truth"]["tokens_match"] is True
    assert detection["insufficient_evidence"]["reported_as_expected"] == detection["insufficient_evidence"]["expected"]
    assert result["live"]["incomplete_traces_stay_provisional"] == "1/1"


def test_committed_benchmark_results_match_a_fresh_run(project_root):
    committed = json.loads((project_root / "benchmarks" / "results" / "benchmark_results.json").read_text())
    fresh = run(include_timing=False)
    for key in ("detection", "accounting"):
        assert committed[key] == fresh[key], f"benchmarks/results is stale ({key}): run python -m benchmarks.run_benchmarks"
    assert committed["scenario_count"] == fresh["scenario_count"]
    assert Path(project_root / "benchmarks" / "results" / "benchmark_results.md").exists()
