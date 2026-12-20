"""AEI-005 self-correction cycling and AEI-009 unproductive planning."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..schema.findings import AvoidableSpan, Evidence, Finding, Remediation
from ..schema.models import CanonicalEvent, EventType
from ..scoring.confidence import ConfidenceBuilder
from .base import COVERAGE_INSUFFICIENT, Rule, RuleResult, has_purposes
from .context import DetectionContext


class SelfCorrectionCycling(Rule):
    rule_id = "AEI-005"
    name = "Self-correction cycling"
    severity = "medium"
    description = (
        "A model is repeatedly asked to reflect, revise or correct its own output, and the revisions repeat "
        "earlier outputs or leave the task state unchanged."
    )
    detection_logic = (
        "Take LLM calls whose purpose is a correction step, grouped by agent and parent span. In a group of at "
        "least min_attempts, find the first call whose output fingerprint repeats an earlier one, or whose task "
        "state is unchanged or returns to an earlier state. Flag the group from that call on, unless the task "
        "reached completion inside the group."
    )
    required_telemetry = (
        "purpose on LLM calls (correct, reflect, revise, critique, ...)",
        "output_fingerprint or state_fingerprint on those calls",
    )
    defaults: dict[str, Any] = {
        "min_attempts": 3,
        "purposes": ["self_correction", "reflect", "revise", "critique", "correct", "retry_with_feedback"],
    }
    confidence_model = (
        "Base 0.50. Plus 0.20 for a repeated output fingerprint (0.10 more for two or more repeats), 0.15 for "
        "unchanged or revisited task state, 0.10 when no state transition occurred in the group's window."
    )
    false_positive_notes = (
        "Reflection loops that converge (each revision changes the output and the state) are legitimate and are not flagged.",
        "Without output or state fingerprints the rule reports insufficient evidence instead of guessing.",
    )
    remediation_summary = "Bound correction rounds, require a measurable improvement signal per round, and stop on a repeated output."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        purposes = set(cfg["purposes"])
        calls = [c for c in ctx.llm_calls if c.purpose in purposes]
        if not calls:
            unseen = bool(ctx.llm_calls) and not has_purposes(ctx)
            return result.nothing_to_judge(
                "no LLM calls with a correction purpose", missing="purpose on LLM calls" if unseen else None
            )
        groups: dict[tuple[str | None, str | None], list[CanonicalEvent]] = defaultdict(list)
        for call in calls:
            groups[(ctx.agent_of(call), call.parent_span_id)].append(call)
        for (agent, _parent), members in groups.items():
            if len(members) < cfg["min_attempts"]:
                continue
            members.sort(key=lambda e: (e.timestamp, e.seq))
            span_ids = [m.span_id for m in members]
            if not any(m.output_fingerprint or m.state_fingerprint for m in members):
                result.findings.append(
                    self.insufficient(
                        ctx,
                        summary=f"'{agent}' made {len(members)} correction calls, but outputs and state are not fingerprinted",
                        missing=["output_fingerprint or state_fingerprint on correction calls"],
                        span_ids=span_ids,
                        key=f"nofp:{span_ids[0]}",
                        responsible=agent,
                        attempt_count=len(members),
                    )
                )
                continue
            first_stall, repeats, reason = self._first_stall(members)
            if first_stall is None:
                result.legitimate.append(
                    {
                        "rule_id": self.rule_id,
                        "span_ids": span_ids,
                        "operation": agent,
                        "attempts": len(members),
                        "reason": "each correction changed the output and the state",
                    }
                )
                continue
            if any(m.task_completion_status == "completed" for m in members):
                continue
            window = (members[0].end_or_start, members[-1].end_or_start)
            transitions = ctx.progress.count_between(*window)
            stalled = members[first_stall:]
            conf = ConfidenceBuilder(0.50)
            conf.add_if(repeats >= 1, "repeated_output", 0.20, "a correction reproduced an earlier output")
            conf.add_if(repeats >= 2, "repeated_output_twice", 0.10, "two or more repeated outputs")
            conf.add_if(reason in ("unchanged state", "revisited state"), "stalled_state", 0.15, reason)
            conf.add_if(ctx.progress.has_telemetry and transitions == 0, "no_progress", 0.10, "no state transition in the window")
            result.findings.append(
                self.finding(
                    ctx,
                    cfg,
                    summary=f"'{agent}' ran {len(members)} correction rounds; from round {first_stall + 1} on nothing improved",
                    confidence=conf,
                    span_ids=span_ids,
                    attempt_count=len(members),
                    evidence=[
                        Evidence("rounds", f"{len(members)} correction calls under one parent", span_ids),
                        Evidence("stall", f"round {first_stall + 1} onward: {reason}", [m.span_id for m in stalled]),
                    ],
                    root_cause=(
                        f"The correction loop in '{agent}' has no improvement criterion, so it keeps asking the model to revise "
                        "output that no longer changes."
                    ),
                    responsible=f"{agent or 'unknown agent'}: reflection / correction loop",
                    avoidable=[AvoidableSpan(m.span_id, 1.0, "all", "correction round after the output or state stopped changing") for m in stalled],
                    metrics={"agent": agent, "rounds": len(members), "stalled_rounds": len(stalled), "reason": reason},
                    baseline="Baseline: correction stops at the first round that repeats an earlier output or leaves state unchanged.",
                    key=f"correction:{span_ids[0]}",
                )
            )
        return result

    @staticmethod
    def _first_stall(members: list[CanonicalEvent]) -> tuple[int | None, int, str]:
        seen_outputs: set[str] = set()
        seen_states: set[str] = set()
        previous_state: str | None = None
        first: int | None = None
        reason = ""
        repeats = 0
        for index, call in enumerate(members):
            if call.output_fingerprint:
                if call.output_fingerprint in seen_outputs:
                    repeats += 1
                    if first is None:
                        first, reason = index, "output identical to an earlier round"
                seen_outputs.add(call.output_fingerprint)
            if call.state_fingerprint:
                if previous_state is not None and call.state_fingerprint == previous_state and first is None:
                    first, reason = index, "unchanged state"
                elif call.state_fingerprint in seen_states and call.state_fingerprint != previous_state and first is None:
                    first, reason = index, "revisited state"
                seen_states.add(call.state_fingerprint)
                previous_state = call.state_fingerprint
        return first, repeats, reason

    def remediate(self, finding: Finding) -> list[Remediation]:
        stalled = finding.metrics.get("stalled_rounds", 0)
        return [
            Remediation(
                title="Stop the correction loop when output stops changing",
                description=(
                    "Cap rounds, hash each revision, and exit when a revision matches an earlier one. If a validator or "
                    "test drives the loop, require its score or error set to improve each round."
                ),
                example_code=(
                    "import hashlib\n\n"
                    "def refine(draft, critique, revise, max_rounds=3):\n"
                    "    seen = {hashlib.sha256(draft.encode()).hexdigest()}\n"
                    "    for _ in range(max_rounds):\n"
                    "        revised = revise(draft, critique(draft))\n"
                    "        digest = hashlib.sha256(revised.encode()).hexdigest()\n"
                    "        if digest in seen:\n"
                    "            break  # no new output: further rounds cannot help\n"
                    "        seen.add(digest)\n"
                    "        draft = revised\n"
                    "    return draft\n"
                ),
                expected_impact=f"Removes {stalled} stalled correction round(s).",
                validation_steps=["Replay and confirm correction stops at the first repeated output.", "Check output quality did not regress."],
            )
        ]


class UnproductivePlanning(Rule):
    rule_id = "AEI-009"
    name = "Unproductive planning"
    severity = "medium"
    description = (
        "The agent keeps (re)planning but nothing observable moves between plans: no new tool result, no state "
        "change, no completion."
    )
    detection_logic = (
        "Collect planning events (event_type planning, or LLM calls whose purpose is a plan step). A plan is "
        "stalled when no meaningful state transition occurred since the previous plan. Flag the trace when "
        "at least min_stalled_plans plans are stalled. Needs state or result fingerprints to observe progress."
    )
    required_telemetry = (
        "planning events or LLM calls with purpose plan/replan",
        "state_fingerprint or tool_result_fingerprint (to observe progress)",
    )
    defaults: dict[str, Any] = {"min_stalled_plans": 3, "plan_purposes": ["plan", "replan", "planning"]}
    confidence_model = (
        "Base 0.50. Plus 0.20 when stalled plans repeat an earlier plan fingerprint, 0.10 when no tool or retrieval "
        "call ran between stalled plans, 0.10 when at least three quarters of the plans stalled."
    )
    false_positive_notes = (
        "A planner that legitimately waits on a long-running external job can stall by design; add the job result as a "
        "state fingerprint so completion shows as progress.",
        "Without progress telemetry the rule reports insufficient evidence.",
    )
    remediation_summary = "Tie each replan to a new observation and stop after N plans without one."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        purposes = set(cfg["plan_purposes"])
        planning_events = [e for e in ctx.events if e.event_type is EventType.PLANNING]
        planning_ids = {e.span_id for e in planning_events}
        llm_plans = [
            c
            for c in ctx.llm_calls
            if c.purpose in purposes and not any(a.span_id in planning_ids for a in ctx.graph.ancestors(c.span_id))
        ]
        plans = sorted(planning_events + llm_plans, key=lambda e: (e.timestamp, e.seq))
        if len(plans) < cfg["min_stalled_plans"] + 1:
            unseen = not plans and bool(ctx.llm_calls) and not has_purposes(ctx)
            return result.nothing_to_judge(
                "too few planning steps to judge", missing="planning events, or purpose on LLM calls" if unseen else None
            )
        if not ctx.progress.has_telemetry:
            result.coverage = COVERAGE_INSUFFICIENT
            result.missing_telemetry = ["state_fingerprint or tool_result_fingerprint"]
            result.findings.append(
                self.insufficient(
                    ctx,
                    summary=f"{len(plans)} planning steps found, but there is no state or result telemetry to judge progress",
                    missing=result.missing_telemetry,
                    span_ids=[p.span_id for p in plans],
                    key="no-progress-telemetry",
                    attempt_count=len(plans),
                )
            )
            return result
        stalled: list[CanonicalEvent] = []
        no_action = 0
        for previous, current in zip(plans, plans[1:], strict=False):
            if ctx.progress.count_between(previous.end_or_start, current.end_or_start) == 0:
                stalled.append(current)
                acted = any(
                    previous.end_or_start < t.timestamp < current.timestamp for t in ctx.tool_calls
                )
                no_action += 0 if acted else 1
        if len(stalled) < cfg["min_stalled_plans"]:
            return result
        outputs = [p.output_fingerprint for p in plans if p.output_fingerprint]
        repeated = len(outputs) - len(set(outputs))
        conf = ConfidenceBuilder(0.50)
        conf.add_if(repeated > 0, "repeated_plan", 0.20, "a stalled plan repeats an earlier plan")
        conf.add_if(no_action == len(stalled), "no_action_between", 0.10, "no tool call between stalled plans")
        conf.add_if(len(stalled) / (len(plans) - 1) >= 0.75, "mostly_stalled", 0.10, "at least 75% of plans stalled")
        agent = ctx.agent_of(plans[0])
        result.findings.append(
            self.finding(
                ctx,
                cfg,
                summary=f"{len(stalled)} of {len(plans) - 1} replans produced no observable progress",
                confidence=conf,
                span_ids=[p.span_id for p in plans],
                attempt_count=len(plans),
                evidence=[
                    Evidence("stalled_plans", f"{len(stalled)} plan(s) followed no meaningful state transition", [p.span_id for p in stalled]),
                    Evidence("plan_repeats", f"{repeated} plan output(s) repeat an earlier plan" if outputs else "plan outputs are not fingerprinted"),
                ],
                root_cause=(
                    f"The planner in '{agent or 'the agent'}' is invoked again without any new observation, so it regenerates a plan from "
                    "unchanged inputs."
                ),
                responsible=f"{agent or 'unknown agent'}: planner trigger",
                avoidable=[AvoidableSpan(p.span_id, 1.0, "all", "replan with no new observation since the last plan") for p in stalled],
                metrics={"plans": len(plans), "stalled_plans": len(stalled), "repeated_plans": repeated},
                baseline="Baseline: a new plan is made only after a new observation; stalled plans are avoidable.",
                key="planning",
            )
        )
        return result

    def remediate(self, finding: Finding) -> list[Remediation]:
        stalled = finding.metrics.get("stalled_plans", 0)
        return [
            Remediation(
                title="Replan only after a new observation",
                description=(
                    "Gate the planner on a state version. If the state fingerprint has not changed since the last plan, "
                    "do not call the planner again; escalate or stop after a fixed number of unchanged attempts."
                ),
                example_code=(
                    "def maybe_replan(state, last_planned_version, planner, patience=2, strikes=0):\n"
                    "    if state.version == last_planned_version:\n"
                    "        if strikes + 1 >= patience:\n"
                    "            raise StalledError('no new observation since the last plan')\n"
                    "        return None, strikes + 1\n"
                    "    return planner(state), 0\n"
                ),
                expected_impact=f"Removes {stalled} stalled planning call(s).",
                validation_steps=["Replay and confirm every plan is preceded by a changed state fingerprint."],
            )
        ]
