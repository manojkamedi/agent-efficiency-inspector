"""Source-format adapters. Core detection never imports a framework."""

from __future__ import annotations

from typing import Any

from .base import Adapter, as_docs
from .canonical import CanonicalAdapter
from .claude_code import ClaudeCodeAdapter
from .openai_agents import OpenAIAgentsAdapter
from .otel import OtlpJsonAdapter

# Order matters: specific formats first, the permissive canonical adapter last.
ADAPTERS: tuple[Adapter, ...] = (
    OtlpJsonAdapter(),
    OpenAIAgentsAdapter(),
    ClaudeCodeAdapter(),
    CanonicalAdapter(),
)


def adapter_names() -> list[str]:
    return [a.name for a in ADAPTERS]


def get_adapter(name: str) -> Adapter:
    for adapter in ADAPTERS:
        if adapter.name == name:
            return adapter
    raise KeyError(f"unknown adapter '{name}'. Available: {', '.join(adapter_names())}")


def detect_adapter(doc: Any) -> Adapter | None:
    for adapter in ADAPTERS:
        if adapter.can_handle(doc):
            return adapter
    return None


__all__ = [
    "ADAPTERS",
    "Adapter",
    "CanonicalAdapter",
    "ClaudeCodeAdapter",
    "OpenAIAgentsAdapter",
    "OtlpJsonAdapter",
    "adapter_names",
    "as_docs",
    "detect_adapter",
    "get_adapter",
]
