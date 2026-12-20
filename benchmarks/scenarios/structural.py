"""Scenarios for hierarchy, context, retry-layer, output and termination patterns."""

from __future__ import annotations

from agent_efficiency_inspector.testing import TraceBuilder, seg

from ..common import Scenario, expect


def recursive_agent() -> Scenario:
    b = TraceBuilder("trace-recursive-001", workflow_id="planner-service")
    runs: list[str] = []

    def nest(level: int) -> None:
        with b.agent_run("planner", task="task:build-itinerary") as run:
            runs.append(run)
            b.llm("planner", input_tokens=1000 + 300 * level, output_tokens=150, purpose="decompose", output=f"decomposition-{level}")
            b.state("planner", "planning")
            if level < 4:
                nest(level + 1)

    nest(0)
    return Scenario(
        "recursive_agent",
        "A planner agent invokes itself on the identical task five levels deep (four re-entries).",
        "positive",
        b,
        expected=[expect("AEI-002", runs, "same agent, same task fingerprint at every level")],
    )


def multi_agent_delegation_loop() -> Scenario:
    b = TraceBuilder("trace-pingpong-001", workflow_id="drafting-workflow")
    delegations: list[str] = []
    with b.agent_run("dispatcher"):
        for k in range(3):
            with b.delegation("writer", "reviewer", "task:review-draft") as d1:
                delegations.append(d1)
                with b.agent_run("reviewer"):
                    b.llm("reviewer", "example-small", input_tokens=2500, output_tokens=300, purpose="review", output=f"review-{k}")
            b.state("dispatcher", "draft_needs_changes")
            with b.delegation("reviewer", "writer", "task:fix-draft") as d2:
                delegations.append(d2)
                with b.agent_run("writer"):
                    b.llm("writer", "example-large", input_tokens=3000, output_tokens=900, purpose="rewrite", output=f"draft-{k}")
            b.state("dispatcher", "draft_needs_changes")
    return Scenario(
        "multi_agent_delegation_loop",
        "A writer and a reviewer hand the same two tasks back and forth six times with the draft state unchanged.",
        "positive",
        b,
        expected=[expect("AEI-006", delegations, "strict alternation writer<->reviewer with repeating task fingerprints")],
    )


def context_inflation() -> Scenario:
    b = TraceBuilder("trace-context-inflation-001", workflow_id="contract-assistant")
    attachment = seg("tool_result", "attachment:contract.pdf", 6000)
    calls: list[str] = []
    with b.agent_run("assistant"):
        b.tool("assistant", "read_attachment", {"file": "contract.pdf"}, result={"pages": 40})
        history: list[dict] = []
        for k in range(8):
            segs = [seg("system", "assistant-system", 300), seg("user", "task:clause-questions", 200), attachment] + list(history)
            calls.append(
                b.llm("assistant", input_tokens=sum(s["tokens"] for s in segs), output_tokens=250, purpose="clarify", segments=segs, output=f"reply-{k}", task_state="awaiting-clarification")
            )
            history.append(seg("assistant_output", f"reply:{k}", 900))
    return Scenario(
        "context_inflation",
        "A 6,000-token attachment and every earlier reply are resent on each of eight calls while the task state never moves.",
        "positive",
        b,
        expected=[expect("AEI-004", calls, "replayed tool result and replies, context growth near 2x, no progress")],
    )


def context_inflation_no_segments() -> Scenario:
    b = TraceBuilder("trace-context-inflation-nosegments-001", workflow_id="contract-assistant")
    with b.agent_run("assistant"):
        for k, tokens in enumerate([1000, 2200, 3600, 5200, 7000, 9000]):
            b.llm("assistant", input_tokens=tokens, output_tokens=250, purpose="clarify", output=f"reply-{k}", task_state="awaiting-clarification")
    return Scenario(
        "context_inflation_no_segments",
        "Input tokens grow nine-fold with no progress, but no prompt segment data exists. Replay cannot be confirmed: "
        "the analyzer must say so instead of guessing.",
        "insufficient",
        b,
        expected_insufficient=["AEI-004"],
    )


def _call_span(b: TraceBuilder, **fields):
    return b.container("llm_call", "llm", agent_name="assistant", model_provider=b.provider, model_name="example-large", **fields)


def retry_multiplication() -> Scenario:
    b = TraceBuilder("trace-retry-multiplication-001", workflow_id="summary-service")
    span_ids: list[str] = []
    with b.agent_run("assistant", status="error"):
        for app in range(1, 4):
            last_app = app == 3
            with _call_span(b, operation_id="op-1", execution_attempt=app, retry_layer="application", status="ok" if last_app else "error", error_type=None if last_app else "ServiceUnavailable") as a:
                span_ids.append(a)
                for fw in range(1, 4):
                    succeeds = last_app and fw == 3
                    usage = {"input_tokens": 2000, "output_tokens": 300} if succeeds else {}
                    with _call_span(b, operation_id="op-1", execution_attempt=fw, retry_layer="framework", status="ok" if succeeds else "error", error_type=None if succeeds else "ServiceUnavailable", **usage) as f:
                        span_ids.append(f)
                        for t in range(1, 4):
                            status = 200 if succeeds and t == 3 else 503
                            span_ids.append(b.http(status=status, attempt=t, request="POST /v1/messages"))
                    b.tick(0.4)
                b.tick(0.8)
    return Scenario(
        "retry_multiplication",
        "The application retries 3x, the framework retries 3x inside each attempt, and the HTTP client retries 3x inside "
        "each of those: 27 transport attempts for one logical call. Only the last attempt succeeds.",
        "positive",
        b,
        expected=[expect("AEI-007", span_ids, "three retrying layers; 27 underlying attempts for 1 logical operation")],
        usage_known=False,
        details={"underlying_attempts": 27, "logical_operations": 1},
    )


def hidden_sdk_retries() -> Scenario:
    b = TraceBuilder("trace-hidden-retries-001", workflow_id="chat-service")
    affected: list[str] = []
    with b.agent_run("assistant"):
        for index, statuses in enumerate(([429, 429, 200], [200], [503, 503, 503, 200])):
            with _call_span(b, input_tokens=1500, output_tokens=200, purpose="act", status="ok") as call:
                if len(statuses) > 1:
                    affected.append(call)
                for attempt, status in enumerate(statuses, start=1):
                    span = b.http(status=status, attempt=attempt)
                    if len(statuses) > 1:
                        affected.append(span)
            b.state("assistant", f"step-{index}")
    return Scenario(
        "hidden_sdk_retries",
        "Application spans show three model calls; the HTTP client made 8 requests underneath them (5 hidden retries).",
        "positive",
        b,
        expected=[expect("AEI-012", affected, "transport attempts beneath single application-level calls")],
        details={"hidden_attempts": 5},
    )


def structured_output_retry() -> Scenario:
    b = TraceBuilder("trace-structured-retry-001", workflow_id="extraction-service")
    failures: list[str] = []
    with b.agent_run("extractor", status="error"):
        for _ in range(5):
            failures.append(
                b.llm("extractor", input_tokens=3000, output_tokens=400, purpose="extract_json", status="error", error_type="SchemaValidationError", error_message="field 'total' is required but missing", output="invalid-output-1")
            )
            b.tick(0.2)
    return Scenario(
        "structured_output_retry",
        "Five calls in a row fail the same schema check with the same invalid output; the error is never fed back.",
        "positive",
        b,
        expected=[expect("AEI-008", failures, "one validation signature repeated five times")],
    )


def missing_termination() -> Scenario:
    b = TraceBuilder("trace-missing-termination-001", workflow_id="support-assistant")
    spans: list[str] = []
    with b.agent_run("assistant"):
        b.llm("assistant", input_tokens=1000, output_tokens=120, purpose="route", output="r1")
        first = b.tool("assistant", "search_kb", {"q": "reset password"}, result={"article": "KB-12"})
        b.state("assistant", "answer_ready")
        b.llm("assistant", input_tokens=1800, output_tokens=220, purpose="final_answer", output="answer")
        spans.append(b.complete("assistant"))
        for k in range(3):
            spans.append(b.llm("assistant", input_tokens=2000 + 100 * k, output_tokens=160, purpose="act", output=f"extra-{k}"))
        spans.append(b.tool("assistant", "search_kb", {"q": "reset password"}, result={"article": "KB-12"}))
    return Scenario(
        "missing_termination",
        "The task is marked complete, then the agent makes three more model calls and one repeated tool call.",
        "positive",
        b,
        expected=[
            expect("AEI-010", spans, "four calls after the completion signal"),
            expect("AEI-003", [first, spans[-1]], "the repeated search returns what the first one did"),
        ],
    )


def self_correction_cycling() -> Scenario:
    b = TraceBuilder("trace-self-correction-001", workflow_id="coding-agent")
    rounds: list[str] = []
    with b.agent_run("coder"):
        for out in ["A", "B", "A", "B", "A"]:
            rounds.append(
                b.llm("coder", input_tokens=2200, output_tokens=600, purpose="self_correction", output=f"patch-{out}", task_state="tests_failing")
            )
    return Scenario(
        "self_correction_cycling",
        "Five self-correction rounds oscillate between two patches while the tests keep failing.",
        "positive",
        b,
        expected=[expect("AEI-005", rounds, "output fingerprints repeat, state unchanged")],
    )


def unproductive_planning() -> Scenario:
    b = TraceBuilder("trace-unproductive-planning-001", workflow_id="ops-agent")
    plans: list[str] = []
    with b.agent_run("planner-agent"):
        for k in range(5):
            plans.append(
                b.llm("planner-agent", input_tokens=1800, output_tokens=350, purpose="plan", output="plan-v1" if k % 2 == 0 else f"plan-v{k}", task_state="blocked-on-input")
            )
    return Scenario(
        "unproductive_planning",
        "The planner regenerates a plan five times; no tool runs and the task state is unchanged between plans.",
        "positive",
        b,
        expected=[expect("AEI-009", plans, "four consecutive plans with no state transition")],
    )


def _long_conversation(b: TraceBuilder, breaks: dict[int, float], lost_at: set[int]) -> list[str]:
    """Six calls on a growing conversation. ``lost_at`` are the calls that find the cache empty."""
    rebuilt: list[str] = []
    for k in range(6):
        b.tick(breaks.get(k, 5.0))
        size = 60_000 + 2_000 * k
        cached = 0 if k == 0 or k in lost_at else size - 2_000
        call = b.llm(
            "coder", input_tokens=size, output_tokens=400, purpose="act", cached=cached,
            cache_write_input_tokens=size - cached, attributes={"cache_ttl_seconds": 300},
        )
        b.state("coder", f"step-{k}")
        if k in lost_at:
            rebuilt.append(call)
    return rebuilt


def cache_rebuild_after_pause() -> Scenario:
    b = TraceBuilder("trace-cache-rebuild-001", workflow_id="coding-agent")
    with b.agent_run("coder"):
        rebuilt = _long_conversation(b, {2: 1200.0, 5: 5400.0}, {2, 5})
    return Scenario(
        "cache_rebuild_after_pause",
        "A 60,000-token conversation is left idle twice for longer than the 5-minute cache lifetime, so it is processed again in full twice.",
        "positive",
        b,
        expected=[expect("AEI-013", rebuilt, "cached one call earlier, nothing read from the cache now")],
    )


def cache_kept_across_short_pauses() -> Scenario:
    b = TraceBuilder("trace-cache-kept-001", workflow_id="coding-agent")
    with b.agent_run("coder"):
        _long_conversation(b, {2: 240.0, 5: 290.0}, set())
    return Scenario(
        "cache_kept_across_short_pauses",
        "The same conversation with pauses shorter than the cache lifetime: the cache is read every time. Nothing should be flagged.",
        "negative",
        b,
    )
