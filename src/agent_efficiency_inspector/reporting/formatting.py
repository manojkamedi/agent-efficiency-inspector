"""Small formatting helpers shared by the text and Markdown renderers."""

from __future__ import annotations

import json
import re
from typing import Any

SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]


def fmt_int(value: int | None) -> str:
    return "n/a" if value is None else f"{value:,}"


def fmt_output(tokens: dict[str, Any]) -> str:
    """Observed output tokens. "unknown" when no call reported any, because 0 would be wrong."""
    unknown = tokens["llm_requests"] and tokens["calls_missing_output_usage"] >= tokens["llm_requests"]
    return "unknown" if unknown else fmt_int(tokens["output_tokens"])


def coverage_lines(report: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    """What the rules could and could not judge, so that an empty report is not read as "no waste"."""
    coverage = report["rule_coverage"]

    def rules(state: str) -> list[dict[str, Any]]:
        return [c for c in coverage if c["state"] == state]

    def name(c: dict[str, Any]) -> str:
        return f"{c['rule_id']} {c['name']}"

    checked, quiet = rules("evaluated"), rules("not_applicable")
    blind, disabled = rules("insufficient_telemetry"), rules("disabled")
    lines = [
        ("Checked", ", ".join(name(c) for c in checked) or "none"),
        ("Did not come up", "; ".join(f"{name(c)} ({c['note'] or 'nothing to judge'})" for c in quiet)),
        ("Could not check", "; ".join(f"{name(c)} (needs {', '.join(c['missing_telemetry']) or c['note']})" for c in blind)),
        ("Disabled", ", ".join(name(c) for c in disabled)),
    ]
    return f"{len(checked)} of {len(coverage)} rules had something to check", [(k, v) for k, v in lines if v]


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


# [^\S\n] is any whitespace except a newline. The runner trims Unicode spaces too, such as U+00A0,
# so matching only spaces and tabs would let a command through.
_CI_COMMAND = re.compile(r"(?m)^([^\S\n]*):(?=:)|##(?=\[)")


def neutralize_ci_commands(text: str) -> str:
    """Stop a name from a trace acting as a GitHub Actions command when ``text`` is printed.

    The runner reads ``::command::`` at the start of any line, even indented, and ``##[command]``
    anywhere. A space breaks both without hiding the text.
    """
    return _CI_COMMAND.sub(lambda m: "## " if m[1] is None else f"{m[1]}: ", text)


def join_lines(lines: list[str]) -> str:
    """Join report lines. Neutralizing comes last because wrapping can move a name to a line start."""
    return neutralize_ci_commands("\n".join(lines))


def escape_json_commands(text: str) -> str:
    """Break ``##[command]`` in serialized JSON without changing the data.

    The sequence can only occur inside a string, where ``\\u005b`` parses back to ``[``.
    ``::command::`` needs no handling: a line of JSON never starts with a colon.
    """
    return text.replace("##[", "##\\u005b")


def json_text(data: Any) -> str:
    """Indented JSON that is safe to print in a CI log."""
    return escape_json_commands(json.dumps(data, indent=2))
