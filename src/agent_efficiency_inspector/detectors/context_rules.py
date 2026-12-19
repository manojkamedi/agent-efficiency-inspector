"""AEI-004 context replay."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..schema.findings import AvoidableSpan, Evidence, Finding, Remediation
from ..scoring.confidence import ConfidenceBuilder
from ..scoring.replay import CallReplay
from .base import COVERAGE_INSUFFICIENT, COVERAGE_NOT_APPLICABLE, Rule, RuleResult
from .context import DetectionContext


class ContextReplay(Rule):
    rule_id = "AEI-004"
    name = "Context replay"
    severity = "medium"
    description = (
        "The same documents, tool results or agent replies are carried into later prompts again and again, "
        "either duplicated inside one prompt or replayed across calls while the task makes no progress."
    )
    detection_logic = (
        "Needs prompt segment fingerprints. Only replay-eligible kinds count (documents, tool results, agent "
        "replies, earlier model output); static parts such as the system prompt and tool schemas repeat "
        "legitimately. Everything is scoped to one agent run, because separate invocations do not share a "
        "context window. A call is flagged when duplicate segments inside one prompt reach min_intra_ratio of "
        "its input. A run is flagged when at least min_flagged_calls of its calls are flagged. Replay across "
        "calls (Token Replay Ratio) is flagged only for runs with cross_min_calls or more calls, replay ratio "
        "of cross_ratio or more, context growth of cross_min_growth or more, and Progress Efficiency at or below "
        "cross_pe_max. Without segments, a Context Growth Ratio of cgr_threshold or more yields an "
        "insufficient-evidence finding."
    )
    required_telemetry = (
        "prompt_segments (fingerprint, kind, tokens) on LLM calls",
        "input_tokens on LLM calls",
        "state or result fingerprints (for the cross-call check)",
    )
    defaults: dict[str, Any] = {
        "min_calls": 2,
        "min_intra_ratio": 0.15,
        "min_flagged_calls": 2,
        "min_replay_tokens": 500,
        "cross_min_calls": 3,
        "cross_ratio": 0.6,
        "cross_pe_max": 0.34,
        "cross_min_growth": 1.5,
        "cgr_threshold": 3.0,
        "min_calls_insufficient": 4,
    }
    confidence_model = (
        "Base 0.50. Duplicate segments inside prompts add 0.30 plus up to 0.15 for more flagged calls. "
        "Cross-call replay alone adds 0.10, plus 0.10 when the Context Growth Ratio is at least 2. Low "
        "Progress Efficiency adds 0.10. Minus 0.10 when segments cover under 80% of the agent's calls."
    )
    false_positive_notes = (
        "Conversation history legitimately grows. Cross-call replay is flagged only when progress is also low.",
        "Only replay-eligible segment kinds count; resending the system prompt is expected for stateless APIs.",
        "Avoidable tokens are estimated only from duplicates inside a single prompt, which are unambiguous. "
        "Cross-call replay is reported as a repeated-context estimate, not as avoidable spend.",
    )
    remediation_summary = "Deduplicate context before each call: reference earlier documents by id and carry compact summaries instead of raw repeats."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        llm = ctx.llm_calls
        if len(llm) < cfg["min_calls"]:
            result.coverage = COVERAGE_NOT_APPLICABLE
            result.note = "fewer than two LLM calls"
            return result
        pe = (ctx.progress.count() / len(llm)) if ctx.progress.has_telemetry else None
        replay = ctx.replay
        by_scope: dict[str, list[CallReplay]] = defaultdict(list)
        for call in replay.calls:
            by_scope[call.scope].append(call)
        growth = self._growth_by_scope(ctx)
        evaluated_scopes = set(by_scope)

        for calls in by_scope.values():
            # Growth is measured over the calls that carry segment data, the same basis as the replay ratio.
            first, last = calls[0].basis_tokens, calls[-1].basis_tokens
            ratio = last / first if len(calls) >= 2 and first > 0 else None
            finding = self._evaluate_agent(ctx, cfg, calls[0].agent, calls, ratio, pe, replay.coverage)
            if finding is not None:
                result.findings.append(finding)

        for scope, (agent, ratio) in growth.items():
            if scope in evaluated_scopes:
                continue
            series = [c for c in llm if ctx.graph.run_scope(c) == scope and c.input_tokens is not None]
            if (
                len(series) >= cfg["min_calls_insufficient"]
                and ratio >= cfg["cgr_threshold"]
                and (pe is None or pe <= cfg["cross_pe_max"])
            ):
                result.findings.append(
                    self.insufficient(
                        ctx,
                        summary=(
                            f"Input tokens for '{agent}' grew {ratio:.1f}x across {len(series)} calls; "
                            "replay cannot be confirmed without prompt segments"
                        ),
                        missing=["prompt_segments (fingerprint, kind, tokens) on LLM calls"],
                        span_ids=[c.span_id for c in series],
                        key=f"cgr:{scope}",
                        responsible=agent,
                        attempt_count=len(series),
                    )
                )
        if not replay.available and not result.findings:
            result.coverage = COVERAGE_INSUFFICIENT
            result.missing_telemetry = ["prompt_segments on LLM calls"]
            result.note = "no prompt segment data; replay could not be evaluated"
        elif not replay.available:
            result.coverage = COVERAGE_INSUFFICIENT
            result.missing_telemetry = ["prompt_segments on LLM calls"]
        return result

    @staticmethod
    def _growth_by_scope(ctx: DetectionContext) -> dict[str, tuple[str | None, float]]:
        """Context Growth Ratio per agent run (first call is the baseline)."""
        series: dict[str, list[int]] = defaultdict(list)
        agents: dict[str, str | None] = {}
        for call in ctx.llm_calls:
            if call.input_tokens is not None:
                scope = ctx.graph.run_scope(call)
                series[scope].append(call.input_tokens)
                agents[scope] = ctx.agent_of(call)
        return {s: (agents[s], v[-1] / v[0]) for s, v in series.items() if len(v) >= 2 and v[0] > 0}

    def _evaluate_agent(
        self,
        ctx: DetectionContext,
        cfg: dict[str, Any],
        agent: str | None,
        calls: list[CallReplay],
        growth: float | None,
        pe: float | None,
        coverage: float,
    ) -> Finding | None:
        flagged = [
            c
            for c in calls
            if c.basis_tokens > 0
            and c.intra_duplicate_tokens >= cfg["min_replay_tokens"]
            and c.intra_duplicate_tokens / c.basis_tokens >= cfg["min_intra_ratio"]
        ]
        basis = sum(c.basis_tokens for c in calls)
        repeated = sum(c.repeated_tokens for c in calls)
        ratio = repeated / basis if basis else 0.0
        cross_tokens = sum(c.cross_replay_tokens for c in calls)
        strong = len(flagged) >= cfg["min_flagged_calls"]
        cross = (
            len(calls) >= cfg["cross_min_calls"]
            and ratio >= cfg["cross_ratio"]
            and cross_tokens >= cfg["min_replay_tokens"]
            and growth is not None
            and growth >= cfg["cross_min_growth"]
            and pe is not None
            and pe <= cfg["cross_pe_max"]
        )
        if not strong and not cross:
            return None

        conf = ConfidenceBuilder(0.50)
        if strong:
            conf.add("duplicates_in_prompt", 0.30, "identical segments appear more than once inside the same prompt")
            conf.add("flagged_calls", min(0.15, 0.05 * (len(flagged) - cfg["min_flagged_calls"])), "flagged calls beyond the minimum")
        else:
            conf.add("cross_call_replay", 0.10, "replay-eligible segments recur across calls")
            conf.add_if(growth is not None and growth >= 2.0, "context_growth", 0.10, "input tokens at least doubled")
        conf.add_if(pe is not None and pe <= cfg["cross_pe_max"], "low_progress", 0.10, f"Progress Efficiency {pe:.2f}" if pe is not None else "")
        conf.add_if(coverage < 0.8, "partial_segments", -0.10, f"segments cover {coverage:.0%} of calls")

        avoidable = [
            AvoidableSpan(c.span_id, min(1.0, c.intra_duplicate_tokens / c.basis_tokens), "input", "duplicate segments inside one prompt")
            for c in flagged
        ]
        scope_calls = flagged if strong else calls
        evidence = [
            Evidence(
                "replay_ratio",
                f"{repeated:,} of {basis:,} input tokens ({ratio:.0%}) in {len(calls)} call(s) are replayed document, tool-result or agent-output segments",
                [c.span_id for c in calls][:20],
            )
        ]
        if strong:
            evidence.append(
                Evidence(
                    "intra_prompt_duplicates",
                    f"{len(flagged)} call(s) carry the same segment more than once in one prompt "
                    f"({sum(c.intra_duplicate_tokens for c in flagged):,} duplicate tokens)",
                    [c.span_id for c in flagged],
                )
            )
        if growth is not None:
            evidence.append(Evidence("context_growth", f"input tokens grew {growth:.1f}x from the first to the last call"))
        if pe is not None:
            evidence.append(Evidence("progress", f"Progress Efficiency {pe:.2f} (meaningful transitions per LLM call)"))
        name = agent or "unknown agent"
        return self.finding(
            ctx,
            cfg,
            summary=f"'{name}' resends {repeated:,} replayed input tokens across {len(calls)} calls",
            confidence=conf,
            span_ids=[c.span_id for c in scope_calls],
            attempt_count=len(calls),
            evidence=evidence,
            root_cause=(
                f"'{name}' appends every earlier document, reply and result to its next prompt without removing "
                "content it already holds, so prompts grow and identical segments are paid for repeatedly."
            ),
            responsible=f"{name}: prompt/context assembly",
            avoidable=avoidable,
            metrics={
                "agent": name,
                "calls_analyzed": len(calls),
                "flagged_calls": len(flagged),
                "token_replay_ratio": round(ratio, 4),
                "intra_duplicate_tokens": sum(c.intra_duplicate_tokens for c in calls),
                "cross_call_replay_tokens": cross_tokens,
                "context_growth_ratio": None if growth is None else round(growth, 3),
                "segment_coverage": round(coverage, 3),
            },
            baseline=(
                "Baseline: each distinct segment appears once per prompt. Only duplicates inside a single prompt "
                "are counted as avoidable; cross-call replay is reported as an estimate, not as avoidable spend."
            ),
            key=f"replay:{name}",
            repeated_input_tokens=repeated,
        )

    def remediate(self, finding: Finding) -> list[Remediation]:
        agent = finding.metrics.get("agent", "the agent")
        dup = finding.metrics.get("intra_duplicate_tokens", 0)
        return [
            Remediation(
                title="Deduplicate context before every call",
                description=(
                    f"Build '{agent}' prompts from a set of content hashes. Include each document once, replace "
                    "superseded results with their summary, and keep a short list of document ids already covered."
                ),
                example_code=(
                    "import hashlib\n\n"
                    "def build_context(items):\n"
                    "    seen, out = set(), []\n"
                    "    for item in items:  # item: {'kind': ..., 'text': ...}\n"
                    "        digest = hashlib.sha256(item['text'].encode()).hexdigest()\n"
                    "        if item['kind'] in ('document', 'tool_result') and digest in seen:\n"
                    "            continue  # already in this prompt\n"
                    "        seen.add(digest)\n"
                    "        out.append(item)\n"
                    "    return out\n"
                ),
                expected_impact=f"Removes about {dup} duplicate input tokens in this trace and flattens context growth.",
                validation_steps=[
                    "Log segment fingerprints per call and confirm none repeats inside a prompt.",
                    "Re-run agent-efficiency-inspector analyze and confirm the Token Replay Ratio drops.",
                ],
            )
        ]
