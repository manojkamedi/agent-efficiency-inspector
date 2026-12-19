"""JSON Schema validation for events, findings, reports and configuration."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import cache, lru_cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

SCHEMA_FILES = {
    "event": "event.schema.json",
    "finding": "finding.schema.json",
    "report": "report.schema.json",
    "config": "config.schema.json",
}


@cache
def load_schema(name: str) -> dict[str, Any]:
    """Load one bundled schema by short name (event, finding, report, config)."""
    filename = SCHEMA_FILES[name]
    text = (resources.files(__package__) / "data" / filename).read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


@lru_cache(maxsize=1)
def _registry() -> Registry[Any]:
    resources_list = [
        (schema["$id"], Resource.from_contents(schema, default_specification=DRAFT202012))
        for schema in (load_schema(n) for n in SCHEMA_FILES)
    ]
    return Registry().with_resources(resources_list)


_ID_NULLABLE = ("parent_span_id", "session_id", "workflow_id", "operation_id")
_STR_NULLABLE = (
    "agent_name", "target_agent_name", "framework_name", "model_provider", "model_name", "purpose",
    "tool_name", "error_type", "error_signature", "status", "prompt_text", "output_text", "task_text",
    "error_message",
)
_TOKEN_FIELDS = (
    "tool_result_tokens", "input_tokens", "output_tokens", "cached_input_tokens",
    "cache_write_input_tokens", "reasoning_tokens",
)
_FINGERPRINTS = (
    "tool_arguments_fingerprint", "tool_result_fingerprint", "task_fingerprint", "prompt_fingerprint",
    "output_fingerprint", "state_fingerprint", "corpus_fingerprint",
)
_FINGERPRINT_LISTS = ("document_ids", "document_fingerprints", "consumed_fingerprints")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class EventValidator:
    """Event validation with a fast path.

    ``jsonschema`` is the source of truth, but walking the schema costs several hundred
    microseconds per event, which dominates ingestion of large exports. A structural check
    (derived from the same schema's enums) accepts the common, clearly valid case in a few
    microseconds. Anything it does not accept is re-validated by the full schema, so error
    messages are unchanged. The check is conservative by construction: a test fuzzes it against
    the full schema to confirm it never accepts what the schema rejects.
    """

    def __init__(self) -> None:
        import re

        schema = load_schema("event")
        props = schema["properties"]
        self._event_types = frozenset(props["event_type"]["enum"])
        self._layers = frozenset(v for v in props["retry_layer"]["enum"] if v)
        self._completion = frozenset(v for v in props["task_completion_status"]["enum"] if v)
        self._kinds = frozenset(schema["$defs"]["segment"]["properties"]["kind"]["enum"])
        self._version = re.compile(props["schema_version"]["pattern"])
        self._full = SchemaValidator("event")

    def quick_check(self, raw: Mapping[str, Any]) -> bool:
        get = raw.get
        for key in ("trace_id", "span_id"):
            value = get(key)
            if not ((isinstance(value, str) and value) or _is_int(value)):
                return False
        if not (isinstance(get("event_type"), str) and get("event_type") in self._event_types):
            return False
        if not _is_number(get("timestamp")) and not isinstance(get("timestamp"), str):
            return False
        end = get("end_timestamp")
        if end is not None and not _is_number(end) and not isinstance(end, str):
            return False
        version = get("schema_version")
        if version is not None and not (isinstance(version, str) and self._version.search(version)):
            return False
        for key in _ID_NULLABLE:
            value = get(key)
            if value is not None and not isinstance(value, str) and not _is_int(value):
                return False
        for key in _STR_NULLABLE:
            value = get(key)
            if value is not None and not isinstance(value, str):
                return False
        for key in _TOKEN_FIELDS:
            value = get(key)
            if value is not None and not (_is_int(value) and value >= 0):
                return False
        for key in _FINGERPRINTS:
            value = get(key)
            if value is not None and not (isinstance(value, str) and value):
                return False
        for key in _FINGERPRINT_LISTS:
            value = get(key)
            if value is not None and not (
                isinstance(value, list) and all(isinstance(v, str) and v for v in value)
            ):
                return False
        attempt = get("execution_attempt")
        if attempt is not None and not (_is_int(attempt) and attempt >= 1):
            return False
        depth = get("execution_depth")
        if depth is not None and not (_is_int(depth) and depth >= 0):
            return False
        layer = get("retry_layer")
        if layer is not None and not (isinstance(layer, str) and layer in self._layers):
            return False
        completion = get("task_completion_status")
        if completion is not None and not (isinstance(completion, str) and completion in self._completion):
            return False
        for key in ("attributes", "usage"):
            value = get(key)
            if value is not None and not isinstance(value, dict):
                return False
        state = get("task_state")
        if state is not None and not isinstance(state, (str, dict)):
            return False
        error = get("error")
        if error is not None and not isinstance(error, (str, dict)):
            return False
        for key in ("documents", "prompt_messages"):
            value = get(key)
            if value is not None and not isinstance(value, list):
                return False
        segments = get("prompt_segments")
        if segments is not None:
            if not isinstance(segments, list):
                return False
            for seg in segments:
                if not isinstance(seg, dict) or ("fingerprint" not in seg and "text" not in seg):
                    return False
                if "fingerprint" in seg and not (isinstance(seg["fingerprint"], str) and seg["fingerprint"]):
                    return False
                if "text" in seg and not isinstance(seg["text"], str):
                    return False
                if "kind" in seg and not (isinstance(seg["kind"], str) and seg["kind"] in self._kinds):
                    return False
                tokens = seg.get("tokens")
                if tokens is not None and not (_is_int(tokens) and tokens >= 0):
                    return False
                if "tokens_estimated" in seg and not isinstance(seg["tokens_estimated"], bool):
                    return False
        return True

    def errors(self, raw: Mapping[str, Any]) -> list[str]:
        if self.quick_check(raw):
            return []
        return self._full.errors(dict(raw))

    def problem(self, raw: Mapping[str, Any]) -> str | None:
        """The first error without the offending value, which may be raw content. Safe to report."""
        return None if self.quick_check(raw) else self._full.problem(dict(raw))

    def full_errors(self, raw: Mapping[str, Any]) -> list[str]:
        return self._full.errors(dict(raw))


class SchemaValidator:
    """Thin wrapper that returns readable error strings instead of raising."""

    def __init__(self, name: str) -> None:
        schema = load_schema(name)
        Draft202012Validator.check_schema(schema)
        self._validator = Draft202012Validator(schema, registry=_registry())
        self.name = name

    def errors(self, instance: Mapping[str, Any] | list[Any]) -> list[str]:
        out: list[str] = []
        for err in sorted(self._validator.iter_errors(instance), key=lambda e: list(map(str, e.path))):
            location = "/".join(str(p) for p in err.path) or "<root>"
            out.append(f"{location}: {err.message}")
        return out

    def problem(self, instance: Mapping[str, Any] | list[Any]) -> str | None:
        """Where the first error is and which rule it breaks, without quoting the instance."""
        err = min(self._validator.iter_errors(instance), key=lambda e: list(map(str, e.path)), default=None)
        if err is None:
            return None
        location = "/".join(str(p) for p in err.path) or "<root>"
        if err.validator == "required" and isinstance(err.instance, Mapping):
            return f"{location}: missing {', '.join(k for k in err.validator_value if k not in err.instance)}"
        if err.validator == "type":
            allowed = err.validator_value if isinstance(err.validator_value, list) else [err.validator_value]
            return f"{location}: expected {' or '.join(allowed)}"
        return f"{location}: value not allowed by '{err.validator}'"

    def is_valid(self, instance: Mapping[str, Any] | list[Any]) -> bool:
        return self._validator.is_valid(instance)
