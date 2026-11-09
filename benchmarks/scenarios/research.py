"""The primary demonstration: a multi-agent research workflow that repeats itself.

Orchestrator delegates research to the Research Agent and summarizing to the Summarizer
Agent. The orchestrator judges the summary incomplete, adds no new requirement, and
delegates the same tasks again. Each cycle re-runs the same search, re-summarizes the same
documents, and carries all earlier documents, summaries and replies into its next prompts.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from manoj_agent_efficiency_inspector.testing import TraceBuilder, seg

from ..common import Scenario, call_cost, expect, llm_events

DOCS = [f"doc-{n}" for n in range(101, 106)]
DOC_TOKENS = 900
SUMMARY_TOKENS = 600
RESPONSE_TOKENS = 300
ORCH_STATIC = 700  # system 400 + user task 300, cached from the second call on
SEARCH_ARGS = {"query": "retry behaviour in agent frameworks", "top_k": 5, "index": "engineering-docs"}


def _doc_segments() -> list[dict[str, Any]]:
    return [seg("document", f"content:{d}", DOC_TOKENS) for d in DOCS]


def _history(upto: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for k in range(1, upto + 1):
        out += _doc_segments()
        out.append(seg("agent_response", f"summary:{k}", SUMMARY_TOKENS))
        out.append(seg("agent_response", f"research-response:{k}", RESPONSE_TOKENS))
    return out


def _orchestrator_call(b: TraceBuilder, cycle: int, purpose: str, history_cycles: int, output_tokens: int) -> str:
    segments = [seg("system", "orchestrator-system", 400), seg("user", "task:research-question", 300)] + _history(history_cycles)
    total = sum(s["tokens"] for s in segments)
    return b.llm(
        "orchestrator",
        "example-large",
        input_tokens=total,
        output_tokens=output_tokens,
        purpose=purpose,
        segments=segments,
        output=f"orchestrator:{purpose}:{cycle}",
        cached=ORCH_STATIC if cycle > 1 else None,
        duration=1.4,
    )


def build_research_loop(trace_id: str = "trace-research-loop-001", cycles: int = 4, *, optimized: bool = False) -> tuple[TraceBuilder, dict[str, Any]]:
    b = TraceBuilder(trace_id, workflow_id="research-workflow")
    ids: dict[str, list[str]] = {k: [] for k in ("delegation_research", "run_research", "retrieval", "delegation_summarizer", "run_summarizer", "summarize", "route", "assess", "research_llm")}
    with b.agent_run("orchestrator", status="ok" if optimized else "error", task_fingerprint=None) as root:
        for cycle in range(1, cycles + 1):
            ids["route"].append(_orchestrator_call(b, cycle, "route", cycle - 1, 150))
            with b.delegation("orchestrator", "research", "task:research-question") as d:
                ids["delegation_research"].append(d)
                with b.agent_run("research", task_fingerprint=None) as run:
                    ids["run_research"].append(run)
                    segs = [seg("system", "research-system", 300), seg("user", "task:research-question", 200)]
                    ids["research_llm"].append(
                        b.llm("research", "example-small", input_tokens=500, output_tokens=80, purpose="formulate_query", segments=segs, output="query-plan", duration=0.6)
                    )
                    ids["retrieval"].append(b.retrieval("research", "search_docs", SEARCH_ARGS, DOCS, corpus="corpus-v1", duration=0.9))
            with b.delegation("orchestrator", "summarizer", "task:summarize-documents") as d:
                ids["delegation_summarizer"].append(d)
                with b.agent_run("summarizer") as run:
                    ids["run_summarizer"].append(run)
                    segs = [seg("system", "summarizer-system", 200), seg("user", "instruction:summarize", 100)] + _doc_segments()
                    ids["summarize"].append(
                        b.llm("summarizer", "example-small", input_tokens=sum(s["tokens"] for s in segs), output_tokens=600, purpose="summarize", segments=segs, output=f"summary-text:{cycle}", duration=1.8)
                    )
            ids["assess"].append(_orchestrator_call(b, cycle, "assess", cycle, 120))
            if optimized:
                b.state("orchestrator", "research_complete", completion="completed")
                b.complete("orchestrator")
                break
            b.state("orchestrator", "research_incomplete")
        if not optimized:
            b.tick(0.5)
    ids["root"] = [root]
    return b, ids


def primary_scenario() -> Scenario:
    cycles = 4
    b, ids = build_research_loop(cycles=cycles)
    events = b.events
    by_id = {e["span_id"]: e for e in events}

    repeated_subtree = []
    for key in ("research_llm", "summarize"):
        repeated_subtree += ids[key][1:]
    subtree_calls = [by_id[s] for s in repeated_subtree]

    flagged_orchestrator = []
    dup_tokens_by_call: dict[str, int] = {}
    for cycle, span in enumerate(ids["route"], start=1):
        dup = max(cycle - 2, 0) * len(DOCS) * DOC_TOKENS
        if dup >= 500:
            flagged_orchestrator.append(span)
            dup_tokens_by_call[span] = dup
    for cycle, span in enumerate(ids["assess"], start=1):
        dup = (cycle - 1) * len(DOCS) * DOC_TOKENS
        if dup >= 500:
            flagged_orchestrator.append(span)
            dup_tokens_by_call[span] = dup

    avoidable_input = sum(c["input_tokens"] for c in subtree_calls) + sum(dup_tokens_by_call.values())
    avoidable_output = sum(c["output_tokens"] for c in subtree_calls)
    cost = sum((call_cost(c) for c in subtree_calls), start=Decimal(0))
    for span, dup in dup_tokens_by_call.items():
        call = by_id[span]
        cost += call_cost(call, input_fraction=dup / call["input_tokens"], output_fraction=0.0)

    research_spans = ids["delegation_research"] + ids["run_research"]
    summarizer_spans = ids["delegation_summarizer"] + ids["run_summarizer"]
    return Scenario(
        name="multi_agent_research_loop",
        description=(
            "Orchestrator re-delegates the same research and summarization tasks four times with no new "
            "requirement; identical search arguments, identical documents, unchanged state, growing context."
        ),
        category="positive",
        builder=b,
        expected=[
            expect("AEI-006", research_spans, "orchestrator -> research, task unchanged"),
            expect("AEI-006", summarizer_spans, "orchestrator -> summarizer, task unchanged"),
            expect("AEI-003", ids["retrieval"], "search_docs repeated with identical arguments and results"),
            expect("AEI-011", ids["summarize"], "the same five documents summarized four times"),
            expect("AEI-004", flagged_orchestrator, "orchestrator prompts carry the same documents more than once"),
        ],
        task_success=False,
        avoidable={
            "input_tokens": avoidable_input,
            "output_tokens": avoidable_output,
            "total_tokens": avoidable_input + avoidable_output,
            "cost": float(round(cost, 8)),
            "baseline": "single cycle: cycles 2..4 of research and summarization removed, plus duplicate documents inside orchestrator prompts",
        },
        details={
            "delegation_cycles": cycles,
            "repeated_delegations_research": cycles - 1,
            "duplicated_retrieval_operations": cycles - 1,
            "repeated_summarization_calls": cycles - 1,
            "total_llm_requests": len(llm_events(events)),
        },
    )


def optimized_scenario() -> Scenario:
    b, ids = build_research_loop("trace-research-optimized-001", cycles=1, optimized=True)
    return Scenario(
        name="multi_agent_research_optimized",
        description="The same workflow after the fix: one cycle, the summary is accepted, the task completes.",
        category="negative",
        builder=b,
        task_success=True,
        details={"pairs_with": "multi_agent_research_loop"},
    )


def changing_corpus_scenario() -> Scenario:
    """Same search arguments each cycle, but the corpus was updated between cycles."""
    b = TraceBuilder("trace-changing-corpus-001", workflow_id="research-workflow")
    with b.agent_run("orchestrator"):
        for cycle in range(1, 4):
            with b.delegation("orchestrator", "research", "task:research-question"):
                with b.agent_run("research"):
                    b.llm("research", "example-small", input_tokens=500, output_tokens=80, purpose="formulate_query", duration=0.6)
                    docs = DOCS if cycle == 1 else DOCS + [f"doc-{200 + cycle}"]
                    b.retrieval("research", "search_docs", SEARCH_ARGS, docs, corpus=f"corpus-v{cycle}", duration=0.9)
            b.llm("orchestrator", "example-large", input_tokens=1200 + 300 * cycle, output_tokens=100, purpose="assess", duration=1.0)
            b.state("orchestrator", f"research_round_{cycle}")
            b.tick(3600)  # an hour passes, the index is refreshed
    return Scenario(
        name="repeated_search_corpus_changed",
        description=(
            "Identical search arguments three times, but each result set differs because the corpus was re-indexed. "
            "Legitimate repetition: nothing should be flagged."
        ),
        category="negative",
        builder=b,
        task_success=True,
    )
