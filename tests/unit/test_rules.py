"""Unit tests for every detection rule: a positive case, a negative case, insufficient evidence
where the rule has one, and at least one configurable threshold."""

from __future__ import annotations

import pytest

from agent_efficiency_inspector.detectors import RULES
from agent_efficiency_inspector.testing import TraceBuilder, seg
from tests.helpers import analyze, by_rule, rule_ids

DOCS = [f"doc-{n}" for n in range(1, 6)]


def search(b: TraceBuilder, agent="researcher", docs=DOCS, corpus="c1", **fields):
    return b.retrieval(agent, "search_docs", {"query": "retries", "top_k": 5}, docs, corpus=corpus, **fields)


# ============================================================================================
# AEI-001 blind retries
# ============================================================================================
def retry_attempts(b, n, *, error=("ValidationError", "assignee invalid"), args=None, op="op-1", succeed_last=False, gap=0.2):
    ids = []
    for k in range(1, n + 1):
        ok = succeed_last and k == n
        ids.append(
            b.tool("agent", "update_ticket", args or {"ticket": "T-5"}, result={"ok": True} if ok else None, error=None if ok else error, operation_id=op, execution_attempt=k, retry_layer="application")
        )
        b.tick(gap)
    return ids


def test_aei001_flags_identical_failures():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        ids = retry_attempts(b, 4)
    findings = by_rule(analyze(b), "AEI-001")
    assert len(findings) == 1
    f = findings[0]
    assert f.attempt_count == 4 and set(f.span_ids) == set(ids)
    assert [a.span_id for a in f.avoidable] == ids[1:]
    assert f.status == "confirmed" and f.confidence_factors[0]["factor"] == "base"


def test_aei001_transient_error_that_clears_is_legitimate():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        retry_attempts(b, 2, error=("TimeoutError", "timed out"), succeed_last=True)
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-001")
    assert any("transient" in item["reason"] for item in analysis.legitimate)


def test_aei001_transient_errors_are_flagged_only_past_the_budget():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        retry_attempts(b, 4, error=("TimeoutError", "timed out"))
    assert not by_rule(analyze(b), "AEI-001")
    b2 = TraceBuilder("t")
    with b2.agent_run("agent"):
        retry_attempts(b2, 7, error=("TimeoutError", "timed out"))
    assert by_rule(analyze(b2), "AEI-001")


def test_aei001_changing_error_or_input_is_not_blind():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for k in range(1, 4):
            b.tool("agent", "x", {"a": 1}, error=("ValidationError", f"missing field_{'abc'[k - 1]}"), operation_id="op", execution_attempt=k)
    assert not by_rule(analyze(b), "AEI-001")
    b2 = TraceBuilder("t")
    with b2.agent_run("agent"):
        for k in range(1, 4):
            b2.tool("agent", "x", {"a": k}, error=("ValidationError", "bad"), operation_id="op", execution_attempt=k)
    assert not by_rule(analyze(b2), "AEI-001")


def test_aei001_threshold_and_disable():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        retry_attempts(b, 3)
    assert by_rule(analyze(b), "AEI-001")
    assert not by_rule(analyze(b, AEI_001={"min_attempts": 4}), "AEI-001")
    disabled = analyze(b, AEI_001={"enabled": False})
    assert not by_rule(disabled, "AEI-001")
    assert next(c for c in disabled.coverage if c["rule_id"] == "AEI-001")["state"] == "disabled"


def test_aei001_failures_without_error_info_are_insufficient_evidence():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for k in range(1, 4):
            b.tool("agent", "x", {"a": 1}, operation_id="op", execution_attempt=k, status="error")
    findings = by_rule(analyze(b), "AEI-001", include_insufficient=True)
    assert [f.status for f in findings] == ["insufficient_evidence"]
    assert findings[0].confidence == 0.0 and findings[0].missing_telemetry


# ============================================================================================
# AEI-002 recursive agent execution
# ============================================================================================
def nested(b, levels, tasks):
    def go(level):
        with b.agent_run("planner", task=tasks[level] if tasks else None):
            b.llm("planner", input_tokens=100, output_tokens=10, purpose="decompose")
            if level + 1 < levels:
                go(level + 1)

    go(0)


def test_aei002_flags_same_agent_same_task_nesting():
    b = TraceBuilder("t")
    nested(b, 4, ["task:x"] * 4)
    findings = by_rule(analyze(b), "AEI-002")
    assert len(findings) == 1 and findings[0].attempt_count == 4 and findings[0].metrics["recursion_depth"] == 4


def test_aei002_decomposition_with_changing_tasks_is_legitimate():
    b = TraceBuilder("t")
    nested(b, 4, [f"task:{k}" for k in range(4)])
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-002")
    assert any("decomposition" in item["reason"] for item in analysis.legitimate)


def test_aei002_unknown_tasks_are_insufficient_unless_not_required():
    b = TraceBuilder("t")
    nested(b, 4, None)
    assert [f.status for f in by_rule(analyze(b), "AEI-002", include_insufficient=True)] == ["insufficient_evidence"]
    assert not by_rule(analyze(b, AEI_002={"require_task_fingerprint": False}), "AEI-002", include_insufficient=True)


def test_aei002_threshold():
    b = TraceBuilder("t")
    nested(b, 3, ["task:x"] * 3)
    assert by_rule(analyze(b), "AEI-002")
    assert not by_rule(analyze(b, AEI_002={"min_repeats": 3}), "AEI-002")


# ============================================================================================
# AEI-003 tool-call cycling
# ============================================================================================
def repeat_search(b, times, docs=DOCS, corpus="c1", **kw):
    ids = []
    with b.agent_run("researcher"):
        for _ in range(times):
            b.llm("researcher", input_tokens=500, output_tokens=40, purpose="act")
            ids.append(search(b, docs=docs, corpus=corpus, **kw))
    return ids


def test_aei003_flags_repeated_identical_calls_with_unchanged_results():
    b = TraceBuilder("t")
    ids = repeat_search(b, 4)
    f = by_rule(analyze(b), "AEI-003")[0]
    assert set(f.span_ids) == set(ids) and f.metrics["duplicate_calls"] == 3
    assert any(a.basis.startswith("LLM call that re-issued") for a in f.avoidable)


def test_aei003_changed_results_or_corpus_are_not_cycling():
    b = TraceBuilder("t")
    with b.agent_run("researcher"):
        for k in range(4):
            search(b, docs=DOCS + [f"new-{k}"], corpus=f"c{k}")
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-003")
    assert any("changed" in item["reason"] for item in analysis.legitimate)


def test_aei003_same_documents_but_new_corpus_version_is_not_flagged():
    b = TraceBuilder("t")
    with b.agent_run("researcher"):
        for k in range(4):
            search(b, corpus=f"corpus-v{k}")
    assert not by_rule(analyze(b), "AEI-003")


def test_aei003_freshness_window_and_ignore_list():
    b = TraceBuilder("t")
    with b.agent_run("researcher"):
        for _ in range(4):
            search(b)
            b.tick(3600)
    assert by_rule(analyze(b), "AEI-003")
    assert not by_rule(analyze(b, AEI_003={"freshness_windows": {"search_docs": 60}}), "AEI-003")
    assert not by_rule(analyze(b, AEI_003={"ignore_tools": ["search_docs"]}), "AEI-003")


def test_aei003_threshold():
    b = TraceBuilder("t")
    repeat_search(b, 2)
    (finding,) = by_rule(analyze(b), "AEI-003")
    assert finding.severity in ("low", "medium")  # one repeat never fails a build on "high"
    assert not by_rule(analyze(b, AEI_003={"min_repeats": 3}), "AEI-003")


def test_aei003_spares_a_model_call_that_also_asked_for_something_new():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=100, output_tokens=5)
        b.tool("a", "read", {"f": 1}, result="one")
        b.llm("a", input_tokens=100, output_tokens=5)
        repeated = b.tool("a", "read", {"f": 1}, result="one")
        b.tool("a", "read", {"f": 2}, result="two")
    (finding,) = by_rule(analyze(b), "AEI-003")
    assert [s.span_id for s in finding.avoidable] == [repeated]


def _repeat_with_outcomes(*outcomes):
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for outcome in outcomes:
            b.llm("a", input_tokens=100, output_tokens=5)
            if outcome is None:
                b.tool("a", "read", {"f": 1})
            elif outcome.startswith("!"):
                b.tool("a", "read", {"f": 1}, status="error", error_type="E", error_message=outcome)
            else:
                b.tool("a", "read", {"f": 1}, result=outcome)
    return by_rule(analyze(b), "AEI-003")


def test_aei003_describes_a_group_that_mixes_failures_and_results():
    (finding,) = _repeat_with_outcomes("!down", "!down", "!down", "r", "r")
    assert finding.metrics["repeated_outcome"] == "mixed" and finding.metrics["duplicate_calls"] == 3
    assert "only outcomes already seen" in finding.summary and "2 different outcomes" in finding.evidence[1].detail
    assert "Memoize" in finding.remediation[0].title
    # Below min_failed_repeats the failures drop out and only the repeated result is left.
    (finding,) = _repeat_with_outcomes("!down", "!down", "r", "r")
    assert finding.metrics["repeated_outcome"] == "result" and finding.metrics["duplicate_calls"] == 1


def test_aei003_two_calls_without_a_recorded_outcome_are_not_an_exact_repeat():
    assert not _repeat_with_outcomes(None, None)
    (finding,) = _repeat_with_outcomes(None, None, None)
    assert "no recorded outcome" in finding.summary


def test_aei003_stays_fast_when_one_call_repeats_thousands_of_times():
    import time

    b = TraceBuilder("t")
    with b.agent_run("a"):
        for _ in range(3000):
            b.llm("a", input_tokens=100, output_tokens=5)
            b.tool("a", "read", {"f": 1}, result="r")
    start = time.perf_counter()
    (finding,) = by_rule(analyze(b), "AEI-003")
    assert len(finding.avoidable) == 2 * 2999
    assert time.perf_counter() - start < 5  # took about 8 s when every duplicate scanned the whole trace


def test_aei003_missing_argument_fingerprints_are_insufficient_evidence():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for _ in range(3):
            b._add("tool_call", "tool", {"tool_name": "x", "status": "ok"}, duration=0.1)
    assert [f.status for f in by_rule(analyze(b), "AEI-003", include_insufficient=True)] == ["insufficient_evidence"]


def test_aei003_leaves_explicit_retries_to_aei001():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        retry_attempts(b, 4)
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-003") and by_rule(analysis, "AEI-001")


# ============================================================================================
# AEI-004 context replay
# ============================================================================================
def prompt_with_docs(copies):
    return [seg("system", "sys", 300), seg("user", "task", 200)] + [seg("document", f"content:{d}", 900) for _ in range(copies) for d in DOCS]


def test_aei004_flags_duplicate_documents_inside_prompts():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for copies in (1, 2, 3):
            segs = prompt_with_docs(copies)
            b.llm("agent", input_tokens=sum(s["tokens"] for s in segs), output_tokens=100, segments=segs, purpose="assess")
    f = by_rule(analyze(b), "AEI-004")[0]
    assert f.metrics["intra_duplicate_tokens"] == 4500 + 9000
    assert all(a.scope == "input" for a in f.avoidable)


def test_aei004_static_prompt_parts_never_count_as_replay():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for k in range(6):
            segs = [seg("system", "sys", 3000), seg("user", "task", 500), seg("tools_schema", "tools", 2000)]
            b.llm("agent", input_tokens=5500, output_tokens=100, segments=segs, purpose="act", task_state=f"s{k}")
    assert not by_rule(analyze(b), "AEI-004", include_insufficient=True)


def test_aei004_cross_call_replay_needs_low_progress_and_growth():
    def run(progress):
        b = TraceBuilder("t")
        attachment = seg("tool_result", "att", 6000)
        history = []
        with b.agent_run("agent"):
            for k in range(6):
                segs = [seg("system", "sys", 300), attachment] + list(history)
                b.llm("agent", input_tokens=sum(s["tokens"] for s in segs), output_tokens=100, segments=segs, purpose="act", task_state=f"s{k}" if progress else "same")
                history.append(seg("assistant_output", f"reply{k}", 900))
        return analyze(b)

    assert by_rule(run(progress=False), "AEI-004")
    assert not by_rule(run(progress=True), "AEI-004")


def test_aei004_separate_agent_runs_do_not_share_a_context():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        for _k in range(4):
            with b.agent_run("worker"):
                segs = prompt_with_docs(1)
                b.llm("worker", input_tokens=sum(s["tokens"] for s in segs), output_tokens=50, segments=segs, purpose="act", task_state="same")
    assert not by_rule(analyze(b), "AEI-004", include_insufficient=True)


def test_aei004_growth_without_segments_is_insufficient_evidence():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for tokens in (1000, 2500, 4500, 7000, 10000):
            b.llm("agent", input_tokens=tokens, output_tokens=50, purpose="act", task_state="same")
    findings = by_rule(analyze(b), "AEI-004", include_insufficient=True)
    assert [f.status for f in findings] == ["insufficient_evidence"]
    assert "prompt_segments" in findings[0].missing_telemetry[0]


def test_aei004_threshold():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        for copies in (1, 2, 3):
            segs = prompt_with_docs(copies)
            b.llm("agent", input_tokens=sum(s["tokens"] for s in segs), output_tokens=100, segments=segs, purpose="assess")
    assert not by_rule(analyze(b, AEI_004={"min_flagged_calls": 3}), "AEI-004")


# ============================================================================================
# AEI-005 self-correction cycling
# ============================================================================================
def corrections(b, outputs, states=None):
    ids = []
    with b.agent_run("coder"):
        for index, out in enumerate(outputs):
            extra = {"task_state": states[index]} if states else {}
            ids.append(b.llm("coder", input_tokens=2000, output_tokens=500, purpose="self_correction", output=out, **extra))
    return ids


def test_aei005_flags_oscillating_outputs():
    b = TraceBuilder("t")
    ids = corrections(b, ["A", "B", "A", "B"], ["bad"] * 4)
    f = by_rule(analyze(b), "AEI-005")[0]
    assert set(f.span_ids) == set(ids) and f.metrics["stalled_rounds"] >= 2


def test_aei005_converging_corrections_are_legitimate():
    b = TraceBuilder("t")
    corrections(b, ["v1", "v2", "v3"], ["tests-fail-3", "tests-fail-1", "tests-pass"])
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-005")
    assert any("changed the output and the state" in item["reason"] for item in analysis.legitimate)


def test_aei005_without_fingerprints_is_insufficient_and_threshold_applies():
    b = TraceBuilder("t")
    with b.agent_run("coder"):
        for _ in range(3):
            b.llm("coder", input_tokens=10, output_tokens=5, purpose="self_correction")
    assert [f.status for f in by_rule(analyze(b), "AEI-005", include_insufficient=True)] == ["insufficient_evidence"]
    b2 = TraceBuilder("t")
    corrections(b2, ["A", "A", "A"], ["bad"] * 3)
    assert by_rule(analyze(b2), "AEI-005")
    assert not by_rule(analyze(b2, AEI_005={"min_attempts": 4}), "AEI-005")


# ============================================================================================
# AEI-006 multi-agent ping-pong / repeated delegation
# ============================================================================================
def delegate_repeatedly(b, times, *, task="task:x", progress=False, state="same"):
    with b.agent_run("boss"):
        for k in range(times):
            with b.delegation("boss", "worker", task):
                with b.agent_run("worker"):
                    b.llm("worker", input_tokens=1000, output_tokens=100, purpose="act")
                    if progress:
                        b.tool("worker", "fetch", {"n": k}, result={"r": k})
            b.state("boss", f"s{k}" if progress else state)


def test_aei006_flags_repeated_identical_delegation_without_progress():
    b = TraceBuilder("t")
    delegate_repeatedly(b, 4)
    f = by_rule(analyze(b), "AEI-006")[0]
    assert f.metrics["delegation_cycles"] == 4 and f.metrics["repeated_cycles"] == 3


def test_aei006_progress_between_cycles_is_not_flagged():
    b = TraceBuilder("t")
    delegate_repeatedly(b, 4, progress=True)
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-006")
    assert any("progress" in item["reason"] for item in analysis.legitimate)


def test_aei006_changed_tasks_are_new_work():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        for k in range(4):
            with b.delegation("boss", "worker", f"task:{k}"):
                with b.agent_run("worker"):
                    b.llm("worker", input_tokens=10, output_tokens=5)
    assert not by_rule(analyze(b), "AEI-006", include_insufficient=True)


def test_aei006_strict_alternation_is_ping_pong():
    b = TraceBuilder("t")
    with b.agent_run("dispatcher"):
        for _ in range(3):
            with b.delegation("a", "b", "task:review"):
                with b.agent_run("b"):
                    b.llm("b", input_tokens=10, output_tokens=5)
            with b.delegation("b", "a", "task:fix"):
                with b.agent_run("a"):
                    b.llm("a", input_tokens=10, output_tokens=5)
            b.state("dispatcher", "same")
    findings = by_rule(analyze(b), "AEI-006")
    assert len(findings) == 1 and "back and forth" in findings[0].summary


def test_aei006_unknown_task_identity_is_insufficient():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        for _ in range(3):
            with b.delegation("boss", "worker"):
                with b.agent_run("worker"):
                    b.llm("worker", input_tokens=10, output_tokens=5)
    assert [f.status for f in by_rule(analyze(b), "AEI-006", include_insufficient=True)] == ["insufficient_evidence"]


def test_aei006_without_progress_telemetry_still_flags_at_lower_confidence():
    with_state = TraceBuilder("t")
    delegate_repeatedly(with_state, 4)
    without = TraceBuilder("t")
    with without.agent_run("boss"):
        for _ in range(4):
            with without.delegation("boss", "worker", "task:x"):
                with without.agent_run("worker"):
                    without.llm("worker", input_tokens=10, output_tokens=5)
    high = by_rule(analyze(with_state), "AEI-006")[0].confidence
    low = by_rule(analyze(without), "AEI-006")[0]
    assert low.confidence < high and any(c["factor"] == "progress_unobservable" for c in low.confidence_factors)


def test_aei006_implicit_delegation_from_nested_agent_runs():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        for _k in range(4):
            with b.agent_run("worker", task="task:x"):
                b.llm("worker", input_tokens=10, output_tokens=5)
            b.state("boss", "same")
    assert by_rule(analyze(b), "AEI-006")


def test_aei006_threshold():
    b = TraceBuilder("t")
    delegate_repeatedly(b, 3)
    assert by_rule(analyze(b), "AEI-006")
    assert not by_rule(analyze(b, AEI_006={"min_repeats": 4}), "AEI-006")


# ============================================================================================
# AEI-007 retry multiplication
# ============================================================================================
def layered(b, app=3, fw=3, tr=3, status=503):
    ids = []
    with b.agent_run("agent"):
        for a in range(1, app + 1):
            with b.container("llm_call", "llm", agent_name="agent", operation_id="op", execution_attempt=a, retry_layer="application") as aid:
                ids.append(aid)
                for f in range(1, fw + 1):
                    with b.container("llm_call", "llm", agent_name="agent", operation_id="op", execution_attempt=f, retry_layer="framework") as fid:
                        ids.append(fid)
                        for t in range(1, tr + 1):
                            ids.append(b.http(status=status, attempt=t))
    return ids


def test_aei007_flags_nested_layers_using_observed_attempts():
    b = TraceBuilder("t")
    ids = layered(b)
    analysis = analyze(b)
    f = by_rule(analysis, "AEI-007")[0]
    assert f.attempt_count == 27 and set(f.span_ids) == set(ids)
    assert analysis.metrics["RAR"].value == 27
    assert not by_rule(analysis, "AEI-001") and not by_rule(analysis, "AEI-012")


def test_aei007_single_retrying_layer_is_not_multiplication():
    b = TraceBuilder("t")
    layered(b, app=1, fw=1, tr=5)
    assert not by_rule(analyze(b), "AEI-007")


def test_aei007_threshold_on_total_attempts():
    b = TraceBuilder("t")
    layered(b, app=2, fw=2, tr=1)
    assert not by_rule(analyze(b), "AEI-007")
    assert by_rule(analyze(b, AEI_007={"min_total_attempts": 4}), "AEI-007")


# ============================================================================================
# AEI-008 structured-output retry loops
# ============================================================================================
def schema_failures(b, n, messages):
    ids = []
    with b.agent_run("extractor"):
        for k in range(n):
            ids.append(b.llm("extractor", input_tokens=1000, output_tokens=100, purpose="extract_json", status="error", error_type="SchemaValidationError", error_message=messages[k % len(messages)], output="bad"))
    return ids


def test_aei008_flags_repeated_identical_schema_failure():
    b = TraceBuilder("t")
    ids = schema_failures(b, 4, ["field 'total' is required"])
    f = by_rule(analyze(b), "AEI-008")[0]
    assert set(f.span_ids) == set(ids)
    assert [a.span_id for a in f.avoidable] == ids[2:]


def test_aei008_changing_validation_errors_are_progress():
    b = TraceBuilder("t")
    schema_failures(b, 3, ["missing total", "total must be a number", "currency not allowed"])
    analysis = analyze(b)
    assert not by_rule(analysis, "AEI-008")
    assert any("changed between attempts" in item["reason"] for item in analysis.legitimate)


def test_aei008_threshold_and_non_schema_errors():
    b = TraceBuilder("t")
    schema_failures(b, 3, ["same"])
    assert by_rule(analyze(b), "AEI-008")
    assert not by_rule(analyze(b, AEI_008={"min_attempts": 4}), "AEI-008")
    other = TraceBuilder("t")
    with other.agent_run("a"):
        for _ in range(4):
            other.llm("a", input_tokens=1, output_tokens=1, status="error", error_type="RateLimitError", error_message="slow down")
    assert not by_rule(analyze(other), "AEI-008")


# ============================================================================================
# AEI-009 unproductive planning
# ============================================================================================
def plans(b, n, *, progress=False):
    ids = []
    with b.agent_run("planner"):
        for k in range(n):
            ids.append(b.llm("planner", input_tokens=500, output_tokens=100, purpose="plan", output="same-plan", task_state=f"s{k}" if progress else "stuck"))
    return ids


def test_aei009_flags_replanning_without_progress():
    b = TraceBuilder("t")
    ids = plans(b, 5)
    f = by_rule(analyze(b), "AEI-009")[0]
    assert set(f.span_ids) == set(ids) and f.metrics["stalled_plans"] == 4


def test_aei009_replanning_with_progress_is_fine():
    b = TraceBuilder("t")
    plans(b, 5, progress=True)
    assert not by_rule(analyze(b), "AEI-009", include_insufficient=True)


def test_aei009_without_progress_telemetry_is_insufficient_and_threshold():
    b = TraceBuilder("t")
    with b.agent_run("planner"):
        for _ in range(5):
            b.llm("planner", input_tokens=500, output_tokens=100, purpose="plan")
    assert [f.status for f in by_rule(analyze(b), "AEI-009", include_insufficient=True)] == ["insufficient_evidence"]
    b2 = TraceBuilder("t")
    plans(b2, 4)
    assert by_rule(analyze(b2), "AEI-009")
    assert not by_rule(analyze(b2, AEI_009={"min_stalled_plans": 4}), "AEI-009")


# ============================================================================================
# AEI-010 missing termination
# ============================================================================================
def finished_then_continues(b, post_purpose="act", agent_for_completion="agent", n_post=3):
    with b.agent_run("agent"):
        b.llm("agent", input_tokens=100, output_tokens=10, purpose="route")
        b.complete(agent_for_completion)
        post = [b.llm("agent", input_tokens=100, output_tokens=10, purpose=post_purpose) for _ in range(n_post)]
    return post


def test_aei010_flags_calls_after_root_completion():
    b = TraceBuilder("t")
    post = finished_then_continues(b)
    f = by_rule(analyze(b), "AEI-010")[0]
    assert set(post) <= set(f.span_ids) and f.metrics["post_completion_llm_calls"] == 3


def test_aei010_allowed_wrap_up_purposes_are_fine():
    b = TraceBuilder("t")
    finished_then_continues(b, post_purpose="cleanup")
    assert not by_rule(analyze(b), "AEI-010")


def test_aei010_subtask_completion_is_not_termination():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        with b.delegation("boss", "worker", "task:x"):
            with b.agent_run("worker"):
                b.llm("worker", input_tokens=10, output_tokens=5)
                b.complete("worker")
        for _ in range(3):
            b.llm("boss", input_tokens=10, output_tokens=5, purpose="act")
    assert not by_rule(analyze(b), "AEI-010")


def test_aei010_without_a_completion_signal_cannot_judge_and_threshold():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        b.llm("agent", input_tokens=1, output_tokens=1)
    analysis = analyze(b)
    assert next(c for c in analysis.coverage if c["rule_id"] == "AEI-010")["state"] == "insufficient_telemetry"
    b2 = TraceBuilder("t")
    finished_then_continues(b2, n_post=2)
    assert by_rule(analyze(b2), "AEI-010")
    assert not by_rule(analyze(b2, AEI_010={"min_post_events": 3}), "AEI-010")


# ============================================================================================
# AEI-011 tool-result amplification
# ============================================================================================
def summarize_times(b, n, *, instruction="instruction:summarize", docs=DOCS, tokens=900):
    ids = []
    with b.agent_run("pipeline"):
        for k in range(n):
            segs = [seg("system", "sys", 200), seg("user", instruction, 100)] + [seg("document", f"content:{d}", tokens) for d in docs]
            ids.append(b.llm("pipeline", input_tokens=sum(s["tokens"] for s in segs), output_tokens=300, purpose="summarize", segments=segs, output=f"s{k}"))
    return ids


def test_aei011_flags_reprocessing_an_unchanged_source_set():
    b = TraceBuilder("t")
    ids = summarize_times(b, 3)
    f = by_rule(analyze(b), "AEI-011")[0]
    assert set(f.span_ids) == set(ids) and [a.span_id for a in f.avoidable] == ids[1:]


def test_aei011_different_instructions_or_sources_are_legitimate():
    b = TraceBuilder("t")
    with b.agent_run("pipeline"):
        for k in range(3):
            segs = [seg("system", "sys", 200), seg("user", f"instruction:{k}", 100)] + [seg("document", f"content:{d}", 900) for d in DOCS]
            b.llm("pipeline", input_tokens=sum(s["tokens"] for s in segs), output_tokens=300, purpose="summarize", segments=segs)
    assert not by_rule(analyze(b), "AEI-011")
    b2 = TraceBuilder("t")
    with b2.agent_run("pipeline"):
        for k in range(3):
            segs = [seg("system", "sys", 200), seg("user", "i", 100), seg("document", f"content:new-{k}", 900)]
            b2.llm("pipeline", input_tokens=sum(s["tokens"] for s in segs), output_tokens=300, purpose="summarize", segments=segs)
    assert not by_rule(analyze(b2), "AEI-011")


def test_aei011_small_sources_threshold_and_missing_sources():
    b = TraceBuilder("t")
    summarize_times(b, 3, docs=["d1"], tokens=50)
    assert not by_rule(analyze(b), "AEI-011")
    b2 = TraceBuilder("t")
    summarize_times(b2, 3)
    assert not by_rule(analyze(b2, AEI_011={"min_repeats": 4}), "AEI-011")
    b3 = TraceBuilder("t")
    with b3.agent_run("p"):
        for _ in range(3):
            b3.llm("p", input_tokens=500, output_tokens=50, purpose="summarize")
    assert [f.status for f in by_rule(analyze(b3), "AEI-011", include_insufficient=True)] == ["insufficient_evidence"]


# ============================================================================================
# AEI-012 hidden SDK retries
# ============================================================================================
def llm_with_transport(b, statuses):
    with b.container("llm_call", "llm", agent_name="agent", model_provider="example_provider", model_name="example-large", input_tokens=100, output_tokens=10) as call:
        ids = [b.http(status=s, attempt=i) for i, s in enumerate(statuses, start=1)]
    return call, ids


def test_aei012_flags_transport_attempts_beneath_one_call():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        call, ids = llm_with_transport(b, [429, 429, 200])
    f = by_rule(analyze(b), "AEI-012")[0]
    assert f.metrics["hidden_attempts"] == 2 and set(f.span_ids) == {call, *ids}


def test_aei012_single_attempts_are_fine_and_threshold():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        llm_with_transport(b, [200])
        llm_with_transport(b, [200])
    assert not by_rule(analyze(b), "AEI-012")
    b2 = TraceBuilder("t")
    with b2.agent_run("agent"):
        llm_with_transport(b2, [429, 200])
    assert not by_rule(analyze(b2), "AEI-012")
    assert by_rule(analyze(b2, AEI_012={"min_hidden_attempts": 1}), "AEI-012")


def test_aei012_without_transport_spans_cannot_judge():
    b = TraceBuilder("t")
    with b.agent_run("agent"):
        b.llm("agent", input_tokens=1, output_tokens=1)
    assert next(c for c in analyze(b).coverage if c["rule_id"] == "AEI-012")["state"] == "insufficient_telemetry"


# ============================================================================================
# AEI-013 cache rebuilds
# ============================================================================================
def conversation(*calls: dict, ttl: int | None = 300) -> TraceBuilder:
    """Each call: size, cached, the pause before it, and any extra fields."""
    b = TraceBuilder("t")
    with b.agent_run("coder"):
        for call in calls:
            fields = dict(call)
            size, cached = fields.pop("size"), fields.pop("cached")
            b.tick(fields.pop("pause", 5))
            attributes = {**({"cache_ttl_seconds": ttl} if ttl else {}), **fields.pop("attributes", {})}
            fields.setdefault("cache_write_input_tokens", None if cached is None else size - cached)
            b.llm("coder", input_tokens=size, output_tokens=10, cached=cached, attributes=attributes, **fields)
    return b


WARM = {"size": 50_000, "cached": 48_000}


def test_aei013_a_pause_longer_than_the_cache_lifetime():
    analysis = analyze(conversation(WARM, {"size": 51_000, "cached": 0, "pause": 1200}))
    (f,) = by_rule(analysis, "AEI-013")
    assert f.metrics["recached_tokens"] == 50_000 and f.metrics["after_cache_expired"] == 1
    assert "idle" in f.root_cause
    assert analysis.avoidable.total_tokens == 0  # dearer, not avoidable


@pytest.mark.parametrize("ttl", [300, None])
def test_aei013_does_not_guess_the_cause(ttl):
    (f,) = by_rule(analyze(conversation(WARM, {"size": 51_000, "cached": 0, "pause": 60 if ttl else 9000}, ttl=ttl)), "AEI-013")
    assert f.metrics["after_cache_expired"] == 0 and f.metrics["cause_unknown"] == 1
    assert "does not show why" in f.root_cause


def test_aei013_a_one_hour_cache_outlives_a_twenty_minute_pause():
    (f,) = by_rule(analyze(conversation(WARM, {"size": 51_000, "cached": 0, "pause": 1200}, ttl=3600)), "AEI-013")
    assert f.metrics["after_cache_expired"] == 0


@pytest.mark.parametrize(
    "after",
    [
        {"size": 51_000, "cached": 50_000, "pause": 1200},  # the cache was read
        {"size": 51_000, "cached": 30_000, "pause": 1200},  # most of it was
        {"size": 12_000, "cached": 0, "pause": 1200},  # trimmed or restarted
        {"size": 51_000, "cached": 0, "attributes": {"context_compacted": True}},
        {"size": 51_000, "cached": 0, "model": "example-small"},  # caches are per model
        {"size": 51_000, "cached": None, "pause": 1200},  # unknown is not zero
    ],
)
def test_aei013_ordinary_changes_are_not_flagged(after):
    assert not by_rule(analyze(conversation(WARM, after)), "AEI-013")


def test_aei013_a_conversation_that_was_never_cached_lost_nothing():
    assert not by_rule(analyze(conversation({"size": 50_000, "cached": 0, "cache_write_input_tokens": 0}, {"size": 51_000, "cached": 0})), "AEI-013")


def test_aei013_threshold_and_coverage():
    small = conversation({"size": 10_000, "cached": 9_000}, {"size": 10_500, "cached": 0, "pause": 1200})
    assert _states(small)["AEI-013"] == "not_applicable"
    assert by_rule(analyze(small, AEI_013={"min_context_tokens": 5_000}), "AEI-013")
    unseen = conversation({"size": 50_000, "cached": None}, {"size": 51_000, "cached": None})
    assert _states(unseen)["AEI-013"] == "insufficient_telemetry"


def test_aei013_ignores_the_frameworks_own_helpers():
    b = conversation(WARM, {"size": 51_000, "cached": 0, "pause": 1200})
    run = next(e for e in b.events if e["event_type"] == "agent_run")
    assert by_rule(analyze(b), "AEI-013")
    run["attributes"] = {"background_run": True}
    assert not by_rule(analyze(b), "AEI-013")


def test_aei013_two_agents_do_not_share_a_cache():
    b = TraceBuilder("t")
    for _ in range(2):
        with b.agent_run("coder"):
            b.llm("coder", input_tokens=50_000, output_tokens=1, cached=0, cache_write_input_tokens=50_000)
    assert not by_rule(analyze(b), "AEI-013")


# ============================================================================================
# cross-cutting
# ============================================================================================
def test_every_rule_has_complete_metadata():
    assert len(RULES) == 13
    for rule_id, rule in RULES.items():
        assert rule_id == rule.rule_id and rule_id.startswith("AEI-")
        assert rule.name and rule.description and rule.detection_logic and rule.confidence_model
        assert rule.required_telemetry and rule.false_positive_notes and rule.remediation_summary
        assert rule.severity in ("info", "low", "medium", "high", "critical")
        assert isinstance(rule.defaults, dict) and rule.defaults


def test_every_finding_carries_evidence_confidence_factors_and_remediation():
    b = TraceBuilder("t")
    delegate_repeatedly(b, 4)
    for f in analyze(b).findings:
        if f.status == "insufficient_evidence":
            continue
        assert f.evidence and f.root_cause and f.baseline_assumption
        assert abs(sum(c["delta"] for c in f.confidence_factors) - f.confidence) < 0.02 or f.confidence in (0.05, 0.99)
        assert f.remediation and f.remediation[0].validation_steps


def test_incomplete_trace_findings_are_provisional_never_confirmed():
    b = TraceBuilder("t")
    for _ in range(4):
        b.llm("researcher", input_tokens=10, output_tokens=5, purpose="act", parent="missing-root")
        search(b, parent="missing-root")
    analysis = analyze(b)
    findings = by_rule(analysis, "AEI-003")
    assert findings and all(f.status == "provisional" for f in findings)
    assert analysis.completeness.complete is False


def test_a_model_call_that_only_repeats_two_different_calls_is_avoidable_once():
    def trace(*, extra: bool):
        b = TraceBuilder("t")
        with b.agent_run("a"):
            for turn in range(2):
                b.llm("a", input_tokens=100, output_tokens=10)
                b.tool("a", "read", {"path": "x"}, result="X")
                b.tool("a", "read", {"path": "y"}, result="Y")
                if extra and turn:
                    b.tool("a", "read", {"path": "z"}, result="Z")
            b.llm("a", input_tokens=100, output_tokens=10)
        return analyze(b)

    both = trace(extra=False)
    assert len(by_rule(both, "AEI-003")) == 2
    assert both.avoidable.input_tokens == 100
    assert sum(f.tokens["estimated_avoidable"]["input_tokens"] for f in by_rule(both, "AEI-003")) == 100
    assert trace(extra=True).avoidable.input_tokens == 0  # it also asked for something new


def _states(b: TraceBuilder) -> dict[str, str]:
    return {c["rule_id"]: c["state"] for c in analyze(b).coverage}


def test_a_pattern_that_did_not_come_up_is_told_apart_from_one_that_could_not_be_seen():
    bare, tagged = TraceBuilder("t"), TraceBuilder("t")
    for b, purpose in ((bare, None), (tagged, "act")):
        with b.agent_run("a"):
            b.llm("a", input_tokens=1, output_tokens=1, purpose=purpose)
    for rule_id in ("AEI-005", "AEI-009", "AEI-011"):
        assert _states(bare)[rule_id] == "insufficient_telemetry"
        assert _states(tagged)[rule_id] == "not_applicable"
    assert _states(bare)["AEI-001"] == "not_applicable"  # nothing failed, so nothing was retried blindly


def test_rule_coverage_lists_every_rule():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=1, output_tokens=1)
    coverage = analyze(b).coverage
    assert [c["rule_id"] for c in coverage] == list(RULES)


@pytest.mark.parametrize("rule_id", list(RULES))
def test_empty_trace_produces_no_findings_for_any_rule(rule_id):
    b = TraceBuilder("t")
    with b.agent_run("a"):
        pass
    assert rule_id not in rule_ids(analyze(b))


def test_every_remediation_example_is_valid_python_and_the_docs_are_current():
    import ast
    import subprocess
    import sys
    from pathlib import Path

    from agent_efficiency_inspector.schema import Finding

    for rule in RULES.values():
        sample = Finding(rule.rule_id, rule.name, rule.severity, 0.8, "confirmed", "t", "", attempt_count=4)
        steps = rule.remediate(sample)
        assert steps and all(step.validation_steps for step in steps)
        for step in steps:
            if step.example_code:
                ast.parse(step.example_code)  # raises SyntaxError if the snippet we ship is broken
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, str(root / "scripts" / "gen_rule_docs.py"), "--check"], capture_output=True, text=True, cwd=root)
    assert result.returncode == 0, result.stdout + "run: python scripts/gen_rule_docs.py"
