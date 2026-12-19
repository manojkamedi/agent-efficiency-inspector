"""Prompt-segment replay statistics (needs prompt segment fingerprints and token counts)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from ..graph.execution_graph import ExecutionGraph
from ..schema.models import CanonicalEvent

# Segment kinds whose repetition is evidence of waste. Static prompt parts (system text,
# tool schemas, the user's own message) legitimately repeat on every call of a stateless API.
DEFAULT_REPLAY_KINDS = (
    "tool_result",
    "document",
    "retrieved_context",
    "agent_response",
    "assistant_output",
    "history",
)


@dataclass
class CallReplay:
    span_id: str
    agent: str | None
    input_tokens: int | None
    segment_tokens: int
    intra_duplicate_tokens: int
    cross_replay_tokens: int
    unknown_segment_tokens: int = 0
    scope: str = ""

    @property
    def repeated_tokens(self) -> int:
        return self.intra_duplicate_tokens + self.cross_replay_tokens

    @property
    def basis_tokens(self) -> int:
        return self.input_tokens if self.input_tokens is not None else self.segment_tokens


@dataclass
class ReplayStats:
    calls: list[CallReplay] = field(default_factory=list)
    llm_calls_total: int = 0
    calls_with_segments: int = 0

    @property
    def available(self) -> bool:
        return self.calls_with_segments > 0

    @property
    def coverage(self) -> float:
        return self.calls_with_segments / self.llm_calls_total if self.llm_calls_total else 0.0

    @property
    def repeated_tokens(self) -> int:
        return sum(c.repeated_tokens for c in self.calls)

    @property
    def intra_duplicate_tokens(self) -> int:
        return sum(c.intra_duplicate_tokens for c in self.calls)

    @property
    def basis_tokens(self) -> int:
        return sum(c.basis_tokens for c in self.calls)

    @property
    def ratio(self) -> float | None:
        """Token Replay Ratio over the calls that carry segment data."""
        return self.repeated_tokens / self.basis_tokens if self.basis_tokens else None


def compute_replay(
    graph: ExecutionGraph,
    llm_calls: list[CanonicalEvent],
    kinds: tuple[str, ...] | list[str] = DEFAULT_REPLAY_KINDS,
) -> ReplayStats:
    eligible = set(kinds)
    stats = ReplayStats(llm_calls_total=len(llm_calls))
    seen_by_scope: dict[str, set[str]] = {}
    for event in sorted(llm_calls, key=lambda e: (e.timestamp, e.seq)):
        if not event.prompt_segments:
            continue
        stats.calls_with_segments += 1
        agent = graph.agent_of(event)
        scope = graph.run_scope(event)
        seen = seen_by_scope.setdefault(scope, set())
        counts: Counter[str] = Counter()
        tokens_of: dict[str, int] = {}
        unknown = 0
        total_tokens = 0
        for seg in event.prompt_segments:
            if seg.tokens is None:
                unknown += 1
                continue
            total_tokens += seg.tokens
            if seg.kind in eligible:
                counts[seg.fingerprint] += 1
                tokens_of[seg.fingerprint] = seg.tokens
        intra = sum((n - 1) * tokens_of[fp] for fp, n in counts.items() if n > 1)
        cross = sum(tokens_of[fp] for fp in counts if fp in seen)
        seen.update(counts)
        stats.calls.append(
            CallReplay(event.span_id, agent, event.input_tokens, total_tokens, intra, cross, unknown, scope)
        )
    return stats
