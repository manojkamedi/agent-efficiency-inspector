"""Report builders and renderers (JSON, text, Markdown, HTML, SARIF, CI annotations)."""

from .builder import REPORT_SCHEMA_VERSION, build_batch_report, build_report
from .compare import compare_runs, render_compare_markdown, render_compare_text
from .formatting import json_text, neutralize_ci_commands
from .html import render_dashboard, render_html
from .markdown import render_batch_markdown, render_markdown
from .sarif import render_github_annotations, render_sarif
from .text import render_batch_text, render_text

__all__ = [
    "REPORT_SCHEMA_VERSION",
    "build_batch_report",
    "build_report",
    "compare_runs",
    "json_text",
    "neutralize_ci_commands",
    "render_batch_markdown",
    "render_batch_text",
    "render_compare_markdown",
    "render_compare_text",
    "render_dashboard",
    "render_github_annotations",
    "render_html",
    "render_markdown",
    "render_sarif",
    "render_text",
]
