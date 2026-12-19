"""Adapter for OpenAI Agents SDK trace exports.

Input is the exported span/trace dict shape the SDK's trace processors receive:

    {"object": "trace",      "id": "trace_...", "workflow_name": "...", "group_id": "..."}
    {"object": "trace.span", "id": "span_...", "trace_id": "trace_...", "parent_id": "...",
     "started_at": "...", "ended_at": "...", "span_data": {"type": "generation", ...},
     "error": null}

either as a JSON array, JSONL, or the batch envelope ``{"data": [...]}``.

Span types handled: agent, generation, response, function, handoff. Everything else is
kept as ``other`` so the hierarchy stays intact.

Source: https://openai.github.io/openai-agents-python/tracing/ (checked 2026-11-09). The
documentation lists span types and the ``started_at``, ``ended_at``, ``trace_id``,
``parent_id`` and ``span_data`` fields. The inner ``span_data`` field names used here
(``usage``, ``model``, ``from_agent``, ``to_agent``, ``input``, ``output``) follow the SDK's
public span-data classes and are exercised by hand-written fixtures only; they have not
been verified against a live SDK run. See docs/limitations.md.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from .base import Adapter, as_docs


def _items(doc: Any) -> Iterator[Mapping[str, Any]]:
    for entry in as_docs(doc):
        if isinstance(entry, Mapping) and isinstance(entry.get("data"), list):
            for inner in entry["data"]:
                if isinstance(inner, Mapping):
                    yield inner
        elif isinstance(entry, Mapping):
            yield entry


def _is_sdk_item(item: Mapping[str, Any]) -> bool:
    return item.get("object") in ("trace", "trace.span") or (
        "span_data" in item and "trace_id" in item
    )


class OpenAIAgentsAdapter(Adapter):
    name = "openai-agents"
    description = "OpenAI Agents SDK trace/span export (JSON array, JSONL or {data: [...]})."

    def can_handle(self, doc: Any) -> bool:
        return any(_is_sdk_item(item) for item in _items(doc))

    def to_raw_events(self, doc: Any) -> Iterator[dict[str, Any]]:
        items = list(_items(doc))
        traces = {
            str(i["id"]): i for i in items if i.get("object") == "trace" and i.get("id") is not None
        }
        for item in items:
            if item.get("object") == "trace" or "span_data" not in item:
                continue
            raw = self._span(item, traces.get(str(item.get("trace_id"))))
            if raw is not None:
                yield raw

    def _span(self, item: Mapping[str, Any], trace: Mapping[str, Any] | None) -> dict[str, Any] | None:
        span_id, trace_id = item.get("id"), item.get("trace_id")
        data = item.get("span_data") or {}
        if span_id is None or trace_id is None or not isinstance(data, Mapping):
            return None
        kind = str(data.get("type", "other"))
        raw: dict[str, Any] = {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": item.get("parent_id"),
            "timestamp": item.get("started_at"),
            "end_timestamp": item.get("ended_at"),
            "framework_name": "openai-agents",
            "workflow_id": (trace or {}).get("workflow_name"),
            "session_id": (trace or {}).get("group_id"),
            "event_type": "other",
        }
        if kind == "agent":
            raw.update(event_type="agent_run", agent_name=data.get("name"))
        elif kind in ("generation", "response"):
            raw.update(event_type="llm_call", model_name=data.get("model"))
            usage = data.get("usage")
            if usage is None and isinstance(data.get("response"), Mapping):
                usage = data["response"].get("usage")
            if isinstance(usage, Mapping):
                raw["usage"] = dict(usage)
            if data.get("input") is not None:
                raw["prompt_messages"] = data["input"] if isinstance(data["input"], list) else None
                if raw["prompt_messages"] is None:
                    raw["prompt_text"] = str(data["input"])
            if data.get("output") is not None:
                raw["output_text"] = str(data["output"])
        elif kind == "function":
            raw.update(event_type="tool_call", tool_name=data.get("name"))
            if data.get("input") is not None:
                raw["tool_arguments"] = data["input"]
            if data.get("output") is not None:
                raw["tool_result"] = data["output"]
        elif kind == "handoff":
            raw.update(
                event_type="delegation",
                agent_name=data.get("from_agent"),
                target_agent_name=data.get("to_agent"),
            )
        error = item.get("error")
        if error:
            message = error.get("message") if isinstance(error, Mapping) else str(error)
            raw.update(status="error", error_type="AgentsSDKError", error_message=message)
        return {k: v for k, v in raw.items() if v is not None}
