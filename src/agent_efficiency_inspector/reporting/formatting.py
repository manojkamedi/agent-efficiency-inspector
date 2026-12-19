"""Small formatting helpers shared by the text and Markdown renderers."""

from __future__ import annotations

import re
from typing import Any

SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]


def fmt_int(value: int | None) -> str:
    return "n/a" if value is None else f"{value:,}"


def fmt_money(value: float | None, currency: str | None) -> str:
    if value is None:
        return "not calculated"
    digits = 6 if abs(value) < 1 else 4
    return f"{currency or ''} {value:,.{digits}f}".strip()


def fmt_pct(part: float | None, whole: float | None) -> str:
    if part is None or not whole:
        return "n/a"
    return f"{part / whole:.0%}"


def fmt_duration(ms: float | None) -> str:
    if ms is None:
        return "n/a"
    if ms < 1000:
        return f"{ms:.0f} ms"
    seconds = ms / 1000
    if seconds < 120:
        return f"{seconds:.1f} s"
    return f"{seconds / 60:.1f} min"


def fmt_metric(metric: dict[str, Any]) -> str:
    if not metric["available"]:
        return f"n/a ({metric.get('reason', 'unavailable')})"
    return f"{metric['value']:.3f}"


def severity_key(severity: str) -> int:
    return SEVERITY_ORDER.index(severity)


def status_label(status: str) -> str:
    return {"confirmed": "confirmed", "provisional": "PROVISIONAL", "insufficient_evidence": "insufficient evidence"}[status]


_CI_COMMAND = re.compile(r"(?m)^([ \t]*):(?=:)|##(?=\[)")


def join_lines(lines: list[str]) -> str:
    """Join report lines so that a name from a trace cannot act as a GitHub Actions command.

    The runner reads ``::command::`` at the start of any line, even indented, and ``##[command]``
    anywhere. A space breaks both without hiding the text.
    """
    return _CI_COMMAND.sub(lambda m: "## " if m[1] is None else f"{m[1]}: ", "\n".join(lines))
