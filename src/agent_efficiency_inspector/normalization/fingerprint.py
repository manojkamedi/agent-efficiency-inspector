"""Deterministic, content-free fingerprints.

A fingerprint is the first ``digest_chars`` hex characters of a SHA-256 digest over a
canonical form of the value. Two inputs that differ only in key order, whitespace, JSON
formatting or volatile identifiers (request ids, timestamps) get the same fingerprint.

Fingerprints are one-way, but low-entropy inputs (short queries, small enums) can be
guessed by hashing candidates. Set ``salt`` to make fingerprints unguessable without it.
"""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from dataclasses import dataclass, field
from typing import Any

DEFAULT_VOLATILE_KEYS = frozenset(
    {
        "timestamp",
        "request_id",
        "requestid",
        "req_id",
        "x-request-id",
        "trace_id",
        "span_id",
        "nonce",
        "idempotency_key",
        "created_at",
        "updated_at",
    }
)


@dataclass(frozen=True)
class FingerprintOptions:
    salt: str = ""
    volatile_keys: frozenset[str] = field(default_factory=lambda: DEFAULT_VOLATILE_KEYS)
    case_insensitive: bool = False
    digest_chars: int = 16


DEFAULT_OPTIONS = FingerprintOptions()


def _normalize_text(text: str, opts: FingerprintOptions) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = " ".join(text.split())
    return text.lower() if opts.case_insensitive else text


def canonicalize(value: Any, opts: FingerprintOptions = DEFAULT_OPTIONS) -> Any:
    """Reduce ``value`` to a canonical JSON-compatible structure."""
    if isinstance(value, dict):
        return {
            str(k): canonicalize(v, opts)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
            if str(k).lower() not in opts.volatile_keys
        }
    if isinstance(value, (list, tuple)):
        return [canonicalize(v, opts) for v in value]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped[:1] in ("{", "[") and stripped[-1:] in ("}", "]"):
            try:
                return canonicalize(json.loads(stripped), opts)
            except ValueError:
                pass
        return _normalize_text(value, opts)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value == int(value):
            return int(value)
        return round(value, 9)
    if isinstance(value, int):
        return value
    return _normalize_text(str(value), opts)


def fingerprint(value: Any, opts: FingerprintOptions = DEFAULT_OPTIONS) -> str:
    """Fingerprint any JSON-like value."""
    payload = json.dumps(canonicalize(value, opts), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256((opts.salt + payload).encode("utf-8")).hexdigest()
    return digest[: opts.digest_chars]


def fingerprint_text(text: str, opts: FingerprintOptions = DEFAULT_OPTIONS) -> str:
    """Fingerprint prose. Whitespace is collapsed but JSON structure is not parsed."""
    payload = _normalize_text(text, opts)
    digest = hashlib.sha256((opts.salt + payload).encode("utf-8")).hexdigest()
    return digest[: opts.digest_chars]


def estimate_tokens(text: str) -> int:
    """Rough token estimate (about four characters per token). Always flagged as estimated."""
    return max(1, math.ceil(len(text) / 4))
