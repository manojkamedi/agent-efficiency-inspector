"""Baseline, legitimate-behaviour and single-rule loop scenarios."""

from __future__ import annotations

from manoj_agent_efficiency_inspector.testing import TraceBuilder, seg

from ..common import Scenario, expect

SYS = seg("system", "assistant-system", 400)


def normal_success() -> Scenario:
    b = TraceBuilder("trace-normal-001", workflow_id="support-assistant")
    with b.agent_run("assistant"):
        b.llm("assistant", input_tokens=900, output_tokens=120, purpose="route", segments=[SYS, seg("user", "q:where-is-my-order", 500)], output="r1")
        b.tool("assistant", "lookup_order", {"order": "A-1001"}, result={"status": "shipped"})
        b.state("assistant", "order_found")
        b.llm("assistant", input_tokens=1500, output_tokens=150, purpose="route", segments=[SYS, seg("user", "q:where-is-my-order", 500), seg("tool_result", "order:A-1001", 600)], output="r2")
        b.tool("assistant", "get_tracking", {"carrier": "ups", "id": "T-77"}, result={"eta": "tomorrow"})
        b.state("assistant", "tracking_found")
        b.llm("assistant", input_tokens=2100, output_tokens=200, purpose="final_answer", segments=[SYS, seg("user", "q:where-is-my-order", 500), seg("tool_result", "order:A-1001", 600), seg("tool_result", "tracking:T-77", 600)], output="answer")
        b.complete("assistant")
    return Scenario("normal_success", "A short, efficient run: three model calls, two distinct tool calls, completion.", "negative", b, task_success=True)


def legit_transient_retry() -> Scenario:
    b = TraceBuilder("trace-legit-retry-001", workflow_id="billing-assistant")
    with b.agent_run("assistant"):
        b.llm("assistant", input_tokens=1100, output_tokens=140, purpose="route", output="r1")
        b.tool("assistant", "fetch_invoice", {"id": "INV-77"}, error=("TimeoutError", "request timed out after 30s"), operation_id="op-1", execution_attempt=1, retry_layer="application", duration=30.0)
        b.tick(2.0)
        b.tool("assistant", "fetch_invoice", {"id": "INV-77"}, result={"total": 120}, operation_id="op-1", execution_attempt=2, retry_layer="application")
        b.state("assistant", "invoice_found")
        b.llm("assistant", input_tokens=1700, output_tokens=180, purpose="final_answer", output="answer")
        b.complete("assistant")
    return Scenario("legit_transient_retry", "One timeout, a short wait, then success. A legitimate transient retry: nothing should be flagged.", "negative", b, task_success=True)


def identical_tool_failure() -> Scenario:
    b = TraceBuilder("trace-tool-failure-001", workflow_id="crm-agent")
    tool_ids = []
    with b.agent_run("crm-agent", status="error"):
        for k in range(5):
            b.llm("crm-agent", input_tokens=1200 + 250 * k, output_tokens=90, purpose="act", output=f"call-{k}")
            tool_ids.append(
                b.tool("crm-agent", "lookup_customer", {"id": "C-1042"}, error=("ToolError", f"customer record is locked by session {8800 + k}"))
            )
            b.state("crm-agent", "lookup_failing")
    return Scenario(
        "identical_tool_failure",
        "The model calls the same tool with the same arguments five times and gets the same error every time "
        "(the error text carries a changing session number, which normalization removes).",
        "positive",
        b,
        expected=[expect("AEI-003", tool_ids, "same tool, same arguments, same error signature")],
    )


def repeated_document_retrieval() -> Scenario:
    b = TraceBuilder("trace-repeated-retrieval-001", workflow_id="research-agent")
    retrievals = []
    with b.agent_run("researcher"):
        for k in range(4):
            b.llm("researcher", "example-small", input_tokens=900 + 120 * k, output_tokens=70, purpose="search_again", output=f"q{k}")
            retrievals.append(b.retrieval("researcher", "search_docs", {"query": "agent retry loops", "top_k": 5}, [f"doc-{n}" for n in range(1, 6)], corpus="corpus-v1"))
            b.state("researcher", "searching")
        b.llm("researcher", "example-small", input_tokens=1500, output_tokens=200, purpose="final_answer", output="answer")
        b.complete("researcher")
    return Scenario(
        "repeated_document_retrieval",
        "One agent re-runs the same search four times; the same five documents come back each time.",
        "positive",
        b,
        expected=[expect("AEI-003", retrievals, "identical search arguments and identical result set")],
        task_success=True,
    )


def repeated_document_retrieval_optimized() -> Scenario:
    b = TraceBuilder("trace-repeated-retrieval-optimized-001", workflow_id="research-agent")
    with b.agent_run("researcher"):
        b.llm("researcher", "example-small", input_tokens=900, output_tokens=70, purpose="search", output="q0")
        b.retrieval("researcher", "search_docs", {"query": "agent retry loops", "top_k": 5}, [f"doc-{n}" for n in range(1, 6)], corpus="corpus-v1")
        b.state("researcher", "searching")
        b.llm("researcher", "example-small", input_tokens=1500, output_tokens=200, purpose="final_answer", output="answer")
        b.complete("researcher")
    return Scenario(
        "repeated_document_retrieval_optimized",
        "The same task as repeated_document_retrieval after the fix: one search, then the answer.",
        "negative",
        b,
        task_success=True,
        details={"pairs_with": "repeated_document_retrieval"},
    )


def repeated_summarization() -> Scenario:
    b = TraceBuilder("trace-repeated-summarization-001", workflow_id="digest-pipeline")
    docs = [f"doc-{n}" for n in range(1, 6)]
    summaries = []
    with b.agent_run("pipeline"):
        b.llm("pipeline", "example-small", input_tokens=600, output_tokens=60, purpose="route", output="plan")
        b.retrieval("pipeline", "search_docs", {"query": "quarterly incidents"}, docs, corpus="corpus-v1")
        for k in range(3):
            segs = [seg("system", "summarizer-system", 200), seg("user", "instruction:summarize", 100)] + [seg("document", f"content:{d}", 900) for d in docs]
            summaries.append(b.llm("pipeline", "example-small", input_tokens=sum(s["tokens"] for s in segs), output_tokens=500, purpose="summarize", segments=segs, output=f"summary-variant-{k}"))
            b.state("pipeline", "summarizing")
    return Scenario(
        "repeated_summarization",
        "The same five unchanged documents are summarized three times with identical instructions.",
        "positive",
        b,
        expected=[expect("AEI-011", summaries, "same source set, same instructions, processed three times")],
    )


def long_running_progress() -> Scenario:
    b = TraceBuilder("trace-long-running-001", workflow_id="analysis-agent")
    with b.agent_run("analyst"):
        history: list[dict] = []
        for step in range(1, 15):
            segs = [seg("system", "analyst-system", 400), seg("user", "task:quarterly-analysis", 300)] + list(history)
            b.llm("analyst", input_tokens=sum(s["tokens"] for s in segs), output_tokens=200, purpose="act", segments=segs, output=f"step-{step}", task_state=f"analysis-stage-{step}")
            b.tool("analyst", "run_query", {"sql_id": f"Q-{step}"}, result={"rows": step * 10})
            history.append(seg("tool_result", f"result:{step}", 500))
            history.append(seg("assistant_output", f"reply:{step}", 200))
            if step % 3 == 0:
                b.tool("analyst", "job_status", {"job": "J-1"}, result={"percent": step * 7})
            b.tick(600)
        b.complete("analyst")
    return Scenario(
        "long_running_progress",
        "Fourteen steps over two hours with growing context, but every step produces a new result and a new state. "
        "A repeated job_status poll returns a different result each time. Legitimate: nothing should be flagged.",
        "negative",
        b,
        task_success=True,
    )


def blind_retry() -> Scenario:
    b = TraceBuilder("trace-blind-retry-001", workflow_id="ticket-agent")
    attempts = []
    with b.agent_run("ticket-agent", status="error"):
        b.llm("ticket-agent", input_tokens=1000, output_tokens=120, purpose="route", output="r1")
        for k in range(1, 5):
            attempts.append(
                b.tool("ticket-agent", "update_ticket", {"ticket": "T-5", "assignee": "usr_9981"}, error=("ValidationError", "assignee field invalid: usr_9981"), operation_id="op-9", execution_attempt=k, retry_layer="application", duration=0.4)
            )
            b.tick(0.5)
        b.llm("ticket-agent", input_tokens=1400, output_tokens=150, purpose="final_answer", output="gave-up")
    return Scenario(
        "blind_retry",
        "A retry wrapper repeats a call four times with identical arguments, a permanent validation error and no backoff.",
        "positive",
        b,
        expected=[expect("AEI-001", attempts, "four attempts, identical input, identical permanent error")],
    )


def incomplete_trace_loop() -> Scenario:
    b = TraceBuilder("trace-incomplete-001", workflow_id="research-agent")
    retrievals = []
    for k in range(4):
        b.llm("researcher", "example-small", input_tokens=900 + 120 * k, output_tokens=70, purpose="search_again", parent="run-missing", output=f"q{k}")
        retrievals.append(b.retrieval("researcher", "search_docs", {"query": "agent retry loops"}, [f"doc-{n}" for n in range(1, 6)], corpus="corpus-v1", parent="run-missing"))
        b.state("researcher", "searching", parent="run-missing")
    expected = [expect("AEI-003", retrievals, "repeated search; trace is incomplete, so provisional")]
    expected[0]["status"] = "provisional"
    return Scenario(
        "incomplete_trace_loop",
        "The same repeated search as above, but the root span was never exported (an incomplete or still-running trace). "
        "The finding must be provisional, never confirmed.",
        "positive",
        b,
        expected=expected,
        complete_trace=False,
    )


def missing_usage_loop() -> Scenario:
    b = TraceBuilder("trace-missing-usage-001", workflow_id="research-agent")
    retrievals = []
    with b.agent_run("researcher"):
        for k in range(4):
            b.llm("researcher", "example-small", input_tokens=None, output_tokens=None, purpose="search_again", output=f"q{k}")
            retrievals.append(b.retrieval("researcher", "search_docs", {"query": "agent retry loops"}, [f"doc-{n}" for n in range(1, 6)], corpus="corpus-v1"))
            b.state("researcher", "searching")
    return Scenario(
        "missing_usage_loop",
        "A repeated search where the instrumentation reports no token usage. The loop is still found; "
        "tokens and cost must be reported as unknown, not as zero.",
        "positive",
        b,
        expected=[expect("AEI-003", retrievals, "usage unknown, loop still visible from fingerprints")],
        usage_known=False,
    )
