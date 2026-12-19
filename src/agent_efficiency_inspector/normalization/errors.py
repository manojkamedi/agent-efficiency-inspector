"""Error signatures and transient-error classification."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from .redaction import redact_text

_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_HEX = re.compile(r"\b(?:0x)?[0-9a-f]{12,}\b", re.I)
_ISO_TS = re.compile(r"\b\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:z|[+-]\d{2}:?\d{2})?\b", re.I)
_PATH = re.compile(r"(?:[A-Za-z]:\\|/)[\w.\-\\/]+")
_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_QUOTED = re.compile(r"(['\"`]).{0,200}?\1")

_TRANSIENT_MARKERS = (
    "timeout",
    "timed_out",
    "timedout",
    "ratelimit",
    "rate_limit",
    "rate-limit",
    "toomanyrequests",
    "overloaded",
    "unavailable",
    "connection",
    "connecterror",
    "temporar",
    "throttl",
    "serviceunavailable",
    "gateway",
)
_TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504, 529}


def normalize_error_message(message: str) -> str:
    """Strip volatile detail so repeated occurrences of one failure hash identically."""
    text = redact_text(message).lower()
    text = _UUID.sub("<id>", text)
    text = _ISO_TS.sub("<ts>", text)
    text = _HEX.sub("<hex>", text)
    text = _QUOTED.sub("<str>", text)
    text = _PATH.sub("<path>", text)
    text = _NUMBER.sub("<n>", text)
    return " ".join(text.split())


def make_error_signature(error_type: str | None, message: str | None, salt: str = "") -> str | None:
    """Build ``<ErrorType>:<hash>``. Returns None when there is nothing to sign."""
    kind = (error_type or "").strip()
    text = (message or "").strip()
    if not text:
        return kind or None
    digest = hashlib.sha256((salt + normalize_error_message(text)).encode("utf-8")).hexdigest()
    return f"{kind or 'Error'}:{digest[:10]}"


def is_transient_error(error_type: str | None, attributes: Mapping[str, Any] | None = None) -> bool:
    """Heuristic: does this error type usually clear on its own (timeout, 429, 503, ...)?"""
    label = (error_type or "").lower().replace(" ", "")
    if any(marker in label for marker in _TRANSIENT_MARKERS):
        return True
    codes: list[Any] = []
    if attributes:
        codes.append(attributes.get("http_status_code"))
        codes.append(attributes.get("http.response.status_code"))
    match = re.search(r"(?<!\d)([45]\d\d)(?!\d)", label)
    if match:
        codes.append(int(match.group(1)))
    for code in codes:
        try:
            if int(code) in _TRANSIENT_STATUS:
                return True
        except (TypeError, ValueError):
            continue
    return False
