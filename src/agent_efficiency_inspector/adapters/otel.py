"""OpenTelemetry (OTLP/JSON) adapter, with OpenInference attribute support.

Attribute precedence, per field: ``aei.*`` extension attributes, then the OpenTelemetry
GenAI semantic conventions, then OpenInference. The GenAI conventions are still marked
Development upstream, so several legacy spellings are accepted too.

References (checked 2026-11-09):
  https://github.com/open-telemetry/semantic-conventions-genai
  https://github.com/Arize-ai/openinference/blob/main/spec/semantic_conventions.md
  https://opentelemetry.io/docs/specs/otlp/   (OTLP/JSON encoding)

Only OTLP/JSON is supported. OTLP/protobuf is not (see docs/limitations.md).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from typing import Any

from .base import Adapter, as_docs

_LLM_OPS = {"chat", "text_completion", "generate_content", "embeddings", "completion"}
_AGENT_OPS = {"invoke_agent", "invoke_workflow"}
_OI_KIND_TO_TYPE = {
    "LLM": "llm_call",
    "EMBEDDING": "llm_call",
    "TOOL": "tool_call",
    "AGENT": "agent_run",
    "RETRIEVER": "retrieval",
}
_SPAN_KIND_CLIENT = (3, "SPAN_KIND_CLIENT")


def decode_any_value(value: Any) -> Any:
    """Decode one OTLP ``AnyValue`` into plain Python."""
    if not isinstance(value, Mapping):
        return value
    if "stringValue" in value:
        return value["stringValue"]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError):
            return None
    if "doubleValue" in value:
        return value["doubleValue"]
    if "boolValue" in value:
        return value["boolValue"]
    if "arrayValue" in value:
        return [decode_any_value(v) for v in (value["arrayValue"] or {}).get("values", [])]
    if "kvlistValue" in value:
        return {
            kv.get("key"): decode_any_value(kv.get("value"))
            for kv in (value["kvlistValue"] or {}).get("values", [])
        }
    return None


def attributes_to_dict(attributes: Any) -> dict[str, Any]:
    if isinstance(attributes, Mapping):
        return dict(attributes)
    out: dict[str, Any] = {}
    for item in attributes or []:
        if isinstance(item, Mapping) and "key" in item:
            out[str(item["key"])] = decode_any_value(item.get("value"))
    return out


def _first(attrs: Mapping[str, Any], *keys: str) -> Any:
    """First attribute present among ``keys`` (a present 0 or False still counts)."""
    for key in keys:
        if key in attrs and attrs[key] is not None:
            return attrs[key]
    return None


def _first_int(attrs: Mapping[str, Any], *keys: str) -> int | None:
    value = _first(attrs, *keys)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _as_list(value: Any) -> list[Any] | None:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def _json_value(value: Any) -> Any:
    if isinstance(value, str) and value.strip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _unwrap_tool_message(value: Any) -> Any:
    """Reduce a serialized LangChain ``ToolMessage`` to what the tool returned.

    Its envelope carries a message id and a tool call id that are new on every call, so with
    the envelope two identical results would never compare equal.
    """
    if isinstance(value, Mapping) and value.get("type") == "tool":
        data = value.get("data")
        message = data if isinstance(data, Mapping) else value
        if "content" in message and "tool_call_id" in message:
            return _json_value(message["content"])
    return value


def _indexed(attrs: Mapping[str, Any], prefix: str) -> dict[int, dict[str, Any]]:
    """Collect OpenInference flattened lists like ``llm.input_messages.0.message.role``."""
    grouped: dict[int, dict[str, Any]] = {}
    plen = len(prefix)
    for key, value in attrs.items():
        if not key.startswith(prefix):
            continue
        rest = key[plen:]
        index_text, _, field_path = rest.partition(".")
        if index_text.isdigit():
            grouped.setdefault(int(index_text), {})[field_path] = value
    return grouped


def _messages(attrs: Mapping[str, Any], genai_key: str, oi_prefix: str) -> list[dict[str, Any]] | None:
    structured = _json_value(attrs.get(genai_key))
    if isinstance(structured, list) and structured:
        return [dict(m) for m in structured if isinstance(m, Mapping)]
    grouped = _indexed(attrs, oi_prefix)
    if grouped:
        return [
            {
                "role": fields.get("message.role", ""),
                "content": fields.get("message.content", ""),
            }
            for _, fields in sorted(grouped.items())
        ]
    return None


def _ns(value: Any) -> Any:
    """Keep OTLP nanosecond strings as ints so the normalizer reads them as epoch ns."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


class OtlpJsonAdapter(Adapter):
    name = "otlp-json"
    description = "OTLP/JSON trace export (resourceSpans), GenAI semconv and OpenInference attributes."

    def can_handle(self, doc: Any) -> bool:
        return any(isinstance(d, dict) and "resourceSpans" in d for d in as_docs(doc))

    def to_raw_events(self, doc: Any) -> Iterator[dict[str, Any]]:
        for item in as_docs(doc):
            if not isinstance(item, dict):
                continue
            for resource_spans in item.get("resourceSpans", []) or []:
                resource_attrs = attributes_to_dict((resource_spans.get("resource") or {}).get("attributes"))
                for scope_spans in resource_spans.get("scopeSpans", []) or []:
                    scope_name = (scope_spans.get("scope") or {}).get("name")
                    for span in scope_spans.get("spans", []) or []:
                        raw = self._span_to_raw(span, resource_attrs, scope_name)
                        if raw is not None:
                            yield raw

    # ---- span mapping -----------------------------------------------------------
    def _span_to_raw(
        self, span: Mapping[str, Any], resource: Mapping[str, Any], scope_name: str | None
    ) -> dict[str, Any] | None:
        trace_id = span.get("traceId")
        span_id = span.get("spanId")
        if not trace_id or not span_id:
            return None
        attrs = attributes_to_dict(span.get("attributes"))
        name = str(span.get("name") or "")
        status = span.get("status") or {}

        event_type = self._event_type(attrs, span)
        raw: dict[str, Any] = {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": span.get("parentSpanId") or None,
            "event_type": event_type,
            "timestamp": _ns(span.get("startTimeUnixNano")),
            "end_timestamp": _ns(span.get("endTimeUnixNano")),
            "workflow_id": _first(attrs, "aei.workflow_id") or resource.get("service.name"),
            "session_id": _first(attrs, "aei.session_id", "gen_ai.conversation.id", "session.id"),
            "framework_name": scope_name,
            "model_provider": _first(attrs, "gen_ai.provider.name", "gen_ai.system", "llm.provider", "llm.system"),
            "model_name": _first(attrs, "gen_ai.response.model", "gen_ai.request.model", "llm.model_name"),
            "operation_id": _first(attrs, "aei.operation_id"),
            "retry_layer": _first(attrs, "aei.retry.layer"),
            "execution_attempt": _first_int(attrs, "aei.execution.attempt"),
            "purpose": _first(attrs, "aei.purpose"),
            "target_agent_name": _first(attrs, "aei.target_agent"),
            "task_completion_status": _first(attrs, "aei.completion.status"),
            "task_state": _first(attrs, "aei.task.state"),
            "state_fingerprint": _first(attrs, "aei.state.fingerprint"),
            "task_fingerprint": _first(attrs, "aei.task.fingerprint"),
            "corpus_fingerprint": _first(attrs, "aei.corpus.fingerprint"),
            "tool_arguments_fingerprint": _first(attrs, "aei.tool.arguments.fingerprint"),
            "tool_result_fingerprint": _first(attrs, "aei.tool.result.fingerprint"),
            "tool_result_tokens": _first_int(attrs, "aei.tool.result.tokens"),
            "error_signature": _first(attrs, "aei.error.signature"),
            "input_tokens": _first_int(
                attrs, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens", "llm.token_count.prompt"
            ),
            "output_tokens": _first_int(
                attrs, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens", "llm.token_count.completion"
            ),
            "cached_input_tokens": _first_int(
                attrs,
                "gen_ai.usage.cache_read.input_tokens",
                "gen_ai.usage.cache_read_input_tokens",
                "llm.token_count.prompt_details.cache_read",
            ),
            "cache_write_input_tokens": _first_int(
                attrs,
                "gen_ai.usage.cache_creation.input_tokens",
                "gen_ai.usage.cache_write.input_tokens",
                "gen_ai.usage.cache_creation_input_tokens",
                "llm.token_count.prompt_details.cache_write",
            ),
            "reasoning_tokens": _first_int(
                attrs, "gen_ai.usage.reasoning.output_tokens", "llm.token_count.completion_details.reasoning"
            ),
        }

        self._apply_agent(raw, attrs, name, event_type)
        self._apply_tool(raw, attrs, name, event_type)
        self._apply_llm_content(raw, attrs, event_type)
        self._apply_extension_lists(raw, attrs)
        self._apply_http(raw, attrs, event_type)
        self._apply_status(raw, attrs, span, status)
        extra = {"otel.span_name": name[:120]}
        if isinstance(span.get("kind"), (int, str)):
            extra["otel.span_kind"] = span["kind"]
        raw["attributes"] = {**raw.get("attributes", {}), **extra}
        return {k: v for k, v in raw.items() if v is not None}

    @staticmethod
    def _event_type(attrs: Mapping[str, Any], span: Mapping[str, Any]) -> str:
        explicit = _first(attrs, "aei.event_type")
        if explicit:
            return str(explicit)
        op = str(_first(attrs, "gen_ai.operation.name") or "")
        if op in _LLM_OPS:
            return "llm_call"
        if op in _AGENT_OPS:
            return "agent_run"
        if op == "execute_tool":
            return "tool_call"
        if op == "retrieval":
            return "retrieval"
        if op == "plan":
            return "planning"
        oi_kind = str(_first(attrs, "openinference.span.kind") or "").upper()
        if oi_kind in _OI_KIND_TO_TYPE:
            return _OI_KIND_TO_TYPE[oi_kind]
        is_http = _first(attrs, "http.request.method", "http.method", "url.full") is not None
        if is_http and span.get("kind") in _SPAN_KIND_CLIENT:
            return "http_request"
        if _first(attrs, "gen_ai.request.model", "llm.model_name") is not None:
            return "llm_call"
        return "other"

    @staticmethod
    def _apply_agent(raw: dict[str, Any], attrs: Mapping[str, Any], name: str, event_type: str) -> None:
        agent = _first(attrs, "gen_ai.agent.name", "agent.name", "graph.node.name", "aei.agent_name")
        if agent is None and event_type == "agent_run" and name:
            agent = name.split(" ", 1)[1] if name.startswith("invoke_agent ") else name
        raw["agent_name"] = agent
        if event_type == "agent_run":
            task = _first(attrs, "aei.task.text", "input.value")
            if task is None:
                msgs = _messages(attrs, "gen_ai.input.messages", "llm.input_messages.")
                if msgs:
                    users = [m for m in msgs if str(m.get("role")) == "user"]
                    task = _message_content(users[0] if users else msgs[0])
            if isinstance(task, str) and raw.get("task_fingerprint") is None:
                raw["task_text"] = task

    @staticmethod
    def _apply_tool(raw: dict[str, Any], attrs: Mapping[str, Any], name: str, event_type: str) -> None:
        if event_type not in ("tool_call", "retrieval"):
            return
        tool = _first(attrs, "gen_ai.tool.name", "tool.name", "tool_call.function.name")
        if tool is None and name:
            tool = name.split(" ", 1)[1] if name.startswith("execute_tool ") else name
        raw["tool_name"] = tool
        args = _first(attrs, "gen_ai.tool.call.arguments", "tool.parameters", "tool_call.function.arguments", "input.value")
        if args is not None and raw.get("tool_arguments_fingerprint") is None:
            raw["tool_arguments"] = _json_value(args)
        result = _first(attrs, "gen_ai.tool.call.result", "output.value")
        if result is not None and raw.get("tool_result_fingerprint") is None:
            raw["tool_result"] = _unwrap_tool_message(_json_value(result))
        grouped = _indexed(attrs, "retrieval.documents.")
        if grouped:
            raw["documents"] = [
                {
                    "id": f.get("document.id"),
                    "content": f.get("document.content"),
                }
                for _, f in sorted(grouped.items())
            ]

    @staticmethod
    def _apply_llm_content(raw: dict[str, Any], attrs: Mapping[str, Any], event_type: str) -> None:
        if event_type != "llm_call":
            return
        messages = _messages(attrs, "gen_ai.input.messages", "llm.input_messages.")
        if messages:
            raw["prompt_messages"] = messages
        elif _first(attrs, "input.value") is not None:
            raw["prompt_text"] = str(attrs["input.value"])
        out = _messages(attrs, "gen_ai.output.messages", "llm.output_messages.")
        if out:
            raw["output_text"] = "\n".join(_message_content(m) for m in out)
        elif _first(attrs, "output.value") is not None:
            raw["output_text"] = str(attrs["output.value"])

    @staticmethod
    def _apply_extension_lists(raw: dict[str, Any], attrs: Mapping[str, Any]) -> None:
        for attr_key, field in (
            ("aei.document.ids", "document_ids"),
            ("aei.document.fingerprints", "document_fingerprints"),
            ("aei.consumed.fingerprints", "consumed_fingerprints"),
            ("aei.prompt.segments", "prompt_segments"),
        ):
            value = _as_list(attrs.get(attr_key))
            if value:
                raw[field] = value

    @staticmethod
    def _apply_http(raw: dict[str, Any], attrs: Mapping[str, Any], event_type: str) -> None:
        if event_type != "http_request":
            return
        raw["retry_layer"] = raw.get("retry_layer") or "transport"
        resend = _first_int(attrs, "http.request.resend_count")
        if resend is not None and raw.get("execution_attempt") is None:
            raw["execution_attempt"] = resend + 1
        method = _first(attrs, "http.request.method", "http.method") or ""
        target = _first(attrs, "url.full", "http.url") or "{}:{}{}".format(
            _first(attrs, "server.address", "net.peer.name") or "", _first(attrs, "server.port") or "",
            _first(attrs, "url.path", "http.target") or "",
        )
        if raw.get("tool_arguments_fingerprint") is None:
            raw["tool_arguments"] = {"method": method, "target": target}
        code = _first_int(attrs, "http.response.status_code", "http.status_code")
        if code is not None:
            raw["http_status_code"] = code

    @staticmethod
    def _apply_status(
        raw: dict[str, Any], attrs: Mapping[str, Any], span: Mapping[str, Any], status: Mapping[str, Any]
    ) -> None:
        code = status.get("code")
        is_error = code in (2, "STATUS_CODE_ERROR", "ERROR")
        error_type = _first(attrs, "error.type")
        message = status.get("message")
        for event in span.get("events", []) or []:
            if event.get("name") == "exception":
                ev_attrs = attributes_to_dict(event.get("attributes"))
                error_type = error_type or ev_attrs.get("exception.type")
                message = message or ev_attrs.get("exception.message")
                is_error = True
        http_code = raw.pop("http_status_code", None)
        if http_code is not None and http_code >= 400:
            is_error = True
            error_type = error_type or f"http_{http_code}"
        if error_type is not None:
            is_error = True
        if is_error:
            raw["status"] = "error"
            raw["error_type"] = str(error_type) if error_type else "error"
            if message:
                raw["error_message"] = str(message)
        elif code in (1, "STATUS_CODE_OK", "OK"):
            raw["status"] = "ok"
        if http_code is not None:
            raw["attributes"] = {**raw.get("attributes", {}), "http_status_code": http_code}


def _message_content(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    if content is None and "parts" in message:
        content = message["parts"]
    if isinstance(content, str):
        return content
    return json.dumps(content, sort_keys=True) if content is not None else ""
