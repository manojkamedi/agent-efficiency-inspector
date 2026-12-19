"""Transparent confidence scoring.

Every rule starts from a base confidence and adds or subtracts named factors. The factors
travel with the finding, so a reader can see exactly why a finding is rated the way it is.
"""

from __future__ import annotations

from typing import Any


class ConfidenceBuilder:
    def __init__(self, base: float, *, floor: float = 0.05, ceiling: float = 0.99) -> None:
        self.base = base
        self.floor = floor
        self.ceiling = ceiling
        self.factors: list[dict[str, Any]] = [{"factor": "base", "delta": round(base, 3), "note": "rule baseline"}]

    def add(self, factor: str, delta: float, note: str = "") -> ConfidenceBuilder:
        if delta != 0:
            self.factors.append({"factor": factor, "delta": round(delta, 3), "note": note})
        return self

    def add_if(self, condition: bool, factor: str, delta: float, note: str = "") -> ConfidenceBuilder:
        return self.add(factor, delta, note) if condition else self

    @property
    def value(self) -> float:
        raw = float(sum(float(f["delta"]) for f in self.factors))
        return max(self.floor, min(self.ceiling, raw))
