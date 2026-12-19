"""Ingestion adapters against the shipped example traces (modeled on the documented formats)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from agent_efficiency_inspector.adapters import OtlpJsonAdapter, adapter_names, detect_adapter
from agent_efficiency_inspector.analysis import analyze_path
from agent_efficiency_inspector.ingestion import IngestError, ingest_path
from tests.helpers import by_rule

OTEL = "integrations/opentelemetry/example_genai_trace.otlp.json"
OTEL_RETRIES = "integrations/opentelemetry/example_hidden_retries.otlp.json"
OI = "integrations/openinference/example_trace.otlp.json"
OPENAI = "integrations/openai_agents/example_trace.json"
LIVE = "tests/fixtures/openai_agents_live"


def one(path: Path, settings, **kw):
    batch = analyze_path(path, settings, **kw)
    assert len(batch.analyses) == 1
    return batch.analyses[0]


# ---- OTLP / GenAI semantic conventions ---------------------------------------------------------
def test_genai_trace_maps_types_agent_tokens_and_cache(project_root, settings):
    a = one(project_root / OTEL, settings)
    events = a.graph.sorted_events()
    assert [e.event_type.value for e in events].count("llm_call") == 3
    assert {e.agent_name for e in events if e.event_type.value == "agent_run"} == {"research-agent"}
    assert a.adapter == "otlp-json"
    llm = [e for e in events if e.event_type.value == "llm_call"]
    assert [e.input_tokens for e in llm] == [1200, 1500, 1800]
    assert [e.cached_input_tokens for e in llm] == [0, 400, 400]
    assert llm[0].model_name == "example-large-2026-01-01"  # response model preferred


def test_genai_aggregate_usage_on_the_agent_span_is_not_double_counted(project_root, settings):
    a = one(project_root / OTEL, settings)
    assert a.totals.input_tokens == 1200 + 1500 + 1800
    assert a.totals.output_tokens == 240
    assert len(a.ledger.ignored_aggregate_usage) == 1


def test_genai_prices_a_dated_model_via_prefix_and_finds_the_repeated_tool(project_root, settings):
    a = one(project_root / OTEL, settings)
    assert a.cost.total is not None and a.cost.complete
    finding = by_rule(a, "AEI-003")[0]
    assert finding.metrics["tool"] == "search_docs" and finding.metrics["duplicate_calls"] == 2


def test_genai_trace_keeps_no_raw_content(project_root, settings):
    a = one(project_root / OTEL, settings)
    dumped = json.dumps([e.to_dict() for e in a.graph.sorted_events()])
    assert "agent retry loops" not in dumped and "doc-1" not in dumped


def test_hidden_http_retries_are_found_beneath_the_llm_span(project_root, settings):
    a = one(project_root / OTEL_RETRIES, settings)
    finding = by_rule(a, "AEI-012")[0]
    assert finding.metrics["hidden_attempts"] == 2
    http = [e for e in a.graph.sorted_events() if e.event_type.value == "http_request"]
    assert [e.execution_attempt for e in http] == [1, 2, 3] and [e.status for e in http] == ["error", "error", "ok"]


# ---- OpenInference ----------------------------------------------------------------------------
def test_openinference_trace_maps_kinds_messages_and_documents(project_root, settings):
    a = one(project_root / OI, settings)
    events = a.graph.sorted_events()
    kinds = {e.event_type.value for e in events}
    assert {"agent_run", "llm_call", "retrieval"} <= kinds
    llm = next(e for e in events if e.event_type.value == "llm_call")
    assert llm.model_provider == "example_provider" and llm.input_tokens == 1000 and llm.cached_input_tokens == 500
    assert [s.kind for s in llm.prompt_segments] == ["system", "user"]
    retrieval = next(e for e in events if e.event_type.value == "retrieval")
    assert retrieval.document_ids == ["doc-1", "doc-2"] and retrieval.tool_result_fingerprint
    assert next(e for e in events if e.event_type.value == "agent_run").session_id == "sess-9"
    assert by_rule(a, "AEI-003")


# ---- OpenAI Agents SDK ---------------------------------------------------------------------------
def test_openai_agents_trace_maps_spans_handoffs_usage_and_workflow(project_root, settings):
    a = one(project_root / OPENAI, settings)
    events = a.graph.sorted_events()
    types = [e.event_type.value for e in events]
    assert types.count("delegation") == 1 and types.count("tool_call") == 3 and types.count("llm_call") == 4
    handoff = next(e for e in events if e.event_type.value == "delegation")
    assert (handoff.agent_name, handoff.target_agent_name) == ("Triage", "Billing")
    assert next(e for e in events if e.workflow_id).workflow_id == "support-triage"
    assert a.totals.input_tokens == 800 + 1000 + 1200 + 1400 and a.totals.cached_input_tokens == 900
    assert a.cost.complete  # provider unknown, model unique in the catalog
    assert by_rule(a, "AEI-003")


# ---- detection, formats and errors --------------------------------------------------------------
def test_adapter_detection(project_root):
    assert adapter_names() == ["otlp-json", "openai-agents", "claude-code", "canonical"]
    otlp = json.loads((project_root / OTEL).read_text())
    assert detect_adapter(otlp).name == "otlp-json"
    openai = json.loads((project_root / OPENAI).read_text())
    assert detect_adapter(openai).name == "openai-agents"
    assert detect_adapter({"events": [{"event_type": "llm_call", "span_id": "s"}]}).name == "canonical"
    assert detect_adapter({"unrelated": True}) is None


def test_jsonl_of_otlp_exports_is_accepted(tmp_path, project_root, settings):
    doc = json.loads((project_root / OTEL).read_text())
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    lines = []
    for span in spans:  # one export request per span, as a streaming file exporter writes them
        piece = json.loads(json.dumps(doc))
        piece["resourceSpans"][0]["scopeSpans"][0]["spans"] = [span]
        lines.append(json.dumps(piece))
    path = tmp_path / "stream.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    a = one(path, settings)
    assert len(a.graph) == 7 and by_rule(a, "AEI-003")


def test_aei_extension_attributes_override_defaults():
    doc = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "aa", "spanId": "bb", "name": "custom", "startTimeUnixNano": "1768471200000000000",
                                "attributes": [
                                    {"key": "aei.event_type", "value": {"stringValue": "delegation"}},
                                    {"key": "aei.target_agent", "value": {"stringValue": "worker"}},
                                    {"key": "aei.task.fingerprint", "value": {"stringValue": "abc123"}},
                                    {"key": "aei.operation_id", "value": {"stringValue": "op-7"}},
                                ],
                            }
                        ]
                    }
                ]
            }
        ]
    }
    raw = list(OtlpJsonAdapter().to_raw_events(doc))[0]
    assert raw["event_type"] == "delegation" and raw["target_agent_name"] == "worker"
    assert raw["task_fingerprint"] == "abc123" and raw["operation_id"] == "op-7"


def test_unrecognized_file_raises_but_directory_mode_skips_it(tmp_path, project_root, settings):
    junk = tmp_path / "junk.json"
    junk.write_text(json.dumps({"hello": "world"}), encoding="utf-8")
    with pytest.raises(IngestError):
        ingest_path(junk)
    (tmp_path / "ok.json").write_text((project_root / OTEL).read_text(), encoding="utf-8")
    batch = analyze_path(tmp_path, settings)
    assert len(batch.analyses) == 1 and batch.skipped and "junk.json" in batch.skipped[0]


def test_forcing_an_unknown_adapter_is_a_clear_error(project_root, settings):
    with pytest.raises(KeyError):
        analyze_path(project_root / OTEL, settings, adapter="nope")


def test_gzip_helper_roundtrip_matches_server_expectation(project_root):
    body = (project_root / OTEL).read_bytes()
    assert json.loads(gzip.decompress(gzip.compress(body))) == json.loads(body)


# ---- OpenAI Agents SDK, live captures ------------------------------------------------------------
# Exports written by openai-agents 0.28.0 on 2026-12-19, driving claude-haiku-5-5 through LiteLLM.
# See tests/fixtures/openai_agents_live/README.md for what each run was.
def _report(analysis, settings):
    from agent_efficiency_inspector.reporting import build_report

    return build_report(analysis, settings)


def test_live_agents_sdk_export_is_read_in_full(project_root, settings):
    a = one(project_root / LIVE / "simple.jsonl", settings)
    assert a.adapter == "openai-agents"
    assert (a.totals.llm_requests, a.totals.input_tokens, a.totals.output_tokens) == (4, 3570, 1171)
    assert a.totals.reasoning_tokens == 577
    overview = _report(a, settings)["execution_overview"]
    assert set(overview["agent_names"]) == {"Order Support", "Triage"}
    assert overview["models"] == ["claude-haiku-5-5"]
    assert overview["tool_calls"] == 5
    # One lookup failed, the model did not retry it, and it answered afterwards: nothing to flag.
    assert a.actionable_findings == []
    assert overview["errors"]["failed_spans"] == 1
    assert overview["errors"]["groups"][0]["name"] == "get_shipping_status"
    assert overview["errors"]["ended_on_error"] is None


def test_live_single_retry_of_a_failed_lookup_is_not_flagged(project_root, settings):
    a = one(project_root / LIVE / "harder_neutral.jsonl", settings)
    assert a.actionable_findings == []
    errors = _report(a, settings)["execution_overview"]["errors"]
    assert errors["groups"][0] == {
        "kind": "tool_call", "name": "get_shipping_status", "error_type": "Error running tool (non-fatal)", "count": 2,
    }
    assert errors["ended_on_error"] is None


def test_live_retry_loop_is_flagged_as_a_failure_loop_and_the_crash_is_reported(project_root, settings):
    a = one(project_root / LIVE / "harder_retry_prompt.jsonl", settings)
    (finding,) = a.actionable_findings
    assert finding.rule_id == "AEI-003" and finding.attempt_count == 3
    assert finding.metrics["repeated_outcome"] == "error"
    assert "failed the same way" in finding.summary
    assert finding.remediation[0].title == "Bound retries of 'get_shipping_status' and fail fast"
    # The two model calls that re-issued the lookup: 1,721 + 60 and 1,808 + 60 tokens.
    assert a.avoidable.total_tokens == 3649
    report = _report(a, settings)
    suspected = report["token_consumption"]["suspected_inefficient_tokens"]
    assert suspected["input_tokens"] + suspected["output_tokens"] >= a.avoidable.total_tokens
    end = report["execution_overview"]["errors"]["ended_on_error"]
    assert end is not None and end["error_type"] == "Tool not found" and end["name"] == "Returns Desk"
    from agent_efficiency_inspector.reporting import render_text

    assert "RUN ENDED ON AN ERROR: Tool not found (Returns Desk)" in " ".join(render_text(report).split())


def test_agents_sdk_errors_of_one_category_get_distinct_signatures(settings):
    from agent_efficiency_inspector.adapters import OpenAIAgentsAdapter
    from agent_efficiency_inspector.analysis import analyze_raw_events

    def span(i, detail):
        return {
            "object": "trace.span", "id": f"s{i}", "trace_id": "t", "parent_id": None,
            "started_at": f"2026-12-19T18:00:0{i}+00:00", "ended_at": f"2026-12-19T18:00:0{i}.5+00:00",
            "span_data": {"type": "function", "name": "lookup", "input": "{}", "output": "x"},
            "error": {"message": "Error running tool (non-fatal)", "data": {"tool_name": "lookup", "error": detail}},
        }

    raw = list(OpenAIAgentsAdapter().to_raw_events([span(1, "timed out"), span(2, "timed out"), span(3, "bad argument")]))
    events = analyze_raw_events(raw, settings)[0].graph.sorted_events()
    assert [e.error_type for e in events] == ["Error running tool (non-fatal)"] * 3
    assert events[0].error_signature == events[1].error_signature != events[2].error_signature



def _failed_span(i, error, **kw):
    return {
        "object": "trace.span", "id": f"s{i}", "trace_id": "t", "parent_id": None,
        "started_at": f"2026-12-19T18:00:0{i}+00:00", "ended_at": f"2026-12-19T18:00:0{i}.5+00:00",
        "span_data": {"type": "function", "name": "lookup", "input": "{}", "output": "x"}, "error": error, **kw,
    }


def _analyze_spans(spans, settings):
    from agent_efficiency_inspector.adapters import OpenAIAgentsAdapter
    from agent_efficiency_inspector.analysis import analyze_raw_events

    return analyze_raw_events(list(OpenAIAgentsAdapter().to_raw_events(spans)), settings)[0]


@pytest.mark.parametrize("prefix", ["Auth failed for", "x" * 60, "x" * 200])
def test_agents_sdk_error_message_cannot_leak_a_secret_into_a_report(settings, prefix):
    from agent_efficiency_inspector.reporting import render_markdown, render_text

    secret = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
    a = _analyze_spans([_failed_span(i, {"message": f"{prefix} {secret}", "data": {"k": secret}}) for i in range(3)], settings)
    report = _report(a, settings)
    assert report["execution_overview"]["errors"]["failed_spans"] == 3
    for text in (json.dumps(report), render_text(report), render_markdown(report)):
        assert "sk-proj" not in text


def test_retries_that_alternate_between_errors_are_not_called_the_same_failure(settings):
    errors = ["timed out", "bad argument"] * 2
    spans = [_failed_span(i, {"message": "Error running tool (non-fatal)", "data": {"error": e}}) for i, e in enumerate(errors)]
    (finding,) = _analyze_spans(spans, settings).actionable_findings
    assert finding.rule_id == "AEI-003" and finding.metrics["repeated_outcome"] == "error"
    assert "one of 2 errors already seen" in finding.summary
    assert "2 different errors" in finding.evidence[1].detail
    assert "same" not in " ".join([finding.summary, finding.evidence[1].detail, finding.root_cause.split("after it fails")[1]])
    assert finding.remediation[0].title == "Bound retries of 'lookup' and fail fast"


def test_only_the_deepest_failure_of_each_branch_is_counted(settings):
    error = {"message": "E", "data": None}
    spans = [
        _failed_span(0, error),
        _failed_span(1, None, parent_id="s0"),
        _failed_span(2, error, parent_id="s1"),
        _failed_span(3, error, parent_id="s0"),
        _failed_span(4, error),
    ]
    assert _report(_analyze_spans(spans, settings), settings)["execution_overview"]["errors"]["failed_spans"] == 3
