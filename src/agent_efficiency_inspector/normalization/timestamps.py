"""Timestamp normalization to timezone-aware UTC datetimes."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

UTC = timezone.utc
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_FRACTION = re.compile(r"(\.\d{6})\d+")
_NUMERIC = re.compile(r"^-?\d+(\.\d+)?$")


def _from_epoch(value: int | float) -> datetime:
    """Interpret an epoch number as seconds, milliseconds, microseconds or nanoseconds."""
    magnitude = abs(value)
    if magnitude >= 1e17:
        micros = int(value) // 1000  # nanoseconds, truncated to microseconds
    elif magnitude >= 1e14:
        micros = int(value)
    elif magnitude >= 1e11:
        micros = int(round(value * 1000))
    else:
        micros = int(round(value * 1_000_000))
    return _EPOCH + timedelta(microseconds=micros)


def parse_timestamp(value: Any) -> tuple[datetime, bool]:
    """Return ``(utc_datetime, assumed_utc)``.

    ``assumed_utc`` is True when the input carried no timezone and UTC was assumed, so the
    caller can record a data-quality note. Raises ``ValueError`` for unparseable input.
    """
    if isinstance(value, bool):
        raise ValueError(f"not a timestamp: {value!r}")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC), True
        return value.astimezone(UTC), False
    if isinstance(value, (int, float)):
        return _from_epoch(value), False
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("empty timestamp")
        if _NUMERIC.match(text):
            return _from_epoch(float(text) if "." in text else int(text)), False
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        text = _FRACTION.sub(r"\1", text)
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"unparseable timestamp: {value!r}") from exc
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC), True
        return parsed.astimezone(UTC), False
    raise ValueError(f"unsupported timestamp type: {type(value).__name__}")
