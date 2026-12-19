"""Self-contained HTML report and dashboard (no network access, no external assets)."""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

from .formatting import escape_json_commands


def _template() -> str:
    return (resources.files(__package__) / "assets" / "dashboard.html").read_text(encoding="utf-8")


def _embed(data: dict[str, Any]) -> str:
    """JSON for a <script type="application/json"> block. '<' is escaped so data can never close the tag."""
    text = escape_json_commands(json.dumps(data, separators=(",", ":")))
    return text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_html(report: dict[str, Any]) -> str:
    """Single-trace report. Same renderer as the dashboard, with the trace selected."""
    return _template().replace("__REPORT_DATA__", _embed({"reports": [report], "generated_at": report["generated_at"], "tool": report["tool"]}))


def render_dashboard(reports: list[dict[str, Any]]) -> str:
    """Multi-trace dashboard: key figures, cost, anti-pattern counts, history, graph and timeline."""
    meta = reports[0] if reports else {"generated_at": "", "tool": {"name": "agent-efficiency-inspector", "version": ""}}
    return _template().replace(
        "__REPORT_DATA__", _embed({"reports": reports, "generated_at": meta["generated_at"], "tool": meta["tool"]})
    )
