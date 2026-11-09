"""Deterministic trace builder for tests, benchmarks and regression traces.

The builder keeps a virtual clock, so traces are byte-for-byte reproducible. It stores only
fingerprints (it hashes the logical values you give it), so the traces it writes contain no
raw content, matching what a privacy-conscious exporter would send.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..normalization.fingerprint import fingerprint


def fp(value: Any) -> str:
    """Fingerprint a logical value (a query, a document id, a task description)."""
    return fingerprint(value)


def seg(kind: str, name: str, tokens: int) -> dict[str, Any]:
    """A prompt segment identified by a logical name; identical names give identical fingerprints."""
    return {"fingerprint": fp(name), "kind": kind, "tokens": tokens}


class TraceBuilder:
    def __init__(
        self,
        trace_id: str,
        *,
        workflow_id: str | None = None,
        framework: str = "custom-python",
        provider: str = "example_provider",
        start: str = "2026-01-15T10:00:00+00:00",
    ) -> None:
        self.trace_id = trace_id
        self.workflow_id = workflow_id
        self.framework = framework
        self.provider = provider
        self.now = datetime.fromisoformat(start).astimezone(timezone.utc)
        self.events: list[dict[str, Any]] = []
        self._counter = 0
        self._stack: list[str] = []

    # ---- clock and ids ---------------------------------------------------------------
    def tick(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def _iso(self, when: datetime) -> str:
        return when.isoformat().replace("+00:00", "Z")

    def _new_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}{self._counter:03d}"

    @property
    def parent(self) -> str | None:
        return self._stack[-1] if self._stack else None

    # ---- primitives ------------------------------------------------------------------------
    def _add(self, event_type: str, prefix: str, fields: dict[str, Any], *, duration: float | None) -> dict[str, Any]:
        span_id = fields.pop("span_id", None) or self._new_id(prefix)
        parent = fields.pop("parent", self.parent)
        event: dict[str, Any] = {
            "trace_id": self.trace_id,
            "span_id": span_id,
            "event_type": event_type,
            "timestamp": self._iso(self.now),
            "framework_name": self.framework,
        }
        if parent is not None:
            event["parent_span_id"] = parent
        if self.workflow_id:
            event["workflow_id"] = self.workflow_id
        for key, value in fields.items():
            if value is not None:
                event[key] = value
        if duration is not None:
            self.tick(duration)
            event["end_timestamp"] = self._iso(self.now)
        self.events.append(event)
        return event

    @contextmanager
    def container(self, event_type: str, prefix: str, **fields: Any) -> Iterator[str]:
        """A span that encloses other spans (agent run, delegation, retry attempt)."""
        event = self._add(event_type, prefix, fields, duration=None)
        self._stack.append(event["span_id"])
        try:
            yield event["span_id"]
        finally:
            self._stack.pop()
            event["end_timestamp"] = self._iso(self.now)

    # ---- spans -------------------------------------------------------------------------------
    def agent_run(self, agent: str, *, task: str | None = None, **fields: Any) -> Any:
        if task is not None:
            fields["task_fingerprint"] = fp(task)
        return self.container("agent_run", "run", agent_name=agent, **fields)

    def delegation(self, parent_agent: str, child_agent: str, task: str | None = None, **fields: Any) -> Any:
        extra = {"task_fingerprint": fp(task)} if task is not None else {}
        return self.container("delegation", "del", agent_name=parent_agent, target_agent_name=child_agent, **extra, **fields)

    def llm(
        self,
        agent: str,
        model: str = "example-large",
        *,
        input_tokens: int | None,
        output_tokens: int | None,
        purpose: str | None = None,
        segments: list[dict[str, Any]] | None = None,
        output: str | None = None,
        duration: float = 1.0,
        cached: int | None = None,
        **fields: Any,
    ) -> str:
        extra: dict[str, Any] = {}
        if segments is not None:
            extra["prompt_segments"] = segments
        if output is not None:
            extra["output_fingerprint"] = fp(output)
        event = self._add(
            "llm_call",
            "llm",
            {
                "agent_name": agent,
                "model_provider": self.provider,
                "model_name": model,
                "purpose": purpose,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_input_tokens": cached,
                **extra,
                **fields,
            },
            duration=duration,
        )
        return str(event["span_id"])

    def tool(
        self,
        agent: str,
        name: str,
        args: Any,
        result: Any = None,
        *,
        error: tuple[str, str] | None = None,
        duration: float = 0.5,
        event_type: str = "tool_call",
        **fields: Any,
    ) -> str:
        payload: dict[str, Any] = {
            "agent_name": agent,
            "tool_name": name,
            "tool_arguments_fingerprint": fp(args),
        }
        if error is not None:
            payload.update(status="error", error_type=error[0], error_message=error[1])
        else:
            payload["status"] = "ok"
            if result is not None:
                payload["tool_result_fingerprint"] = fp(result)
        payload.update(fields)
        return str(self._add(event_type, "tool", payload, duration=duration)["span_id"])

    def retrieval(self, agent: str, name: str, args: Any, doc_ids: list[str], *, corpus: str | None = None, tokens_per_doc: int = 900, **fields: Any) -> str:
        payload: dict[str, Any] = {
            "document_ids": doc_ids,
            "document_fingerprints": [fp(f"content:{d}") for d in doc_ids],
            "tool_result_tokens": tokens_per_doc * len(doc_ids),
        }
        if corpus is not None:
            payload["corpus_fingerprint"] = fp(corpus)
        payload.update(fields)
        return self.tool(agent, name, args, result=sorted(doc_ids), event_type="retrieval", **payload)

    def http(self, *, status: int | None = None, attempt: int | None = None, request: Any = "POST /v1/chat", duration: float = 0.3, **fields: Any) -> str:
        payload: dict[str, Any] = {
            "tool_arguments_fingerprint": fp(request),
            "retry_layer": "transport",
        }
        if attempt is not None:
            payload["execution_attempt"] = attempt
        if status is not None:
            payload["status"] = "ok" if status < 400 else "error"
            if status >= 400:
                payload["error_type"] = f"http_{status}"
                payload["error_message"] = f"HTTP {status}"
        payload.update(fields)
        return str(self._add("http_request", "http", payload, duration=duration)["span_id"])

    def state(self, agent: str, task_state: str, *, completion: str | None = None, **fields: Any) -> str:
        return str(
            self._add(
                "state_transition",
                "st",
                {"agent_name": agent, "task_state": task_state, "task_completion_status": completion, **fields},
                duration=0.0,
            )["span_id"]
        )

    def complete(self, agent: str, **fields: Any) -> str:
        return str(
            self._add(
                "completion_signal",
                "done",
                {"agent_name": agent, "task_completion_status": "completed", "status": "ok", **fields},
                duration=0.0,
            )["span_id"]
        )

    # ---- output ----------------------------------------------------------------------------
    def document(self, description: str = "") -> dict[str, Any]:
        doc: dict[str, Any] = {
            "schema_version": "1.0",
            "trace_id": self.trace_id,
            "framework_name": self.framework,
            "events": self.events,
        }
        if self.workflow_id:
            doc["workflow_id"] = self.workflow_id
        if description:
            doc["description"] = description
        return doc

    def write(self, path: str | Path, description: str = "") -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.document(description), indent=2) + "\n", encoding="utf-8", newline="\n")
        return target
