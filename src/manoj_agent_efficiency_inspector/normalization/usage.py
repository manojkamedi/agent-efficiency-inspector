"""Provider-aware token usage normalization.

The canonical convention is: ``input_tokens`` is the TOTAL input, and cached and
cache-write tokens are subsets of it. Providers disagree about what their ``input``
number means, and getting this wrong double-counts (or drops) cached tokens:

* OpenAI-style (``prompt_tokens`` / ``input_tokens`` + ``*_details.cached_tokens``):
  the input number already includes cached tokens. Verified against the OpenAI prompt
  caching guide, 2026-11-09.
* Anthropic-style (``input_tokens`` + ``cache_read_input_tokens`` +
  ``cache_creation_input_tokens``): ``input_tokens`` EXCLUDES cache reads and writes, so
  the total is the sum of the three. Verified against the Anthropic prompt caching
  guide, 2026-11-09.
* OpenTelemetry GenAI conventions: ``gen_ai.usage.input_tokens`` SHOULD include cached
  tokens. Verified against the OTel GenAI client-inference page, 2026-11-09.

A missing key yields ``None`` (unknown). A present key with value 0 yields ``0``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass
class UsageNorm:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    notes: list[str] = field(default_factory=list)


def to_token_count(value: Any) -> int | None:
    """Coerce a reported count to a non-negative int, or None if absent/invalid."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value >= 0 and value == int(value) else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _first(mapping: Mapping[str, Any], *keys: str) -> int | None:
    for key in keys:
        if key in mapping:
            return to_token_count(mapping[key])
    return None


def _nested(mapping: Mapping[str, Any], parent_keys: tuple[str, ...], *keys: str) -> int | None:
    for parent in parent_keys:
        details = mapping.get(parent)
        if isinstance(details, Mapping):
            found = _first(details, *keys)
            if found is not None:
                return found
    return None


def is_anthropic_style(provider: str | None, usage: Mapping[str, Any]) -> bool:
    name = (provider or "").lower()
    if "anthropic" in name or "claude" in name:
        return True
    return "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage


def normalize_usage(provider: str | None, usage: Mapping[str, Any]) -> UsageNorm:
    """Convert a provider usage object to canonical token fields."""
    out = UsageNorm()
    output = _first(usage, "output_tokens", "completion_tokens")
    out.output_tokens = output
    out.reasoning_tokens = _nested(
        usage,
        ("output_tokens_details", "completion_tokens_details"),
        "reasoning_tokens",
    )
    if out.reasoning_tokens is None:
        out.reasoning_tokens = _first(usage, "reasoning_tokens")

    if is_anthropic_style(provider, usage):
        base = _first(usage, "input_tokens", "prompt_tokens")
        read = _first(usage, "cache_read_input_tokens")
        write = _first(usage, "cache_creation_input_tokens")
        if base is not None:
            out.input_tokens = base + (read or 0) + (write or 0)
            out.cached_input_tokens = read
            out.cache_write_input_tokens = write
            if read or write:
                out.notes.append(
                    "anthropic-style usage: input_tokens excludes cache reads and writes; "
                    "canonical input is the sum of all three"
                )
        else:
            out.cached_input_tokens = read
            out.cache_write_input_tokens = write
        return out

    out.input_tokens = _first(usage, "input_tokens", "prompt_tokens")
    out.cached_input_tokens = _nested(
        usage,
        ("input_tokens_details", "prompt_tokens_details"),
        "cached_tokens",
    )
    out.cache_write_input_tokens = _nested(
        usage,
        ("input_tokens_details", "prompt_tokens_details"),
        "cache_write_tokens",
    )
    if (
        out.input_tokens is not None
        and out.cached_input_tokens is not None
        and out.cached_input_tokens > out.input_tokens
    ):
        out.notes.append(
            "cached_input_tokens exceeds input_tokens; usage semantics may be exclusive, "
            "left unadjusted"
        )
    return out
