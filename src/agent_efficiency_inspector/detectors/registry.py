"""Rule registry. Rules are plain classes: add a new one by appending it here."""

from __future__ import annotations

from .base import Rule
from .cache_rules import CacheRebuilds
from .context_rules import ContextReplay
from .loop_rules import MultiAgentPingPong, RecursiveAgentExecution
from .output_rules import MissingTermination, StructuredOutputRetryLoops
from .planning_rules import SelfCorrectionCycling, UnproductivePlanning
from .retry_rules import BlindRetries, HiddenSdkRetries, RetryMultiplication
from .tool_rules import ToolCallCycling, ToolResultAmplification

_ORDER: tuple[type[Rule], ...] = (
    BlindRetries,
    RecursiveAgentExecution,
    ToolCallCycling,
    ContextReplay,
    SelfCorrectionCycling,
    MultiAgentPingPong,
    RetryMultiplication,
    StructuredOutputRetryLoops,
    UnproductivePlanning,
    MissingTermination,
    ToolResultAmplification,
    HiddenSdkRetries,
    CacheRebuilds,
)

RULES: dict[str, Rule] = {cls.rule_id: cls() for cls in _ORDER}


def list_rules() -> list[Rule]:
    return list(RULES.values())


def get_rule(rule_id: str) -> Rule:
    try:
        return RULES[rule_id.upper()]
    except KeyError as exc:
        raise KeyError(f"unknown rule '{rule_id}'. Known: {', '.join(RULES)}") from exc
