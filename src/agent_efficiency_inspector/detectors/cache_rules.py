"""AEI-013 prompt-cache rebuilds."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..schema.findings import Evidence, Finding, Remediation
from ..schema.models import CanonicalEvent
from ..scoring.confidence import ConfidenceBuilder
from .base import Rule, RuleResult
from .context import DetectionContext
from .helpers import seconds_between


@dataclass
class _Rebuild:
    call: CanonicalEvent
    tokens: int
    gap_seconds: float
    lifetime: float | None

    @property
    def expired(self) -> bool:
        return self.lifetime is not None and self.gap_seconds > self.lifetime


def _cached_prefix(call: CanonicalEvent) -> int:
    """Tokens that the next call could read from the cache."""
    return (call.cached_input_tokens or 0) + (call.cache_write_input_tokens or 0)


def _duration(seconds: float) -> str:
    if seconds >= 5400:
        return f"{seconds / 3600:,.1f} h"
    return f"{seconds / 60:.0f} min" if seconds >= 90 else f"{seconds:.0f} s"


class CacheRebuilds(Rule):
    rule_id = "AEI-013"
    name = "Cache rebuilds"
    severity = "low"
    description = (
        "A large conversation that was in the prompt cache is sent again after the cache has gone, so the provider "
        "processes it at the full or cache-write price instead of the much lower cached price. The usual cause is a "
        "pause longer than the cache lifetime."
    )
    detection_logic = (
        "Within one agent run, compare each LLM call with the one before it. Flag the call when the earlier one had at "
        "least min_context_tokens of input, the conversation did not shrink below min_context_kept of that, and at "
        "least min_recached_ratio of it was cached then but not read from the cache now. A change of model, a "
        "compaction, overlapping calls and the framework's own background runs are skipped. The cause is given as a pause only when the gap is longer than "
        "the cache lifetime the trace records; otherwise it is reported as unknown."
    )
    required_telemetry = (
        "input_tokens and cached_input_tokens on LLM calls",
        "cache_write_input_tokens (optional: confirms that the conversation was cached again)",
        "cache_ttl_seconds attribute on LLM calls (optional: tells an expired cache from other causes)",
    )
    defaults: dict[str, Any] = {"min_context_tokens": 20000, "min_recached_ratio": 0.5, "min_context_kept": 0.9}
    confidence_model = (
        "Base 0.60. Plus 0.20 when every flagged call reports writing the conversation to the cache again, 0.15 when "
        "every gap was longer than the recorded cache lifetime."
    )
    false_positive_notes = (
        "A pause is often unavoidable: you went to lunch. The finding shows what it cost, not that it was a mistake.",
        "Changing the system prompt, the tool list or earlier messages also empties the cache, and may be worth it.",
        "On a flat-rate plan the tokens count toward usage limits, not toward a bill.",
    )
    remediation_summary = "Compact or finish a long conversation before a long break, and start a new one for new work."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        runs: dict[str, list[CanonicalEvent]] = defaultdict(list)
        # Nobody can change how the framework's own helpers use the cache.
        helpers = {ctx.graph.run_scope(e) for e in ctx.events if e.attributes.get("background_run")}
        for call in ctx.llm_calls:
            scope = ctx.graph.run_scope(call)
            if scope not in helpers:
                runs[scope].append(call)
        follow_ups = [pair for calls in runs.values() for pair in zip(calls, calls[1:], strict=False)]
        large = [(a, b) for a, b in follow_ups if (a.input_tokens or 0) >= cfg["min_context_tokens"]]
        if not large:
            return result.nothing_to_judge(f"no follow-up call on a conversation of {cfg['min_context_tokens']:,} tokens or more")
        if not any(a.cached_input_tokens is not None or a.cache_write_input_tokens is not None for a, _ in large):
            return result.nothing_to_judge("cache use is not recorded", missing="cached_input_tokens on LLM calls")
        for scope, calls in runs.items():
            rebuilds = self._rebuilds(cfg, calls)
            if rebuilds:
                result.findings.append(self._finding(ctx, cfg, scope, rebuilds))
        return result

    @staticmethod
    def _rebuilds(cfg: dict[str, Any], calls: list[CanonicalEvent]) -> list[_Rebuild]:
        out: list[_Rebuild] = []
        lifetime: float | None = None
        for before, call in zip(calls, calls[1:], strict=False):
            recorded = before.attributes.get("cache_ttl_seconds")
            if isinstance(recorded, (int, float)) and recorded > 0:
                lifetime = float(recorded)
            context = before.input_tokens or 0
            if (
                context < cfg["min_context_tokens"]
                or call.input_tokens is None
                or call.cached_input_tokens is None
                or call.input_tokens < cfg["min_context_kept"] * context
                or call.model_name != before.model_name
                or call.attributes.get("context_compacted")
                or call.timestamp < before.end_or_start
            ):
                continue
            lost = _cached_prefix(before) - call.cached_input_tokens
            if lost >= cfg["min_recached_ratio"] * context:
                out.append(_Rebuild(call, lost, seconds_between(before, call), lifetime))
        return out

    def _finding(self, ctx: DetectionContext, cfg: dict[str, Any], scope: str, rebuilds: list[_Rebuild]) -> Finding:
        agent = ctx.agent_of(rebuilds[0].call) or "the agent"
        tokens = sum(r.tokens for r in rebuilds)
        expired = [r for r in rebuilds if r.expired]
        unknown = [r for r in rebuilds if not r.expired]
        times = f"{len(rebuilds)} time{'s' if len(rebuilds) != 1 else ''}"
        conf = ConfidenceBuilder(0.60)
        written = all((r.call.cache_write_input_tokens or 0) >= 0.9 * r.tokens for r in rebuilds)
        conf.add_if(written, "written_again", 0.20, "every flagged call wrote the conversation to the cache again")
        conf.add_if(not unknown, "lifetime_passed", 0.15, "every gap was longer than the recorded cache lifetime")
        evidence = [
            Evidence("rebuilds", f"{tokens:,} tokens that were cached one call earlier were processed again", [r.call.span_id for r in rebuilds]),
        ]
        if expired:
            longest = max(expired, key=lambda r: r.gap_seconds)
            evidence.append(
                Evidence(
                    "pause",
                    f"{len(expired)} of {len(rebuilds)} came after a gap longer than the cache lifetime; the longest "
                    f"gap was {_duration(longest.gap_seconds)}, the lifetime {_duration(longest.lifetime or 0)}",
                    [r.call.span_id for r in expired],
                )
            )
        if unknown:
            evidence.append(
                Evidence("cause_unknown", f"{len(unknown)} of {len(rebuilds)} have no cause the trace can show", [r.call.span_id for r in unknown])
            )
        if not unknown:
            cause = "The conversation sat idle for longer than the provider keeps it in the cache, so the next call had to process all of it again."
        elif expired:
            cause = "Most likely pauses longer than the cache lifetime for some calls. For the others the trace does not show why the cache was lost."
        else:
            cause = (
                "The trace does not show why the cache was lost. Common reasons are a pause of unknown effect, or a change "
                "to the system prompt, the tool list or earlier messages."
            )
        return self.finding(
            ctx,
            cfg,
            summary=f"'{agent}' had its cached conversation processed again {times} ({tokens:,} tokens)",
            confidence=conf,
            span_ids=[r.call.span_id for r in rebuilds],
            attempt_count=len(rebuilds),
            evidence=evidence,
            root_cause=cause,
            responsible=f"{agent}: session length and pauses" if expired else f"{agent}: prompt cache use",
            metrics={
                "agent": agent,
                "rebuilds": len(rebuilds),
                "recached_tokens": tokens,
                "after_cache_expired": len(expired),
                "cause_unknown": len(unknown),
                "longest_gap_seconds": round(max(r.gap_seconds for r in rebuilds), 1),
                "largest_conversation_tokens": max(r.call.input_tokens or 0 for r in rebuilds),
            },
            baseline=(
                "Not counted as avoidable tokens: they would have been sent anyway, at the lower cached price. The "
                "difference is in what they cost."
            ),
            key=scope,
        )

    def remediate(self, finding: Finding) -> list[Remediation]:
        return [
            Remediation(
                title="Do not carry a long conversation across a long break",
                description=(
                    "Before a break longer than the cache lifetime, finish the task or compact the conversation while it "
                    "is still cached (in Claude Code: /compact). Compacting after the break first pays for the rebuild. "
                    "For unrelated work, start a new session. If breaks are part of the job and you control the "
                    "API calls, ask for a longer cache lifetime, which costs more to write."
                ),
                expected_impact=(
                    f"Up to {finding.metrics.get('recached_tokens', 0):,} tokens billed at the cached price, or not sent, "
                    "instead of being processed again."
                ),
                validation_steps=[
                    "Compare cache-write tokens with cache-read tokens for a week before and after.",
                    "Check that the first call after a break is small, or reads most of its input from the cache.",
                ],
            )
        ]
