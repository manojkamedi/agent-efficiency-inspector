"""Scenario registry. ``all_scenarios()`` builds every scenario deterministically."""

from __future__ import annotations

from ..common import Scenario


def all_scenarios() -> list[Scenario]:
    from . import basic, research, structural

    return [
        basic.normal_success(),
        basic.legit_transient_retry(),
        basic.identical_tool_failure(),
        structural.recursive_agent(),
        structural.multi_agent_delegation_loop(),
        basic.repeated_document_retrieval(),
        basic.repeated_document_retrieval_optimized(),
        basic.repeated_summarization(),
        structural.context_inflation(),
        structural.retry_multiplication(),
        structural.structured_output_retry(),
        structural.missing_termination(),
        basic.long_running_progress(),
        research.primary_scenario(),
        research.optimized_scenario(),
        research.changing_corpus_scenario(),
        basic.blind_retry(),
        structural.self_correction_cycling(),
        structural.unproductive_planning(),
        structural.hidden_sdk_retries(),
        basic.incomplete_trace_loop(),
        basic.missing_usage_loop(),
        structural.context_inflation_no_segments(),
        structural.cache_rebuild_after_pause(),
        structural.cache_kept_across_short_pauses(),
    ]
