"""Turn loosely canonical dicts into ``CanonicalEvent`` objects.

The normalizer is the only place raw content is touched. It fingerprints prompts, tool
arguments, tool results, documents and task state, derives error signatures, converts
provider usage objects, and then discards the raw values.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any

from ..schema.models import (
    COMPLETION_STATUSES,
    EVENT_TYPE_ALIASES,
    RETRY_LAYERS,
    SCHEMA_VERSION,
    SEGMENT_KINDS,
    CanonicalEvent,
    EventType,
    PromptSegment,
)
from .errors import make_error_signature
from .fingerprint import (
    DEFAULT_VOLATILE_KEYS,
    FingerprintOptions,
    estimate_tokens,
    fingerprint,
    fingerprint_text,
)
from .redaction import compile_patterns, redact_text, redact_value
from .timestamps import parse_timestamp
from .usage import normalize_usage, to_token_count


class NormalizationError(ValueError):
    """Raised when an event cannot be normalized (missing identity or timestamp)."""


@dataclass
class NormalizerConfig:
    salt: str = ""
    case_insensitive_args: bool = False
    volatile_keys: frozenset[str] = DEFAULT_VOLATILE_KEYS
    redact_patterns: tuple[str, ...] = ()
    max_attribute_chars: int = 200
    max_attributes: int = 50

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> NormalizerConfig:
        data = data or {}
        volatile = DEFAULT_VOLATILE_KEYS | frozenset(
            str(k).lower() for k in data.get("extra_volatile_keys", [])
        )
        return cls(
            salt=str(data.get("fingerprint_salt", "")),
            case_insensitive_args=bool(data.get("case_insensitive_args", False)),
            volatile_keys=volatile,
            redact_patterns=tuple(data.get("redact_patterns", [])),
        )

    def fingerprint_options(self) -> FingerprintOptions:
        return FingerprintOptions(
            salt=self.salt,
            volatile_keys=self.volatile_keys,
            case_insensitive=self.case_insensitive_args,
        )


_KNOWN_KEYS = {f.name for f in fields(CanonicalEvent)} | {
    "usage",
    "tool_arguments",
    "tool_result",
    "prompt_text",
    "prompt_messages",
    "output_text",
    "task_text",
    "documents",
    "error_message",
    "error",
}

_STATUS_MAP = {
    "ok": "ok",
    "success": "ok",
    "succeeded": "ok",
    "completed": "ok",
    "complete": "ok",
    "done": "ok",
    "error": "error",
    "failed": "error",
    "failure": "error",
    "fail": "error",
    "exception": "error",
    "timeout": "timeout",
    "timed_out": "timeout",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "unset": "unknown",
    "unknown": "unknown",
}

_ROLE_KIND = {
    "system": "system",
    "developer": "instructions",
    "user": "user",
    "human": "user",
    "assistant": "assistant_output",
    "ai": "assistant_output",
    "tool": "tool_result",
    "function": "tool_result",
}


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _retained(value: Any) -> str:
    """Make a string safe to keep in an event, and so to print in any report.

    Control characters become spaces: they could drive a terminal, or start a new line that a CI
    log reads as a workflow command. Text that is not valid Unicode cannot be written as UTF-8,
    so the event is refused.
    """
    text = _CONTROL_CHARS.sub(" ", str(value))
    if not text.isascii():
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise NormalizationError("invalid Unicode in a name, id or attribute") from None
    return text


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return _retained(value).strip() or None


def _int_at_least(value: Any, minimum: int) -> int | None:
    count = to_token_count(value)
    return count if count is not None and count >= minimum else None


def _message_text(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    if content is None and "parts" in message:
        content = message["parts"]
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: list[str] = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, Mapping):
                text = part.get("text", part.get("content"))
                pieces.append(text if isinstance(text, str) else json.dumps(part, sort_keys=True))
        return "\n".join(pieces)
    return "" if content is None else json.dumps(content, sort_keys=True)


@dataclass
class NormalizeResult:
    event: CanonicalEvent
    notes: list[str] = field(default_factory=list)
    assumed_utc: bool = False


class Normalizer:
    """Stateless apart from its configuration. Safe to share across threads."""

    def __init__(self, config: NormalizerConfig | None = None) -> None:
        self.config = config or NormalizerConfig()
        self._fp_opts = self.config.fingerprint_options()
        self._redact = compile_patterns(self.config.redact_patterns)

    # ---- public --------------------------------------------------------------
    def normalize(
        self, raw: Mapping[str, Any], *, source: str | None = None, seq: int = 0
    ) -> NormalizeResult:
        notes: list[str] = []
        for key in raw:
            if key not in _KNOWN_KEYS:
                notes.append(f"unknown field '{_retained(key)}' ignored")

        trace_id = _text(raw.get("trace_id"))
        span_id = _text(raw.get("span_id"))
        if not trace_id or not span_id:
            raise NormalizationError("event is missing trace_id or span_id")

        raw_type = _text(raw.get("event_type"))
        if raw_type is None:
            raise NormalizationError("event is missing event_type")
        event_type = EVENT_TYPE_ALIASES.get(raw_type.lower())
        if event_type is None:
            notes.append(f"unknown event_type '{raw_type}' mapped to 'other'")
            event_type = EventType.OTHER

        if raw.get("timestamp") is None:
            raise NormalizationError("event is missing timestamp")
        try:
            timestamp, assumed_utc = parse_timestamp(raw["timestamp"])
        except ValueError as exc:
            raise NormalizationError(str(exc)) from exc
        end_timestamp = None
        if raw.get("end_timestamp") is not None:
            try:
                end_timestamp, end_assumed = parse_timestamp(raw["end_timestamp"])
                assumed_utc = assumed_utc or end_assumed
            except ValueError:
                notes.append("unparseable end_timestamp ignored")
        if end_timestamp is not None and end_timestamp < timestamp:
            notes.append("end_timestamp earlier than timestamp; ignored")
            end_timestamp = None

        provider, model = self._provider_and_model(raw)
        event = CanonicalEvent(
            trace_id=trace_id,
            span_id=span_id,
            event_type=event_type,
            timestamp=timestamp,
            end_timestamp=end_timestamp,
            schema_version=_text(raw.get("schema_version")) or SCHEMA_VERSION,
            parent_span_id=_text(raw.get("parent_span_id")),
            session_id=_text(raw.get("session_id")),
            workflow_id=_text(raw.get("workflow_id")),
            operation_id=_text(raw.get("operation_id")),
            agent_name=_text(raw.get("agent_name")),
            target_agent_name=_text(raw.get("target_agent_name")),
            framework_name=_text(raw.get("framework_name")),
            model_provider=provider,
            model_name=model,
            purpose=(_text(raw.get("purpose")) or "").lower() or None,
            tool_name=_text(raw.get("tool_name")),
            source=source,
            seq=seq,
        )

        event.execution_attempt = _int_at_least(raw.get("execution_attempt"), 1)
        if raw.get("execution_attempt") is not None and event.execution_attempt is None:
            notes.append("invalid execution_attempt ignored")
        event.execution_depth = _int_at_least(raw.get("execution_depth"), 0)

        layer = (_text(raw.get("retry_layer")) or "").lower() or None
        if layer is not None and layer not in RETRY_LAYERS:
            notes.append(f"unknown retry_layer '{layer}' ignored")
            layer = None
        event.retry_layer = layer

        self._apply_usage(event, raw, notes)
        self._apply_content_fingerprints(event, raw, notes)
        self._apply_status_and_error(event, raw)
        self._apply_state(event, raw)
        self._apply_attributes(event, raw)
        return NormalizeResult(event=event, notes=notes, assumed_utc=assumed_utc)

    # ---- helpers -------------------------------------------------------------
    def _provider_and_model(self, raw: Mapping[str, Any]) -> tuple[str | None, str | None]:
        provider = (_text(raw.get("model_provider")) or "").lower() or None
        model = (_text(raw.get("model_name")) or "").lower() or None
        if model and "/" in model and provider is None:
            provider, _, model = model.partition("/")
        return provider, model

    def _apply_usage(self, event: CanonicalEvent, raw: Mapping[str, Any], notes: list[str]) -> None:
        usage = raw.get("usage")
        norm = normalize_usage(event.model_provider, usage) if isinstance(usage, Mapping) else None
        if norm is not None:
            notes.extend(norm.notes)

        def pick(name: str, from_usage: int | None) -> int | None:
            if raw.get(name) is not None:
                value = to_token_count(raw[name])
                if value is None:
                    notes.append(f"invalid {name} ignored")
                return value
            return from_usage

        event.input_tokens = pick("input_tokens", norm.input_tokens if norm else None)
        event.output_tokens = pick("output_tokens", norm.output_tokens if norm else None)
        event.cached_input_tokens = pick(
            "cached_input_tokens", norm.cached_input_tokens if norm else None
        )
        event.cache_write_input_tokens = pick(
            "cache_write_input_tokens", norm.cache_write_input_tokens if norm else None
        )
        event.reasoning_tokens = pick("reasoning_tokens", norm.reasoning_tokens if norm else None)
        if (
            event.input_tokens is not None
            and event.cached_input_tokens is not None
            and event.cached_input_tokens > event.input_tokens
        ):
            notes.append("cached_input_tokens exceeds input_tokens; usage may be inconsistent")

    def _apply_content_fingerprints(
        self, event: CanonicalEvent, raw: Mapping[str, Any], notes: list[str]
    ) -> None:
        opts = self._fp_opts

        def explicit(name: str) -> str | None:
            return _text(raw.get(name))

        if raw.get("tool_arguments") is not None and not explicit("tool_arguments_fingerprint"):
            event.tool_arguments_fingerprint = fingerprint(raw["tool_arguments"], opts)
        else:
            event.tool_arguments_fingerprint = explicit("tool_arguments_fingerprint")

        event.tool_result_fingerprint = explicit("tool_result_fingerprint")
        event.tool_result_tokens = to_token_count(raw.get("tool_result_tokens"))
        if raw.get("tool_result") is not None:
            if not event.tool_result_fingerprint:
                event.tool_result_fingerprint = fingerprint(raw["tool_result"], opts)
            if event.tool_result_tokens is None:
                body = raw["tool_result"]
                event.tool_result_tokens = estimate_tokens(
                    body if isinstance(body, str) else json.dumps(body, sort_keys=True)
                )
                event.attributes["tool_result_tokens_estimated"] = True

        event.task_fingerprint = explicit("task_fingerprint")
        if raw.get("task_text") and not event.task_fingerprint:
            event.task_fingerprint = fingerprint_text(str(raw["task_text"]), opts)

        event.prompt_fingerprint = explicit("prompt_fingerprint")
        if raw.get("prompt_text") and not event.prompt_fingerprint:
            event.prompt_fingerprint = fingerprint_text(str(raw["prompt_text"]), opts)
        event.output_fingerprint = explicit("output_fingerprint")
        if raw.get("output_text") and not event.output_fingerprint:
            event.output_fingerprint = fingerprint_text(str(raw["output_text"]), opts)
        event.corpus_fingerprint = explicit("corpus_fingerprint")

        event.prompt_segments = self._segments(event, raw, notes)
        if event.prompt_segments and not event.prompt_fingerprint:
            event.prompt_fingerprint = fingerprint(
                [seg.fingerprint for seg in event.prompt_segments], opts
            )

        self._apply_documents(event, raw)
        consumed = raw.get("consumed_fingerprints")
        if isinstance(consumed, list) and consumed:
            event.consumed_fingerprints = [_retained(c) for c in consumed]

    def _segments(
        self, event: CanonicalEvent, raw: Mapping[str, Any], notes: list[str]
    ) -> list[PromptSegment] | None:
        opts = self._fp_opts
        segments: list[PromptSegment] = []
        raw_segments = raw.get("prompt_segments")
        if isinstance(raw_segments, list):
            for item in raw_segments:
                if not isinstance(item, Mapping):
                    continue
                kind = str(item.get("kind", "other"))
                if kind not in SEGMENT_KINDS:
                    kind = "other"
                tokens = to_token_count(item.get("tokens"))
                estimated = bool(item.get("tokens_estimated", False))
                if item.get("fingerprint"):
                    fp = _retained(item["fingerprint"])
                elif item.get("text") is not None:
                    text = str(item["text"])
                    fp = fingerprint_text(text, opts)
                    if tokens is None:
                        tokens, estimated = estimate_tokens(text), True
                else:
                    continue
                segments.append(PromptSegment(fp, kind, tokens, estimated))
        messages = raw.get("prompt_messages")
        if isinstance(messages, list) and not segments:
            for message in messages:
                if not isinstance(message, Mapping):
                    continue
                text = _message_text(message)
                role = str(message.get("role", "")).lower()
                kind = str(message.get("kind") or _ROLE_KIND.get(role, "other"))
                if kind not in SEGMENT_KINDS:
                    kind = "other"
                segments.append(
                    PromptSegment(fingerprint_text(text, opts), kind, estimate_tokens(text), True)
                )
        if not segments:
            return None
        self._scale_estimates(event, segments, notes)
        return segments

    @staticmethod
    def _scale_estimates(
        event: CanonicalEvent, segments: list[PromptSegment], notes: list[str]
    ) -> None:
        """Scale text-length estimates so segment tokens sum to the reported input total."""
        if event.input_tokens is None:
            return
        estimated_total = sum(s.tokens or 0 for s in segments if s.tokens_estimated)
        fixed_total = sum(s.tokens or 0 for s in segments if not s.tokens_estimated)
        if estimated_total <= 0 or fixed_total >= event.input_tokens:
            return
        factor = (event.input_tokens - fixed_total) / estimated_total
        for index, seg in enumerate(segments):
            if seg.tokens_estimated and seg.tokens:
                segments[index] = PromptSegment(
                    seg.fingerprint, seg.kind, max(1, round(seg.tokens * factor)), True
                )
        notes.append("prompt segment tokens estimated from text length and scaled to reported input")

    def _apply_documents(self, event: CanonicalEvent, raw: Mapping[str, Any]) -> None:
        opts = self._fp_opts
        docs = raw.get("documents")
        ids = raw.get("document_ids")
        fps = raw.get("document_fingerprints")
        if isinstance(docs, list):
            ids, fps, token_total, all_have_tokens = [], [], 0, True
            for doc in docs:
                if not isinstance(doc, Mapping):
                    continue
                if doc.get("id") is not None:
                    ids.append(doc["id"])
                fp = doc.get("fingerprint") or doc.get("content_hash")
                if fp is None and doc.get("content") is not None:
                    fp = fingerprint_text(str(doc["content"]), opts)
                if fp is not None:
                    fps.append(fp)
                tokens = to_token_count(doc.get("tokens"))
                if tokens is None:
                    all_have_tokens = False
                else:
                    token_total += tokens
            if event.tool_result_tokens is None and all_have_tokens and docs:
                event.tool_result_tokens = token_total
        if isinstance(ids, list) and ids:
            event.document_ids = [_retained(i) for i in ids]
        if isinstance(fps, list) and fps:
            event.document_fingerprints = [_retained(f) for f in fps]
        if event.tool_result_fingerprint is None and event.document_fingerprints:
            event.tool_result_fingerprint = fingerprint(sorted(event.document_fingerprints), opts)

    def _apply_status_and_error(self, event: CanonicalEvent, raw: Mapping[str, Any]) -> None:
        err = raw.get("error")
        error_type = _text(raw.get("error_type"))
        message = _text(raw.get("error_message"))
        if isinstance(err, Mapping):
            error_type = error_type or _text(err.get("type"))
            message = message or _text(err.get("message"))
        elif isinstance(err, str) and err.strip():
            message = message or err.strip()
        if error_type:
            # Reports show the type, and some exporters put free text in it.
            error_type = redact_text(error_type, self._redact)
        event.error_type = error_type
        event.error_signature = _text(raw.get("error_signature")) or make_error_signature(
            error_type, message, self.config.salt
        )
        raw_status = (_text(raw.get("status")) or "").lower()
        status = _STATUS_MAP.get(raw_status, "unknown" if raw_status else "")
        if not status:
            status = "error" if (error_type or message or err) else "unknown"
        event.status = status

    def _apply_state(self, event: CanonicalEvent, raw: Mapping[str, Any]) -> None:
        opts = self._fp_opts
        explicit = _text(raw.get("state_fingerprint"))
        state = raw.get("task_state")
        if isinstance(state, Mapping):
            event.state_fingerprint = explicit or fingerprint(state, opts)
        elif isinstance(state, str) and state.strip():
            event.task_state = _text(state)
            event.state_fingerprint = explicit or fingerprint_text(state, opts)
        else:
            event.state_fingerprint = explicit
        completion = (_text(raw.get("task_completion_status")) or "").lower() or None
        if completion is not None and completion not in COMPLETION_STATUSES:
            completion = None
        event.task_completion_status = completion

    def _apply_attributes(self, event: CanonicalEvent, raw: Mapping[str, Any]) -> None:
        attrs = raw.get("attributes")
        if not isinstance(attrs, Mapping):
            return
        kept = 0
        for key, value in attrs.items():
            if kept >= self.config.max_attributes:
                break
            if isinstance(value, (str, int, float, bool)):
                cleaned = redact_value(value, self._redact)
                if isinstance(cleaned, str):
                    cleaned = _retained(cleaned)[: self.config.max_attribute_chars]
                event.attributes[_retained(key)] = cleaned
                kept += 1
