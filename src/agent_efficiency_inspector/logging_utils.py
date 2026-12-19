"""Structured logging for the library and CLI.

The library logs through the standard ``logging`` module under the
``agent_efficiency_inspector`` namespace and adds nothing to the root logger, so applications
that embed it keep control. The CLI calls :func:`configure_logging` (``--log-level``, ``--log-format``).
Structured fields travel in ``extra={"fields": {...}}`` and are emitted as JSON keys by the JSON
formatter. Log records never contain prompts, arguments or results: ids, counts and rule names only.
Ids come from the trace, so the JSON formatter escapes them for CI logs.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

NAMESPACE = "agent_efficiency_inspector"


class JsonFormatter(logging.Formatter):
    """One JSON object per record, with any ``extra={"fields": {...}}`` merged in."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        # A GitHub Actions runner reads "##[command]" anywhere in a line, on stderr too. The escape
        # parses back to "[". Inlined because importing the reporting package here would be circular.
        return json.dumps(payload, default=str).replace("##[", "##\\u005b")


def configure_logging(level: str = "WARNING", fmt: str = "text", stream: TextIO | None = None) -> logging.Logger:
    """Attach one stderr handler to the package logger. Safe to call more than once."""
    logger = logging.getLogger(NAMESPACE)
    for handler in list(logger.handlers):
        if getattr(handler, "_aei_handler", False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler._aei_handler = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if fmt == "json" else logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(getattr(logging, level.upper(), logging.WARNING))
    logger.propagate = False
    return logger


def event(logger: logging.Logger, level: int, message: str, **fields: Any) -> None:
    """Log ``message`` with structured ``fields``."""
    if logger.isEnabledFor(level):
        logger.log(level, message, extra={"fields": fields})
