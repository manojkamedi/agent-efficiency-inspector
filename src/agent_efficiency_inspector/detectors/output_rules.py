"""AEI-008 structured-output retry loops and AEI-010 missing termination."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ..schema.findings import AvoidableSpan, Evidence, Finding, Remediation
from ..schema.models import CanonicalEvent, EventType
from ..scoring.confidence import ConfidenceBuilder
from .base import COVERAGE_NOT_APPLICABLE, Rule, RuleResult
from .context import DetectionContext
from .helpers import short


class StructuredOutputRetryLoops(Rule):
    rule_id = "AEI-008"
    name = "Structured-output retry loops"
    severity = "medium"
    description = (
        "The model keeps failing the same schema or parser check and the pipeline keeps asking again, "
        "without telling the model what was wrong or changing the request."
    )
    detection_logic = (
        "Find failed LLM or validation events whose error type names a schema, JSON or parser failure. Group them "
        "by agent and parent span. Flag a group when one error signature repeats at least min_attempts times, "
        "or when the group is at least min_attempts + 2 long and mostly repeats a few signatures. A group whose "
        "errors keep changing is treated as making progress."
    )
    required_telemetry = (
        "status and error_type (error_signature preferred) on failed LLM or validation events",
        "output_fingerprint (optional: identical invalid outputs raise confidence)",
    )
    defaults: dict[str, Any] = {
        "min_attempts": 3,
        "error_markers": [
            "schema",
            "validation",
            "json",
            "parse",
            "parser",
            "pydantic",
            "structured_output",
            "malformed",
        ],
    }
    confidence_model = (
        "Base 0.55. Plus 0.20 when every failure shares one signature, 0.10 when invalid outputs are identical, "
        "0.10 for attempts well beyond the minimum. Minus 0.10 when only an error type (no signature) is recorded."
    )
    false_positive_notes = (
        "A retry that feeds the validation error back to the model usually converges; if each failure has a different "
        "signature, the group is not flagged.",
        "A first retry is normal. The rule needs repeated identical failures.",
    )
    remediation_summary = "Feed the validator's error back to the model, constrain decoding to the schema, and cap repair attempts."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        markers = [m.lower() for m in cfg["error_markers"]]

        def is_schema_failure(event: CanonicalEvent) -> bool:
            if not event.is_failure:
                return False
            if event.event_type is EventType.VALIDATION:
                return True
            return event.event_type is EventType.LLM_CALL and any(
                m in (event.error_type or "").lower() for m in markers
            )

        failures = [e for e in ctx.events if is_schema_failure(e)]
        if not failures:
            result.coverage = COVERAGE_NOT_APPLICABLE
            result.note = "no schema, parse or validation failures"
            return result
        groups: dict[tuple[str | None, str | None], list[CanonicalEvent]] = defaultdict(list)
        for event in failures:
            groups[(ctx.agent_of(event), event.parent_span_id)].append(event)
        for (agent, _parent), members in groups.items():
            if len(members) < cfg["min_attempts"]:
                continue
            members.sort(key=lambda e: (e.timestamp, e.seq))
            signatures = [m.error_signature or m.error_type or "unknown" for m in members]
            counts = Counter(signatures)
            top_signature, top_count = counts.most_common(1)[0]
            identical_run = top_count >= cfg["min_attempts"]
            mostly_repeating = len(members) >= cfg["min_attempts"] + 2 and len(counts) <= len(members) // 2
            if not (identical_run or mostly_repeating):
                result.legitimate.append(
                    {
                        "rule_id": self.rule_id,
                        "span_ids": [m.span_id for m in members],
                        "operation": agent,
                        "attempts": len(members),
                        "reason": "validation errors changed between attempts",
                    }
                )
                continue
            outputs = [m.output_fingerprint for m in members if m.output_fingerprint]
            same_output = len(outputs) == len(members) and len(set(outputs)) == 1
            signed = all(m.error_signature for m in members)
            conf = ConfidenceBuilder(0.55)
            conf.add_if(identical_run and top_count == len(members), "identical_failures", 0.20, "every failure shares one signature")
            conf.add_if(same_output, "identical_outputs", 0.10, "the invalid output was identical each time")
            conf.add("extra_attempts", min(0.10, 0.05 * (len(members) - cfg["min_attempts"])), "attempts beyond the minimum")
            conf.add_if(not signed, "type_only", -0.10, "no error signature recorded, matched on error type")
            avoidable = self._avoidable(ctx, members)
            result.findings.append(
                self.finding(
                    ctx,
                    cfg,
                    summary=f"'{agent}' failed the same structured-output check {len(members)} times",
                    confidence=conf,
                    span_ids=[m.span_id for m in members],
                    attempt_count=len(members),
                    evidence=[
                        Evidence("failures", f"{len(members)} schema/parse failures under one parent", [m.span_id for m in members]),
                        Evidence("signature", f"most common signature {short(top_signature, 14)} occurred {top_count} times"),
                        Evidence("outputs", "invalid output identical on every attempt" if same_output else "invalid outputs differ or are not fingerprinted"),
                    ],
                    root_cause=(
                        f"The retry path in '{agent}' re-sends the request without the validator's error and without constrained "
                        "decoding, so the model reproduces the same invalid structure."
                    ),
                    responsible=f"{agent or 'unknown agent'}: structured-output retry",
                    avoidable=avoidable,
                    metrics={"agent": agent, "failed_attempts": len(members), "distinct_signatures": len(counts), "top_signature_count": top_count},
                    baseline="Baseline: one repair attempt that includes the validation error; later identical failures are avoidable.",
                    key=f"structured:{members[0].span_id}",
                )
            )
        return result

    @staticmethod
    def _avoidable(ctx: DetectionContext, members: list[CanonicalEvent]) -> list[AvoidableSpan]:
        out: list[AvoidableSpan] = []
        basis = "attempt after an identical failure"
        for index in range(2, len(members)):
            event = members[index]
            if event.is_llm:
                out.append(AvoidableSpan(event.span_id, 1.0, "all", basis))
                continue
            previous = members[index - 1]
            issuers = [
                c
                for c in ctx.llm_calls
                if ctx.agent_of(c) == ctx.agent_of(event) and previous.end_or_start <= c.timestamp <= event.timestamp
            ]
            if issuers:
                out.append(AvoidableSpan(issuers[-1].span_id, 1.0, "all", basis))
        return out

    def remediate(self, finding: Finding) -> list[Remediation]:
        failed = finding.metrics.get("failed_attempts", 0)
        return [
            Remediation(
                title="Repair with the validator error, then stop",
                description=(
                    "Pass the exact validation error into the retry prompt, prefer the provider's structured-output or "
                    "schema-constrained mode where available, and allow at most one or two repair attempts."
                ),
                example_code=(
                    "def generate_structured(llm, prompt, validate, max_repairs=2):\n"
                    "    messages = [{'role': 'user', 'content': prompt}]\n"
                    "    for attempt in range(max_repairs + 1):\n"
                    "        raw = llm(messages)\n"
                    "        ok, error = validate(raw)\n"
                    "        if ok:\n"
                    "            return raw\n"
                    "        messages += [\n"
                    "            {'role': 'assistant', 'content': raw},\n"
                    "            {'role': 'user', 'content': f'Fix this validation error and return only valid JSON: {error}'},\n"
                    "        ]\n"
                    "    raise ValueError('structured output still invalid after repairs')\n"
                ),
                expected_impact=f"Caps this loop at 3 calls instead of {failed}.",
                validation_steps=["Replay with a failing schema and confirm at most three calls.", "Confirm the repaired prompt contains the error text."],
            )
        ]


class MissingTermination(Rule):
    rule_id = "AEI-010"
    name = "Missing termination"
    severity = "high"
    description = (
        "The task was reported complete, but the agent kept calling models and tools afterwards."
    )
    detection_logic = (
        "Find a completion signal at the trace's root agent (a completion_signal event, or "
        "task_completion_status=completed on the root agent). Count LLM calls, tool calls and delegations that "
        "start after it, excluding allowed wrap-up purposes. Flag when at least min_post_events occur. Completion "
        "of a sub-task by a child agent is not a termination signal."
    )
    required_telemetry = (
        "completion_signal events or task_completion_status on root-agent events",
        "timestamps with enough resolution to order events",
    )
    defaults: dict[str, Any] = {
        "min_post_events": 2,
        "grace_seconds": 0.0,
        "allowed_purposes": ["final_answer", "cleanup", "summarize_final", "logging", "telemetry"],
    }
    confidence_model = (
        "Base 0.60. Plus 0.20 for two or more post-completion LLM calls, 0.10 when post-completion tool calls repeat "
        "earlier calls. Minus 0.20 when completion is inferred from a status field rather than an explicit signal."
    )
    false_positive_notes = (
        "Final formatting, logging and cleanup after completion are legitimate; list their purposes in allowed_purposes.",
        "Background work scheduled on purpose (indexing, evaluation) may follow completion; tag it with an allowed purpose.",
    )
    remediation_summary = "Make the completion signal terminal: stop the loop when it fires and reject further tool or model calls."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        roots = ctx.graph.roots()
        if not roots:
            result.coverage = COVERAGE_NOT_APPLICABLE
            result.note = "no root span"
            return result
        root_agent = ctx.agent_of(roots[0])

        def at_root_scope(event: CanonicalEvent) -> bool:
            return event.parent_span_id is None or ctx.agent_of(event) == root_agent

        signals = [
            e
            for e in ctx.events
            if (e.event_type is EventType.COMPLETION_SIGNAL or e.task_completion_status == "completed")
            and at_root_scope(e)
        ]
        if not signals:
            return result.nothing_to_judge(
                "no completion signal observed at the root agent",
                missing="completion_signal events or task_completion_status" if ctx.llm_calls else None,
            )
        first = min(signals, key=lambda e: e.end_or_start)
        t_complete = first.end_or_start
        allowed = set(cfg["allowed_purposes"])
        grace = float(cfg["grace_seconds"])

        def after(event: CanonicalEvent) -> bool:
            if (event.purpose or "") in allowed:
                return False
            if grace > 0:
                return (event.timestamp - t_complete).total_seconds() > grace
            # No grace window: an event starting at the same instant counts as later if it follows
            # the completion signal in event order (virtual clocks and coarse timestamps tie often).
            return (event.timestamp, event.seq) > (t_complete, first.seq)

        post_llm = [c for c in ctx.llm_calls if after(c)]
        post_tools = [t for t in ctx.tool_calls if after(t)]
        post = sorted(post_llm + post_tools, key=lambda e: (e.timestamp, e.seq))
        if len(post) < cfg["min_post_events"]:
            return result
        earlier_tool_fps = {
            (t.tool_name, t.tool_arguments_fingerprint)
            for t in ctx.tool_calls
            if t.timestamp <= t_complete and t.tool_arguments_fingerprint
        }
        repeating = [t for t in post_tools if (t.tool_name, t.tool_arguments_fingerprint) in earlier_tool_fps]
        explicit = first.event_type is EventType.COMPLETION_SIGNAL
        conf = ConfidenceBuilder(0.60)
        conf.add_if(len(post_llm) >= 2, "post_llm_calls", 0.20, "two or more LLM calls after completion")
        conf.add_if(bool(repeating), "repeating_tools", 0.10, "post-completion tool calls repeat earlier calls")
        conf.add_if(not explicit, "inferred_completion", -0.20, "completion inferred from task_completion_status")
        agent = root_agent or "root agent"
        result.findings.append(
            self.finding(
                ctx,
                cfg,
                summary=f"{len(post)} model/tool call(s) ran after '{agent}' reported the task complete",
                confidence=conf,
                span_ids=[first.span_id] + [p.span_id for p in post],
                attempt_count=len(post),
                evidence=[
                    Evidence("completion", f"completion signalled at {t_complete.isoformat().replace('+00:00', 'Z')}", [first.span_id]),
                    Evidence("post_completion", f"{len(post_llm)} LLM call(s) and {len(post_tools)} tool call(s) started afterwards", [p.span_id for p in post]),
                ],
                root_cause=(
                    f"'{agent}' marks the task complete but its control loop does not treat that as terminal, so it keeps planning "
                    "and calling tools."
                ),
                responsible=f"{agent}: loop termination condition",
                avoidable=[AvoidableSpan(p.span_id, 1.0, "all", "call started after task completion") for p in post],
                metrics={"agent": agent, "post_completion_llm_calls": len(post_llm), "post_completion_tool_calls": len(post_tools)},
                baseline="Baseline: execution stops when the root agent reports completion.",
                key=f"termination:{first.span_id}",
            )
        )
        return result

    def remediate(self, finding: Finding) -> list[Remediation]:
        post = finding.attempt_count or 0
        return [
            Remediation(
                title="Treat the completion signal as terminal",
                description=(
                    "Check the completion flag at the top of the agent loop and break. Do not let a late planner or tool "
                    "response restart work after the task is done."
                ),
                example_code=(
                    "def run(agent, task):\n"
                    "    state = agent.start(task)\n"
                    "    while not state.done:          # completion is checked before every step\n"
                    "        state = agent.step(state)\n"
                    "    return state.result            # nothing runs after this point\n"
                ),
                expected_impact=f"Removes {post} post-completion call(s).",
                validation_steps=["Replay and confirm no LLM or tool span starts after the completion event."],
            )
        ]
