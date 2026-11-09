"""Generate the example traces under integrations/ (deterministic).

    python scripts/make_integration_examples.py

These are hand-modeled on the documented attribute conventions, not captured from live
framework runs. Docs and tests say so; do not present them as verified against real SDK output.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_768_471_200_000_000_000  # 2026-01-15T10:00:00Z in nanoseconds
SEC = 1_000_000_000


def attr(key: str, value):
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def span(trace_id, span_id, parent, name, start, end, attrs, *, kind=1, status=None, events=None):
    out = {
        "traceId": trace_id,
        "spanId": span_id,
        "parentSpanId": parent or "",
        "name": name,
        "kind": kind,
        "startTimeUnixNano": str(T0 + int(start * SEC)),
        "endTimeUnixNano": str(T0 + int(end * SEC)),
        "attributes": [attr(k, v) for k, v in attrs.items()],
        "status": status or {"code": 1},
    }
    if events:
        out["events"] = events
    return out


def export(spans, scope, service="research-service"):
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [attr("service.name", service)]},
                "scopeSpans": [{"scope": {"name": scope}, "spans": spans}],
            }
        ]
    }


def genai_trace() -> dict:
    """OpenTelemetry GenAI semantic conventions: invoke_agent > chat / execute_tool. The agent span
    carries aggregate usage as well, as many instrumentations do; the analyzer must not double count it."""
    tid = "5b8efff798038103d269b633813fc60c"
    args = json.dumps({"query": "agent retry loops", "top_k": 5})
    result = json.dumps(["doc-1", "doc-2", "doc-3"])
    spans = []
    cursor = 0.0
    inputs = [1200, 1500, 1800]
    for k in range(3):
        spans.append(
            span(
                tid, f"c0000000000000{k + 1}", "a000000000000001", "chat example-large", cursor, cursor + 1.0,
                {
                    "gen_ai.operation.name": "chat",
                    "gen_ai.provider.name": "example_provider",
                    "gen_ai.request.model": "example-large",
                    "gen_ai.response.model": "example-large-2026-01-01",
                    "gen_ai.usage.input_tokens": inputs[k],
                    "gen_ai.usage.output_tokens": 80,
                    "gen_ai.usage.cache_read.input_tokens": 400 if k else 0,
                },
                kind=3,
            )
        )
        cursor += 1.0
        spans.append(
            span(
                tid, f"d0000000000000{k + 1}", "a000000000000001", "execute_tool search_docs", cursor, cursor + 0.5,
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": "search_docs",
                    "gen_ai.tool.call.arguments": args,
                    "gen_ai.tool.call.result": result,
                },
            )
        )
        cursor += 0.5
    spans.append(
        span(
            tid, "a000000000000001", "", "invoke_agent research-agent", 0.0, cursor,
            {
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": "research-agent",
                "gen_ai.provider.name": "example_provider",
                "gen_ai.conversation.id": "conv-42",
                "gen_ai.usage.input_tokens": sum(inputs),
                "gen_ai.usage.output_tokens": 240,
            },
        )
    )
    return export(spans, "opentelemetry.instrumentation.example_agent")


def genai_hidden_retries() -> dict:
    """A chat span with HTTP client attempts beneath it (http.request.resend_count)."""
    tid = "7c9efff798038103d269b633813fc60d"
    spans = [
        span(
            tid, f"e00000000000000{i + 1}", "c000000000000001", "POST /v1/chat", 0.0 + 0.3 * i, 0.3 + 0.3 * i,
            {"http.request.method": "POST", "url.full": "https://api.example.invalid/v1/chat", "http.request.resend_count": i, "http.response.status_code": 429 if i < 2 else 200},
            kind=3,
            status={"code": 2 if i < 2 else 1},
        )
        for i in range(3)
    ]
    spans.append(
        span(
            tid, "c000000000000001", "a000000000000002", "chat example-large", 0.0, 1.0,
            {"gen_ai.operation.name": "chat", "gen_ai.provider.name": "example_provider", "gen_ai.request.model": "example-large", "gen_ai.usage.input_tokens": 900, "gen_ai.usage.output_tokens": 60},
            kind=3,
        )
    )
    spans.append(span(tid, "a000000000000002", "", "invoke_agent assistant", 0.0, 1.2, {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "assistant"}))
    return export(spans, "opentelemetry.instrumentation.example_agent")


def openinference_trace() -> dict:
    """OpenInference conventions: AGENT > LLM / TOOL / RETRIEVER with flattened message attributes."""
    tid = "9d1efff798038103d269b633813fc60e"
    spans = []
    for k in range(3):
        base = k * 2.0
        spans.append(
            span(
                tid, f"1000000000000{k + 1:03d}", "b000000000000001", "ChatCompletion", base, base + 1.0,
                {
                    "openinference.span.kind": "LLM",
                    "llm.model_name": "example-large",
                    "llm.provider": "example_provider",
                    "llm.token_count.prompt": 1000 + 300 * k,
                    "llm.token_count.completion": 70,
                    "llm.token_count.prompt_details.cache_read": 500,
                    "llm.input_messages.0.message.role": "system",
                    "llm.input_messages.0.message.content": "You are a research assistant.",
                    "llm.input_messages.1.message.role": "user",
                    "llm.input_messages.1.message.content": "Summarize retry behavior.",
                    "llm.output_messages.0.message.content": f"draft {k}",
                },
                kind=3,
            )
        )
        spans.append(
            span(
                tid, f"2000000000000{k + 1:03d}", "b000000000000001", "retriever", base + 1.0, base + 2.0,
                {
                    "openinference.span.kind": "RETRIEVER",
                    "input.value": "agent retry behavior",
                    "retrieval.documents.0.document.id": "doc-1",
                    "retrieval.documents.0.document.content": "retries multiply across layers",
                    "retrieval.documents.1.document.id": "doc-2",
                    "retrieval.documents.1.document.content": "backoff and jitter",
                },
            )
        )
    spans.append(
        span(tid, "b000000000000001", "", "research-agent", 0.0, 6.0, {"openinference.span.kind": "AGENT", "agent.name": "research-agent", "session.id": "sess-9", "input.value": "Summarize retry behavior."})
    )
    return export(spans, "openinference.instrumentation.example", service="oi-service")


def openai_agents_trace() -> list:
    """OpenAI Agents SDK trace/span export shape (a JSON array)."""
    trace_id = "trace_0123456789abcdef0123456789abcdef"
    def ts(seconds):
        from datetime import datetime, timedelta, timezone

        return (datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")

    items = [{"object": "trace", "id": trace_id, "workflow_name": "support-triage", "group_id": "thread-7", "metadata": {}}]
    items.append({"object": "trace.span", "id": "span_a1", "trace_id": trace_id, "parent_id": None, "started_at": ts(0), "ended_at": ts(9), "span_data": {"type": "agent", "name": "Triage", "handoffs": ["Billing"], "tools": []}, "error": None})
    items.append({"object": "trace.span", "id": "span_g1", "trace_id": trace_id, "parent_id": "span_a1", "started_at": ts(0), "ended_at": ts(1), "span_data": {"type": "generation", "model": "example-large", "usage": {"input_tokens": 800, "output_tokens": 40}, "input": [{"role": "user", "content": "I was charged twice"}], "output": [{"role": "assistant", "content": "handoff"}]}, "error": None})
    items.append({"object": "trace.span", "id": "span_h1", "trace_id": trace_id, "parent_id": "span_a1", "started_at": ts(1), "ended_at": ts(1.1), "span_data": {"type": "handoff", "from_agent": "Triage", "to_agent": "Billing"}, "error": None})
    items.append({"object": "trace.span", "id": "span_a2", "trace_id": trace_id, "parent_id": "span_a1", "started_at": ts(1.1), "ended_at": ts(8), "span_data": {"type": "agent", "name": "Billing", "handoffs": [], "tools": ["lookup_invoice"]}, "error": None})
    for k in range(3):
        base = 1.2 + k * 2
        items.append({"object": "trace.span", "id": f"span_g{k + 2}", "trace_id": trace_id, "parent_id": "span_a2", "started_at": ts(base), "ended_at": ts(base + 1), "span_data": {"type": "generation", "model": "example-large", "usage": {"input_tokens": 1000 + 200 * k, "output_tokens": 60, "input_tokens_details": {"cached_tokens": 300}}}, "error": None})
        items.append({"object": "trace.span", "id": f"span_f{k + 1}", "trace_id": trace_id, "parent_id": "span_a2", "started_at": ts(base + 1), "ended_at": ts(base + 1.8), "span_data": {"type": "function", "name": "lookup_invoice", "input": "{\"invoice\": \"INV-77\"}", "output": "{\"status\": \"paid\"}"}, "error": None})
    return items


def main() -> None:
    outputs = {
        "integrations/opentelemetry/example_genai_trace.otlp.json": genai_trace(),
        "integrations/opentelemetry/example_hidden_retries.otlp.json": genai_hidden_retries(),
        "integrations/openinference/example_trace.otlp.json": openinference_trace(),
        "integrations/openai_agents/example_trace.json": openai_agents_trace(),
    }
    for relative, payload in outputs.items():
        path = ROOT / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {relative}")


if __name__ == "__main__":
    main()
