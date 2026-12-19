"""Canonical, framework-independent event model.

One ``CanonicalEvent`` describes one span-like unit of agent execution (an agent
run, an LLM call, a tool call, a delegation, a transport attempt, and so on).
Every adapter converts its source format into this shape, and every detector
reads only this shape.

Conventions that matter for correctness:

* ``None`` means "telemetry not available". It is never silently turned into 0.
  A real zero is stored as ``0``.
* ``input_tokens`` is the TOTAL input size and already includes
  ``cached_input_tokens`` and ``cache_write_input_tokens`` (both are subsets).
  Adapters for providers that report cache tokens separately (for example
  Anthropic) add them before storing. See ``normalization/usage.py``.
* Raw prompts, tool arguments and tool results are never stored. Only
  fingerprints (hashes) and token counts are kept.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

SCHEMA_VERSION = "1.0"

STATUSES = ("ok", "error", "timeout", "cancelled", "unknown")
COMPLETION_STATUSES = ("not_started", "in_progress", "completed", "failed", "cancelled", "unknown")
RETRY_LAYERS = ("application", "framework", "transport")
SEGMENT_KINDS = (
    "system",
    "instructions",
    "tools_schema",
    "user",
    "assistant_output",
    "tool_result",
    "document",
    "agent_response",
    "retrieved_context",
    "history",
    "other",
)


class EventType(str, Enum):
    """Normalized event categories."""

    AGENT_RUN = "agent_run"
    DELEGATION = "delegation"
    LLM_CALL = "llm_call"
    TOOL_CALL = "tool_call"
    RETRIEVAL = "retrieval"
    PLANNING = "planning"
    VALIDATION = "validation"
    HTTP_REQUEST = "http_request"
    STATE_TRANSITION = "state_transition"
    COMPLETION_SIGNAL = "completion_signal"
    OTHER = "other"


EVENT_TYPE_ALIASES: dict[str, EventType] = {
    "agent": EventType.AGENT_RUN,
    "agent_run": EventType.AGENT_RUN,
    "invoke_agent": EventType.AGENT_RUN,
    "invoke_workflow": EventType.AGENT_RUN,
    "workflow": EventType.AGENT_RUN,
    "delegation": EventType.DELEGATION,
    "delegate": EventType.DELEGATION,
    "handoff": EventType.DELEGATION,
    "llm": EventType.LLM_CALL,
    "llm_call": EventType.LLM_CALL,
    "generation": EventType.LLM_CALL,
    "chat": EventType.LLM_CALL,
    "completion": EventType.LLM_CALL,
    "tool": EventType.TOOL_CALL,
    "tool_call": EventType.TOOL_CALL,
    "function": EventType.TOOL_CALL,
    "execute_tool": EventType.TOOL_CALL,
    "retrieval": EventType.RETRIEVAL,
    "retriever": EventType.RETRIEVAL,
    "search": EventType.RETRIEVAL,
    "planning": EventType.PLANNING,
    "plan": EventType.PLANNING,
    "validation": EventType.VALIDATION,
    "http": EventType.HTTP_REQUEST,
    "http_request": EventType.HTTP_REQUEST,
    "transport": EventType.HTTP_REQUEST,
    "state_transition": EventType.STATE_TRANSITION,
    "state": EventType.STATE_TRANSITION,
    "completion_signal": EventType.COMPLETION_SIGNAL,
    "termination": EventType.COMPLETION_SIGNAL,
    "other": EventType.OTHER,
}

OPERATION_TYPES = frozenset(
    {EventType.LLM_CALL, EventType.TOOL_CALL, EventType.RETRIEVAL, EventType.HTTP_REQUEST}
)
TOOL_LIKE_TYPES = frozenset({EventType.TOOL_CALL, EventType.RETRIEVAL})


@dataclass(frozen=True)
class PromptSegment:
    """A hashed slice of an LLM prompt. Carries no raw text."""

    fingerprint: str
    kind: str = "other"
    tokens: int | None = None
    tokens_estimated: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"fingerprint": self.fingerprint, "kind": self.kind}
        if self.tokens is not None:
            out["tokens"] = self.tokens
        if self.tokens_estimated:
            out["tokens_estimated"] = True
        return out


@dataclass
class CanonicalEvent:
    """One normalized execution event. See module docstring for conventions."""

    trace_id: str
    span_id: str
    event_type: EventType
    timestamp: datetime
    schema_version: str = SCHEMA_VERSION
    parent_span_id: str | None = None
    session_id: str | None = None
    workflow_id: str | None = None
    operation_id: str | None = None
    end_timestamp: datetime | None = None
    agent_name: str | None = None
    target_agent_name: str | None = None
    framework_name: str | None = None
    model_provider: str | None = None
    model_name: str | None = None
    execution_attempt: int | None = None
    execution_depth: int | None = None
    retry_layer: str | None = None
    purpose: str | None = None
    tool_name: str | None = None
    tool_arguments_fingerprint: str | None = None
    tool_result_fingerprint: str | None = None
    tool_result_tokens: int | None = None
    task_fingerprint: str | None = None
    prompt_fingerprint: str | None = None
    output_fingerprint: str | None = None
    state_fingerprint: str | None = None
    corpus_fingerprint: str | None = None
    document_ids: list[str] | None = None
    document_fingerprints: list[str] | None = None
    consumed_fingerprints: list[str] | None = None
    prompt_segments: list[PromptSegment] | None = None
    status: str = "unknown"
    error_type: str | None = None
    error_signature: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    task_state: str | None = None
    task_completion_status: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    source: str | None = None
    seq: int = 0

    # ---- convenience predicates -------------------------------------------------
    @property
    def is_llm(self) -> bool:
        return self.event_type is EventType.LLM_CALL

    @property
    def is_tool_like(self) -> bool:
        return self.event_type in TOOL_LIKE_TYPES

    @property
    def is_failure(self) -> bool:
        return self.status in ("error", "timeout")

    @property
    def has_usage(self) -> bool:
        return self.input_tokens is not None or self.output_tokens is not None

    @property
    def end_or_start(self) -> datetime:
        return self.end_timestamp or self.timestamp

    def input_token_breakdown(self) -> tuple[int, int, int] | None:
        """Return (uncached, cached, cache_write) input tokens, or None if input is unknown.

        Missing cache fields are treated as 0 *within a known input total*, which is the
        only safe reading: the total is known, and cached is a subset of it.
        """
        if self.input_tokens is None:
            return None
        cached = self.cached_input_tokens or 0
        written = self.cache_write_input_tokens or 0
        uncached = max(self.input_tokens - cached - written, 0)
        return uncached, cached, written

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-ready dict. Null and empty fields are omitted."""
        out: dict[str, Any] = {}
        for key, value in self.__dict__.items():
            if key in ("seq",):
                continue
            if value is None or value == {} or value == []:
                continue
            if isinstance(value, Enum):
                out[key] = value.value
            elif isinstance(value, datetime):
                out[key] = value.isoformat().replace("+00:00", "Z")
            elif key == "prompt_segments":
                out[key] = [seg.to_dict() for seg in value]
            else:
                out[key] = value
        return out
