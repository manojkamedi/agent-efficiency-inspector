"""Secret redaction for any free text that might reach a report.

Reports never include raw prompts or tool arguments. This module is a second line of
defense for the strings that do survive (error messages feeding signatures, attribute
values), and it is reusable for callers who log trace excerpts themselves.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

REDACTED = "[REDACTED]"

_DEFAULT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]{16,}=*"),
    re.compile(r"(?i)\b(?:api[_-]?key|secret|token|password|passwd|pwd)\b\s*[=:]\s*[^\s,;'\"]{4,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
)


def compile_patterns(extra: Iterable[str] = ()) -> tuple[re.Pattern[str], ...]:
    return _DEFAULT_PATTERNS + tuple(re.compile(p) for p in extra)


def redact_text(text: str, patterns: tuple[re.Pattern[str], ...] = _DEFAULT_PATTERNS) -> str:
    for pattern in patterns:
        text = pattern.sub(REDACTED, text)
    return text


def redact_value(value: Any, patterns: tuple[re.Pattern[str], ...] = _DEFAULT_PATTERNS) -> Any:
    """Redact every string inside a JSON-like structure."""
    if isinstance(value, str):
        return redact_text(value, patterns)
    if isinstance(value, dict):
        return {k: redact_value(v, patterns) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v, patterns) for v in value]
    return value
