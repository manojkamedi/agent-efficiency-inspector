from __future__ import annotations

import json
from datetime import timezone

import pytest

from manoj_agent_efficiency_inspector.normalization import (
    NormalizationError,
    Normalizer,
    fingerprint,
    fingerprint_text,
    is_transient_error,
    make_error_signature,
    normalize_usage,
    parse_timestamp,
    redact_text,
)
from manoj_agent_efficiency_inspector.normalization.fingerprint import FingerprintOptions
from manoj_agent_efficiency_inspector.schema import EventType


# ---- timestamps ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "value",
    [
        "2026-01-15T10:00:00Z",
        "2026-01-15T10:00:00+00:00",
        "2026-01-15T11:00:00+01:00",
        "2026-01-15T10:00:00.000000000Z",
        1768471200,
        1768471200000,
        1768471200000000,
        1768471200000000000,
        "1768471200000000000",
        1768471200.0,
    ],
)
def test_timestamp_forms_normalize_to_the_same_instant(value):
    parsed, assumed = parse_timestamp(value)
    assert parsed.isoformat() == "2026-01-15T10:00:00+00:00"
    assert parsed.tzinfo == timezone.utc
    assert assumed is False


def test_naive_timestamp_is_assumed_utc_and_flagged():
    parsed, assumed = parse_timestamp("2026-01-15T10:00:00")
    assert assumed is True
    assert parsed.tzinfo == timezone.utc


@pytest.mark.parametrize("bad", ["", "yesterday", None, True, [], {}])
def test_unparseable_timestamps_raise(bad):
    with pytest.raises(ValueError):
        parse_timestamp(bad)


# ---- fingerprints ------------------------------------------------------------------------------
def test_fingerprint_ignores_key_order_whitespace_and_json_formatting():
    a = fingerprint({"query": "agent  retries", "top_k": 5})
    b = fingerprint({"top_k": 5, "query": "agent retries"})
    c = fingerprint('{ "top_k": 5,   "query": "agent retries" }')
    assert a == b == c


def test_fingerprint_ignores_volatile_keys_but_not_real_changes():
    assert fingerprint({"q": "x", "request_id": "1"}) == fingerprint({"q": "x", "request_id": "2"})
    assert fingerprint({"q": "x"}) != fingerprint({"q": "y"})
    assert fingerprint([1, 2]) != fingerprint([2, 1])


def test_fingerprint_case_sensitivity_is_configurable():
    assert fingerprint("Foo") != fingerprint("foo")
    options = FingerprintOptions(case_insensitive=True)
    assert fingerprint("Foo", options) == fingerprint("foo", options)


def test_salt_changes_fingerprints():
    assert fingerprint("same", FingerprintOptions(salt="a")) != fingerprint("same", FingerprintOptions(salt="b"))
    assert fingerprint_text("hello world") == fingerprint_text("hello   world")


# ---- usage ---------------------------------------------------------------------------------------
def test_openai_style_cached_tokens_are_a_subset_of_input():
    usage = normalize_usage("openai", {"input_tokens": 12000, "output_tokens": 300, "input_tokens_details": {"cached_tokens": 4000}, "output_tokens_details": {"reasoning_tokens": 120}})
    assert (usage.input_tokens, usage.cached_input_tokens, usage.output_tokens, usage.reasoning_tokens) == (12000, 4000, 300, 120)


def test_anthropic_style_input_excludes_cache_so_total_is_the_sum():
    usage = normalize_usage("anthropic", {"input_tokens": 50, "cache_read_input_tokens": 100000, "cache_creation_input_tokens": 200, "output_tokens": 10})
    assert usage.input_tokens == 100250
    assert usage.cached_input_tokens == 100000
    assert usage.cache_write_input_tokens == 200


def test_anthropic_detected_from_keys_without_provider():
    usage = normalize_usage(None, {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5})
    assert usage.input_tokens == 100


def test_missing_usage_is_none_and_zero_is_zero():
    unknown = normalize_usage("openai", {})
    assert (unknown.input_tokens, unknown.output_tokens) == (None, None)
    zero = normalize_usage("openai", {"input_tokens": 0, "output_tokens": 0})
    assert (zero.input_tokens, zero.output_tokens) == (0, 0)


def test_cached_greater_than_input_is_flagged_not_silently_fixed():
    usage = normalize_usage("openai", {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 50}})
    assert usage.input_tokens == 10 and usage.cached_input_tokens == 50
    assert any("exceeds" in n for n in usage.notes)


# ---- errors --------------------------------------------------------------------------------------
def test_error_signature_is_stable_across_volatile_details():
    a = make_error_signature("ToolError", "record 8841 locked at /srv/app/x.py for user 'alice' since 2026-01-15T10:00:00Z")
    b = make_error_signature("ToolError", "record 9902 locked at /srv/app/y.py for user 'bob' since 2026-02-01T08:30:00Z")
    assert a == b
    assert a != make_error_signature("ToolError", "record not found")
    assert a != make_error_signature("OtherError", "record 8841 locked at /srv/app/x.py for user 'alice' since 2026-01-15T10:00:00Z")


def test_error_signature_never_contains_the_message():
    sig = make_error_signature("AuthError", "bad key sk-ABCDEFGHIJKLMNOPQRSTUV1234")
    assert "sk-" not in (sig or "")


@pytest.mark.parametrize("kind", ["TimeoutError", "RateLimitError", "http_503", "ServiceUnavailable", "APIConnectionError", "overloaded_error"])
def test_transient_errors(kind):
    assert is_transient_error(kind)


@pytest.mark.parametrize("kind", ["ValidationError", "http_400", "PermissionDenied", "SchemaValidationError", None])
def test_permanent_errors(kind):
    assert not is_transient_error(kind)


def test_redaction_removes_secrets():
    text = "key sk-ant-ABCDEFGHIJKLMNOPQRSTUVWX and token=abcd1234efgh and Bearer abcdefghijklmnopqrstuvwxyz0123"
    cleaned = redact_text(text)
    assert "ABCDEFGH" not in cleaned and "abcd1234efgh" not in cleaned and "abcdefghijklmnop" not in cleaned
    assert "[REDACTED]" in cleaned


# ---- normalizer ------------------------------------------------------------------------------------
def base_event(**extra):
    return {"trace_id": "t1", "span_id": "s1", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z", **extra}


def test_event_type_aliases_and_model_normalization():
    result = Normalizer().normalize(base_event(event_type="generation", model_name="OpenAI/GPT-X"))
    assert result.event.event_type is EventType.LLM_CALL
    assert (result.event.model_provider, result.event.model_name) == ("openai", "gpt-x")


def test_unknown_usage_stays_none():
    event = Normalizer().normalize(base_event()).event
    assert event.input_tokens is None and event.output_tokens is None
    zero = Normalizer().normalize(base_event(input_tokens=0, output_tokens=0)).event
    assert (zero.input_tokens, zero.output_tokens) == (0, 0)


def test_usage_object_and_explicit_fields_combine():
    event = Normalizer().normalize(base_event(model_provider="anthropic", usage={"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5})).event
    assert (event.input_tokens, event.cached_input_tokens, event.output_tokens) == (100, 90, 5)


def test_raw_content_is_fingerprinted_then_discarded():
    secret = "customer SSN 123-45-6789"
    raw = base_event(event_type="tool_call", tool_name="lookup", tool_arguments={"q": secret}, tool_result={"found": secret}, prompt_text=secret, output_text=secret, task_text=secret)
    event = Normalizer().normalize(raw).event
    dumped = json.dumps(event.to_dict())
    assert "123-45-6789" not in dumped
    assert event.tool_arguments_fingerprint and event.tool_result_fingerprint and event.prompt_fingerprint and event.output_fingerprint and event.task_fingerprint


def test_prompt_messages_become_scaled_segments():
    messages = [{"role": "system", "content": "a" * 400}, {"role": "tool", "content": "b" * 1200}]
    event = Normalizer().normalize(base_event(input_tokens=1000, prompt_messages=messages)).event
    assert [s.kind for s in event.prompt_segments] == ["system", "tool_result"]
    assert all(s.tokens_estimated for s in event.prompt_segments)
    assert abs(sum(s.tokens for s in event.prompt_segments) - 1000) <= 2


def test_documents_become_ids_fingerprints_and_a_result_fingerprint():
    docs = [{"id": "d1", "content": "alpha", "tokens": 100}, {"id": "d2", "content": "beta", "tokens": 50}]
    event = Normalizer().normalize(base_event(event_type="retrieval", documents=docs)).event
    assert event.document_ids == ["d1", "d2"] and len(event.document_fingerprints) == 2
    assert event.tool_result_tokens == 150
    reordered = Normalizer().normalize(base_event(event_type="retrieval", documents=list(reversed(docs)))).event
    assert reordered.tool_result_fingerprint == event.tool_result_fingerprint


def test_error_infers_status_and_signature():
    event = Normalizer().normalize(base_event(error={"type": "ToolError", "message": "record 55 locked"})).event
    assert event.status == "error" and event.error_type == "ToolError" and event.error_signature.startswith("ToolError:")


def test_task_state_label_and_object():
    label = Normalizer().normalize(base_event(task_state="researching")).event
    assert label.task_state == "researching" and label.state_fingerprint
    obj = Normalizer().normalize(base_event(task_state={"step": 2, "docs": ["a"]})).event
    assert obj.task_state is None and obj.state_fingerprint


def test_missing_identity_or_timestamp_is_rejected():
    for drop in ("trace_id", "span_id", "event_type", "timestamp"):
        raw = base_event()
        del raw[drop]
        with pytest.raises(NormalizationError):
            Normalizer().normalize(raw)


def test_unknown_fields_and_bad_values_are_noted_not_fatal():
    result = Normalizer().normalize(base_event(mystery="x", execution_attempt=0, retry_layer="sideways", input_tokens=-5))
    assert result.event.execution_attempt is None and result.event.retry_layer is None and result.event.input_tokens is None
    notes = " ".join(result.notes)
    assert "mystery" in notes and "execution_attempt" in notes and "retry_layer" in notes and "input_tokens" in notes


def test_attributes_keep_only_redacted_scalars():
    event = Normalizer().normalize(base_event(attributes={"note": "token=supersecretvalue1", "nested": {"a": 1}, "n": 3})).event
    assert event.attributes == {"note": "[REDACTED]", "n": 3}
