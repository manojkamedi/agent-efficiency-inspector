"""Manoj Agent Efficiency Inspector.

Deterministic, framework-agnostic analysis of wasted tokens, retries and loops in AI agent
execution traces. No LLM is called to analyze a trace.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .analysis import Analyzer, TraceAnalysis, analyze_path, analyze_raw_events
from .config import Settings
from .schema import SCHEMA_VERSION, CanonicalEvent, Finding

__all__ = [
    "SCHEMA_VERSION",
    "Analyzer",
    "CanonicalEvent",
    "Finding",
    "Settings",
    "TraceAnalysis",
    "__version__",
    "analyze_path",
    "analyze_raw_events",
]
