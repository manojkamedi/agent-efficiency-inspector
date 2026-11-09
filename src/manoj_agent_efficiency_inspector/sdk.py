"""Minimal tracer for custom Python agents. Emits canonical events, never raw content.

    from manoj_agent_efficiency_inspector.sdk import Tracer

    tracer = Tracer("traces/run-001.jsonl", workflow_id="research")
    with tracer.agent("orchestrator", task="summarize the incident reports"):
        with tracer.llm("example-large", provider="example_provider", purpose="route") as call:
            reply = my_llm(prompt)
            call.set_usage(input_tokens=1200, output_tokens=90)
            call.set_output(reply)
        with tracer.tool("search_docs", arguments={"query": "retries"}) as call:
            docs = search("retries")
            call.set_result(docs)

Values you pass (arguments, results, prompts, tasks, documents) are fingerprinted immediately.
The original text is never written to the trace. Error messages are reduced to a signature.
Spans are written when they end, like an OpenTelemetry exporter would, so a parent follows its
children in the file. The analyzer does not depend on file order.
"""

from __future__ import annotations

import contextvars
import json
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .normalization.errors import make_error_signature
from .normalization.fingerprint import (
    FingerprintOptions,
    estimate_tokens,
    fingerprint,
    fingerprint_text,
)
from .normalization.usage import normalize_usage

Sink = Callable[[dict[str, Any]], None]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class SpanHandle:
    """Handed to the ``with`` block so it can attach what it learned while running."""

    def __init__(self, tracer: Tracer, event: dict[str, Any]) -> None:
        self._tracer = tracer
        self.event = event

    @property
    def span_id(self) -> str:
        return str(self.event["span_id"])

    def set(self, **fields: Any) -> SpanHandle:
        self.event.update({k: v for k, v in fields.items() if v is not None})
        return self

    def set_usage(
        self,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        cache_write_input_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        usage: Mapping[str, Any] | None = None,
    ) -> SpanHandle:
        """Record provider-reported usage. Pass counts directly, or the provider's usage object
        (OpenAI-style and Anthropic-style are both understood). Never pass 0 for 'unknown'."""
        if usage is not None:
            norm = normalize_usage(self.event.get("model_provider"), usage)
            input_tokens = norm.input_tokens if input_tokens is None else input_tokens
            output_tokens = norm.output_tokens if output_tokens is None else output_tokens
            cached_input_tokens = norm.cached_input_tokens if cached_input_tokens is None else cached_input_tokens
            cache_write_input_tokens = norm.cache_write_input_tokens if cache_write_input_tokens is None else cache_write_input_tokens
            reasoning_tokens = norm.reasoning_tokens if reasoning_tokens is None else reasoning_tokens
        return self.set(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            cache_write_input_tokens=cache_write_input_tokens,
            reasoning_tokens=reasoning_tokens,
        )

    def set_arguments(self, value: Any) -> SpanHandle:
        return self.set(tool_arguments_fingerprint=fingerprint(value, self._tracer.fp_options))

    def set_result(self, value: Any, *, tokens: int | None = None) -> SpanHandle:
        self.set(tool_result_fingerprint=fingerprint(value, self._tracer.fp_options))
        text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
        return self.set(tool_result_tokens=tokens if tokens is not None else estimate_tokens(text))

    def set_output(self, text: str) -> SpanHandle:
        return self.set(output_fingerprint=fingerprint_text(text, self._tracer.fp_options))

    def set_task(self, text: str) -> SpanHandle:
        return self.set(task_fingerprint=fingerprint_text(text, self._tracer.fp_options))

    def set_state(self, state: str | Mapping[str, Any], *, completion: str | None = None) -> SpanHandle:
        fp = fingerprint(state, self._tracer.fp_options)
        return self.set(state_fingerprint=fp, task_state=state if isinstance(state, str) else None, task_completion_status=completion)

    def set_prompt(self, messages: list[Mapping[str, Any]]) -> SpanHandle:
        """Provide messages as ``{'role', 'content'}`` (optionally ``kind``). Stored as fingerprints with
        estimated token counts, scaled to the reported input total during normalization."""
        roles = {"system": "system", "developer": "instructions", "user": "user", "assistant": "assistant_output", "tool": "tool_result"}
        segments = []
        for message in messages:
            text = str(message.get("content", ""))
            kind = str(message.get("kind") or roles.get(str(message.get("role", "")).lower(), "other"))
            segments.append(
                {"fingerprint": fingerprint_text(text, self._tracer.fp_options), "kind": kind, "tokens": estimate_tokens(text), "tokens_estimated": True}
            )
        return self.set(prompt_segments=segments)

    def set_documents(self, documents: list[Mapping[str, Any]]) -> SpanHandle:
        """Retrieved documents: ``{'id', 'content' | 'fingerprint', 'tokens'}``. Content is hashed, not stored."""
        ids = [str(d["id"]) for d in documents if d.get("id") is not None]
        fps = []
        for d in documents:
            if d.get("fingerprint"):
                fps.append(str(d["fingerprint"]))
            elif d.get("content") is not None:
                fps.append(fingerprint_text(str(d["content"]), self._tracer.fp_options))
        tokens = [d.get("tokens") for d in documents]
        self.set(document_ids=ids or None, document_fingerprints=fps or None)
        if fps:
            self.set(tool_result_fingerprint=fingerprint(sorted(fps), self._tracer.fp_options))
        if tokens and all(isinstance(t, int) for t in tokens):
            self.set(tool_result_tokens=sum(tokens))
        return self

    def fail(self, error_type: str, message: str | None = None) -> SpanHandle:
        return self.set(status="error", error_type=error_type, error_signature=make_error_signature(error_type, message, self._tracer.fp_options.salt))


class Tracer:
    def __init__(
        self,
        sink: str | Path | Sink | None = None,
        *,
        trace_id: str | None = None,
        workflow_id: str | None = None,
        framework_name: str = "custom-python",
        salt: str = "",
    ) -> None:
        self.trace_id = trace_id or uuid.uuid4().hex
        self.workflow_id = workflow_id
        self.framework_name = framework_name
        self.fp_options = FingerprintOptions(salt=salt)
        self.events: list[dict[str, Any]] = []
        self._current: contextvars.ContextVar[str | None] = contextvars.ContextVar(f"aei-span-{id(self)}", default=None)
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._callback: Sink | None = None
        if isinstance(sink, (str, Path)):
            self._path = Path(sink)
            self._path.parent.mkdir(parents=True, exist_ok=True)
        elif callable(sink):
            self._callback = sink

    # ---- core ---------------------------------------------------------------------------
    def _emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            self.events.append(event)
            if self._path is not None:
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event) + "\n")
        if self._callback is not None:
            self._callback(event)

    @contextmanager
    def span(self, event_type: str, **fields: Any) -> Iterator[SpanHandle]:
        span_id = uuid.uuid4().hex[:16]
        event: dict[str, Any] = {
            "schema_version": "1.0",
            "trace_id": self.trace_id,
            "span_id": span_id,
            "event_type": event_type,
            "timestamp": _now(),
            "framework_name": self.framework_name,
        }
        parent = self._current.get()
        if parent:
            event["parent_span_id"] = parent
        if self.workflow_id:
            event["workflow_id"] = self.workflow_id
        event.update({k: v for k, v in fields.items() if v is not None})
        handle = SpanHandle(self, event)
        token = self._current.set(span_id)
        try:
            yield handle
        except BaseException as exc:
            handle.fail(type(exc).__name__, str(exc))
            raise
        finally:
            self._current.reset(token)
            event["end_timestamp"] = _now()
            event.setdefault("status", "ok")
            self._emit(event)

    # ---- conveniences -------------------------------------------------------------------------
    def agent(self, name: str, *, task: str | None = None, **fields: Any) -> Any:
        extra = {"task_fingerprint": fingerprint_text(task, self.fp_options)} if task else {}
        return self.span("agent_run", agent_name=name, **extra, **fields)

    def delegation(self, parent_agent: str, child_agent: str, *, task: str | None = None, **fields: Any) -> Any:
        extra = {"task_fingerprint": fingerprint_text(task, self.fp_options)} if task else {}
        return self.span("delegation", agent_name=parent_agent, target_agent_name=child_agent, **extra, **fields)

    def llm(self, model: str, *, provider: str | None = None, agent: str | None = None, purpose: str | None = None, **fields: Any) -> Any:
        return self.span("llm_call", model_name=model, model_provider=provider, agent_name=agent, purpose=purpose, **fields)

    def tool(self, name: str, *, arguments: Any = None, agent: str | None = None, **fields: Any) -> Any:
        extra = {"tool_arguments_fingerprint": fingerprint(arguments, self.fp_options)} if arguments is not None else {}
        return self.span("tool_call", tool_name=name, agent_name=agent, **extra, **fields)

    def retrieval(self, name: str, *, arguments: Any = None, agent: str | None = None, **fields: Any) -> Any:
        extra = {"tool_arguments_fingerprint": fingerprint(arguments, self.fp_options)} if arguments is not None else {}
        return self.span("retrieval", tool_name=name, agent_name=agent, **extra, **fields)

    def complete(self, agent: str | None = None) -> None:
        with self.span("completion_signal", agent_name=agent, task_completion_status="completed"):
            pass
