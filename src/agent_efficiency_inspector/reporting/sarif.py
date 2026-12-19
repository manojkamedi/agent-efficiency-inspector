"""SARIF 2.1.0 and CI annotation output.

SARIF is optional integration for code-scanning UIs. Trace files have no source lines, so
each result points at the trace file as an artifact and carries span ids in its properties.
"""

from __future__ import annotations

from typing import Any

from ..detectors.registry import RULES

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
_LEVEL = {"info": "note", "low": "note", "medium": "warning", "high": "error", "critical": "error"}
_GITHUB_LEVEL = {"info": "notice", "low": "notice", "medium": "warning", "high": "error", "critical": "error"}


def _level(finding: dict[str, Any]) -> str:
    if finding["status"] == "insufficient_evidence":
        return "note"
    return _LEVEL[finding["severity"]]


def render_sarif(reports: list[dict[str, Any]], tool_version: str) -> dict[str, Any]:
    rules = [
        {
            "id": rule.rule_id,
            "name": rule.name.replace(" ", ""),
            "shortDescription": {"text": rule.name},
            "fullDescription": {"text": rule.description},
            "help": {"text": rule.remediation_summary},
            "defaultConfiguration": {"level": _LEVEL[rule.severity]},
        }
        for rule in RULES.values()
    ]
    results = []
    for report in reports:
        uri = (report.get("source") or {}).get("path") or report["execution_overview"]["trace_id"]
        for f in report["findings"]:
            results.append(
                {
                    "ruleId": f["rule_id"],
                    "level": _level(f),
                    "message": {"text": f"{f['summary']} (confidence {f['confidence']:.2f}, {f['status']})"},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": str(uri).replace("\\", "/")}}}],
                    "partialFingerprints": {"findingId": f["finding_id"]},
                    "properties": {
                        "trace_id": f["trace_id"],
                        "span_ids": f["span_ids"],
                        "status": f["status"],
                        "confidence": f["confidence"],
                        "severity": f["severity"],
                        "estimated_avoidable_tokens": sum(f["tokens"].get("estimated_avoidable", {}).values()) if f["tokens"] else 0,
                    },
                }
            )
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "agent-efficiency-inspector",
                        "version": tool_version,
                        "informationUri": "https://github.com/manojkamedi/agent-efficiency-inspector",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }


def _property(value: str) -> str:
    """Escape a workflow command property. An unescaped ``,`` or ``:`` would end the value early."""
    for char, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A"), (":", "%3A"), (",", "%2C")):
        value = value.replace(char, code)
    return value


def render_github_annotations(reports: list[dict[str, Any]]) -> str:
    """GitHub Actions workflow commands, one per actionable finding."""
    lines: list[str] = []
    for report in reports:
        path = (report.get("source") or {}).get("path") or ""
        for f in report["findings"]:
            if f["status"] == "insufficient_evidence":
                continue
            level = _GITHUB_LEVEL[f["severity"]]
            title = f"{f['rule_id']} {f['name']} ({f['severity']})"
            message = f"{f['summary']} Confidence {f['confidence']:.2f}, {f['status']}. Spans: {', '.join(f['span_ids'][:5])}"
            props = f"title={_property(title)}" + (f",file={_property(path)}" if path else "")
            lines.append(f"::{level} {props}::{message.replace('%', '%25').replace(chr(10), '%0A')}")
    return "\n".join(lines)
