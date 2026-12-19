"""Regression guard: legitimate behaviour must never be reported as waste."""

from __future__ import annotations

import pytest

from agent_efficiency_inspector.testing import TraceBuilder, seg
from benchmarks.scenarios import all_scenarios
from tests.helpers import analyze, rule_ids

NEGATIVE = [s for s in all_scenarios() if s.category == "negative"]


@pytest.mark.parametrize("scenario", NEGATIVE, ids=[s.name for s in NEGATIVE])
def test_benchmark_negative_scenarios_produce_no_findings(scenario, settings):
    analysis = analyze(scenario.builder, settings)
    assert rule_ids(analysis) == set(), [f.summary for f in analysis.findings]


def test_retries_with_growing_backoff_that_succeed():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        wait = 0.5
        for k in range(1, 5):
            ok = k == 4
            b.tool("a", "call", {"x": 1}, result={"ok": 1} if ok else None, error=None if ok else ("RateLimitError", "429 slow down"), operation_id="op", execution_attempt=k, retry_layer="application")
            b.tick(wait)
            wait *= 2
    assert rule_ids(analyze(b)) == set()


def test_polling_a_job_until_it_finishes():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for pct in (10, 40, 70, 100):
            b.tool("a", "job_status", {"job": "J1"}, result={"pct": pct})
            b.tick(30)
    assert rule_ids(analyze(b)) == set()


def test_agents_exchanging_changing_requests_are_a_conversation():
    b = TraceBuilder("t")
    with b.agent_run("dispatcher"):
        for k in range(4):
            with b.delegation("a", "b", f"ask:{k}"):
                with b.agent_run("b"):
                    b.llm("b", input_tokens=10, output_tokens=5)
            with b.delegation("b", "a", f"reply:{k}"):
                with b.agent_run("a"):
                    b.llm("a", input_tokens=10, output_tokens=5)
            b.state("dispatcher", f"round-{k}")
    assert rule_ids(analyze(b)) == set()


def test_resending_the_system_prompt_and_tool_schemas_is_not_replay():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for _k in range(8):
            b.llm("a", input_tokens=9000, output_tokens=100, segments=[seg("system", "s", 5000), seg("tools_schema", "t", 3500), seg("user", "u", 500)], task_state="same")
    assert rule_ids(analyze(b)) == set()


def test_reflection_loop_that_converges():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for k, state in enumerate(["errors-5", "errors-2", "errors-0"]):
            b.llm("a", input_tokens=1000, output_tokens=200, purpose="reflect", output=f"rev-{k}", task_state=state)
    assert rule_ids(analyze(b)) == set()


def test_planning_that_follows_new_observations():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for k in range(5):
            b.llm("a", input_tokens=500, output_tokens=100, purpose="plan", output=f"plan-{k}")
            b.tool("a", "observe", {"step": k}, result={"saw": k})
    assert rule_ids(analyze(b)) == set()


def test_one_more_try_after_a_failure_is_allowed_even_if_it_fails_again():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for _ in range(2):
            b.tool("a", "x", {"q": 1}, status="error", error_type="E", error_message="no")
    assert rule_ids(analyze(b)) == set()


def test_final_answer_and_cleanup_after_completion_are_allowed():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=10, output_tokens=5, purpose="route")
        b.complete("a")
        b.llm("a", input_tokens=10, output_tokens=5, purpose="final_answer")
        b.llm("a", input_tokens=10, output_tokens=5, purpose="cleanup")
    assert rule_ids(analyze(b)) == set()


def test_one_slow_call_with_a_single_transport_retry_is_not_hidden_retry_waste():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        with b.container("llm_call", "llm", agent_name="a", input_tokens=10, output_tokens=5):
            b.http(status=429, attempt=1)
            b.http(status=200, attempt=2)
    assert rule_ids(analyze(b)) == set()


def test_unknown_usage_does_not_manufacture_findings():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for _ in range(5):
            b.llm("a", input_tokens=None, output_tokens=None, purpose="act")
    assert rule_ids(analyze(b)) == set()


def test_parallel_independent_agents_each_run_once():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        for name in ("a", "b", "c", "d"):
            with b.delegation("boss", name, f"task:{name}"):
                with b.agent_run(name):
                    b.llm(name, input_tokens=100, output_tokens=10)
    assert rule_ids(analyze(b)) == set()
