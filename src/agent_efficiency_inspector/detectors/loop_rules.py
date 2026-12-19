"""AEI-002 recursive agent execution and AEI-006 multi-agent ping-pong."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..graph.delegation import Delegation
from ..schema.findings import AvoidableSpan, Evidence, Finding, Remediation
from ..schema.models import CanonicalEvent, EventType
from ..scoring.confidence import ConfidenceBuilder
from .base import COVERAGE_NOT_APPLICABLE, Rule, RuleResult
from .context import DetectionContext
from .helpers import short


class RecursiveAgentExecution(Rule):
    rule_id = "AEI-002"
    name = "Recursive agent execution"
    severity = "high"
    description = (
        "An agent invokes itself, directly or through a chain of children, on the same task. Each level "
        "repeats the previous level's work and adds context."
    )
    detection_logic = (
        "For every agent_run span, collect ancestor agent_run spans with the same agent name. When an agent "
        "is nested inside itself at least min_repeats times and the task fingerprint is identical at every "
        "level, flag the chain. Different task fingerprints mean decomposition (legitimate recursion) and are "
        "not flagged. Unknown fingerprints produce an insufficient-evidence finding when require_task_fingerprint is set."
    )
    required_telemetry = (
        "agent_run spans with agent_name and parent_span_id",
        "task_fingerprint on agent_run spans (to tell repetition from decomposition)",
    )
    defaults: dict[str, Any] = {"min_repeats": 2, "require_task_fingerprint": True}
    confidence_model = (
        "Base 0.60. Plus 0.15 for an identical task fingerprint at every level, up to 0.15 for depth beyond the "
        "minimum, 0.10 when no state transition occurred during the recursion. Minus 0.15 when the task state "
        "changed between levels."
    )
    false_positive_notes = (
        "Divide-and-conquer agents recurse on purpose; the task fingerprint changes at each level, which is why "
        "an identical fingerprint is required.",
        "Without task fingerprints the rule cannot tell repetition from decomposition and reports insufficient evidence.",
    )
    remediation_summary = "Add a recursion guard keyed on (agent, task fingerprint) and pass the parent's findings down instead of re-asking."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        runs = [e for e in ctx.events if e.event_type is EventType.AGENT_RUN and e.agent_name]
        if not runs:
            result.coverage = COVERAGE_NOT_APPLICABLE
            result.note = "no agent_run spans"
            return result
        deepest: dict[str, list[CanonicalEvent]] = {}
        for run in runs:
            same = [
                a
                for a in reversed(ctx.graph.ancestors(run.span_id))
                if a.event_type is EventType.AGENT_RUN and a.agent_name == run.agent_name
            ]
            if len(same) >= cfg["min_repeats"]:
                chain = same + [run]
                outer = chain[0].span_id
                if outer not in deepest or len(chain) > len(deepest[outer]):
                    deepest[outer] = chain
        for outer, chain in deepest.items():
            tasks = [c.task_fingerprint for c in chain]
            agent = chain[0].agent_name or "agent"
            span_ids = [c.span_id for c in chain]
            if any(t is None for t in tasks):
                if cfg["require_task_fingerprint"]:
                    result.findings.append(
                        self.insufficient(
                            ctx,
                            summary=f"'{agent}' is nested inside itself {len(chain) - 1} time(s); task identity is unknown",
                            missing=["task_fingerprint on agent_run spans"],
                            span_ids=span_ids,
                            key=outer,
                            responsible=agent,
                            attempt_count=len(chain),
                        )
                    )
                continue
            if len(set(tasks)) > 1:
                result.legitimate.append(
                    {
                        "rule_id": self.rule_id,
                        "span_ids": span_ids,
                        "operation": agent,
                        "attempts": len(chain),
                        "reason": "agent recurses with a different task at each level (decomposition)",
                    }
                )
                continue
            window_end = max(c.end_or_start for c in ctx.graph.descendants(chain[-1].span_id, include_self=True))
            transitions = ctx.progress.count_between(chain[0].timestamp, window_end)
            conf = ConfidenceBuilder(0.60)
            conf.add("identical_task", 0.15, f"task fingerprint {short(tasks[0])} identical at every level")
            conf.add("depth", min(0.15, 0.05 * (len(chain) - 1 - cfg["min_repeats"])), "levels beyond the minimum")
            conf.add_if(ctx.progress.has_telemetry and transitions == 0, "no_progress", 0.10, "no state transition during the recursion")
            conf.add_if(ctx.progress.has_telemetry and transitions > 0, "progress_observed", -0.15, "state changed between levels")
            result.findings.append(
                self.finding(
                    ctx,
                    cfg,
                    summary=f"'{agent}' re-entered itself {len(chain) - 1} time(s) on the same task",
                    confidence=conf,
                    span_ids=span_ids,
                    attempt_count=len(chain),
                    evidence=[
                        Evidence("nesting", f"agent '{agent}' nested {len(chain)} levels deep", span_ids),
                        Evidence("task", f"task fingerprint {short(tasks[0])} is identical at every level"),
                        Evidence("progress", f"{transitions} meaningful state transition(s) during the recursion"),
                    ],
                    root_cause=(
                        f"'{agent}' delegates the same task back to itself instead of finishing or returning, so every "
                        "level repeats the work above it."
                    ),
                    responsible=f"{agent}: self-invocation (tool or handoff that targets itself)",
                    avoidable=[AvoidableSpan(chain[1].span_id, 1.0, "all", "first re-entry onward repeats the same task")],
                    metrics={"agent": agent, "recursion_depth": len(chain), "task_fingerprint": tasks[0]},
                    baseline="Baseline: the agent runs the task once; everything from its first re-entry onward is avoidable.",
                    key=outer,
                )
            )
        return result

    def remediate(self, finding: Finding) -> list[Remediation]:
        agent = finding.metrics.get("agent", "the agent")
        return [
            Remediation(
                title="Guard against re-entering the same task",
                description=(
                    f"Track (agent, task hash) on the call stack. If '{agent}' is asked to do a task it is already "
                    "doing, return the partial result and a clear stop reason instead of recursing."
                ),
                example_code=(
                    "import contextvars, hashlib\n\n"
                    "_active = contextvars.ContextVar('active_tasks', default=frozenset())\n\n"
                    "def run_agent(agent, task):\n"
                    "    key = (agent.name, hashlib.sha256(task.encode()).hexdigest())\n"
                    "    if key in _active.get():\n"
                    "        return {'status': 'stopped', 'reason': 'recursion on identical task'}\n"
                    "    token = _active.set(_active.get() | {key})\n"
                    "    try:\n"
                    "        return agent.run(task)\n"
                    "    finally:\n"
                    "        _active.reset(token)\n"
                ),
                expected_impact=f"Stops the chain at depth 1; removes {max((finding.attempt_count or 1) - 1, 0)} nested level(s).",
                validation_steps=[
                    "Replay the task and confirm the agent appears once on the call stack.",
                    "Confirm legitimate decomposition (different task hashes) still recurses.",
                ],
            )
        ]


class MultiAgentPingPong(Rule):
    rule_id = "AEI-006"
    name = "Multi-agent ping-pong"
    severity = "high"
    description = (
        "Agents hand the same task back and forth, or one agent re-delegates the same task to the same child "
        "again and again, with no new requirement and no change in task state."
    )
    detection_logic = (
        "Extract delegations (explicit delegation events, plus agent_run spans nested under another agent). "
        "Group by (parent agent, child agent, task fingerprint); a group is flagged when at least min_repeats "
        "delegations exist and at least min_repeats - 1 of the repeats produced no meaningful state transition "
        "in their window. Separately, strictly alternating A->B, B->A delegations of the same task, "
        "min_bounces or more in a row, are flagged as ping-pong. A changed task fingerprint or an observed "
        "state transition means progress and is not flagged."
    )
    required_telemetry = (
        "delegation events, or nested agent_run spans with agent_name",
        "task_fingerprint on delegations (or on the child agent_run)",
        "state_fingerprint or tool_result_fingerprint (to observe progress; without it confidence drops)",
    )
    defaults: dict[str, Any] = {"min_repeats": 3, "min_bounces": 4, "require_task_fingerprint": True}
    confidence_model = (
        "Base 0.50. Plus 0.20 for an identical task fingerprint, 0.15 when no repeat made observable progress, "
        "0.10 when child results are identical, 0.10 when task state is unchanged, up to 0.15 for repeats beyond "
        "the minimum. Minus 0.15 when progress cannot be observed at all."
    )
    false_positive_notes = (
        "Re-delegating the same task is legitimate when requirements change; a new task fingerprint is treated as new work.",
        "If the external corpus changed between cycles, new results appear as state transitions and the repeat is not flagged.",
        "Without progress telemetry (state or result fingerprints) the rule still flags identical repeated delegations, at lower confidence.",
    )
    remediation_summary = "Make the orchestrator state-aware: record what each child already returned and refuse identical re-delegation."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        delegations = [
            d for d in ctx.delegations if d.parent_agent and d.child_agent and d.parent_agent != d.child_agent
        ]
        if not delegations:
            result.coverage = COVERAGE_NOT_APPLICABLE
            result.note = "no delegations between distinct agents"
            return result
        consumed: set[int] = set()
        self._ping_pong(ctx, cfg, delegations, consumed, result)

        groups: dict[tuple[str, str, str | None], list[Delegation]] = defaultdict(list)
        for d in delegations:
            if id(d) not in consumed:
                groups[(d.parent_agent or "", d.child_agent or "", d.task_fingerprint)].append(d)
        for (parent, child, task_fp), members in groups.items():
            if len(members) < cfg["min_repeats"]:
                continue
            members.sort(key=lambda d: (d.start, d.span_id))
            if task_fp is None:
                if cfg["require_task_fingerprint"]:
                    result.findings.append(
                        self.insufficient(
                            ctx,
                            summary=f"'{parent}' delegated to '{child}' {len(members)} times; task identity is unknown",
                            missing=["task_fingerprint on delegations"],
                            span_ids=[m.span_id for m in members],
                            key=f"{parent}>{child}:nofp",
                            responsible=parent,
                            attempt_count=len(members),
                        )
                    )
                continue
            finding = self._repeated(ctx, cfg, parent, child, task_fp, members, result)
            if finding is not None:
                result.findings.append(finding)
        return result

    # ---- repeated same-direction delegation ------------------------------------------------
    def _repeated(
        self,
        ctx: DetectionContext,
        cfg: dict[str, Any],
        parent: str,
        child: str,
        task_fp: str,
        members: list[Delegation],
        result: RuleResult,
    ) -> Finding | None:
        telemetry = ctx.progress.has_telemetry
        unproductive: list[Delegation] = []
        for index in range(1, len(members)):
            transitions = ctx.progress.count_between(members[index - 1].end, members[index].end)
            if not telemetry or transitions == 0:
                unproductive.append(members[index])
        if len(unproductive) < cfg["min_repeats"] - 1:
            result.legitimate.append(
                {
                    "rule_id": self.rule_id,
                    "span_ids": [m.span_id for m in members],
                    "operation": f"{parent}->{child}",
                    "attempts": len(members),
                    "reason": "repeated delegation produced observable progress each time",
                }
            )
            return None
        results = [m.result_fingerprint for m in members]
        states = [m.state_fingerprint for m in members]
        results_same = all(results) and len(set(results)) == 1
        states_same = all(states) and len(set(states)) == 1
        conf = ConfidenceBuilder(0.50)
        conf.add("identical_task", 0.20, f"task fingerprint {short(task_fp)} identical on every delegation")
        conf.add_if(telemetry, "no_progress", 0.15, "no state transition in any repeated cycle")
        conf.add_if(not telemetry, "progress_unobservable", -0.15, "no state or result fingerprints to observe progress")
        conf.add_if(results_same, "identical_results", 0.10, "child results identical")
        conf.add_if(states_same, "unchanged_state", 0.10, "task state fingerprint unchanged across delegations")
        conf.add("repeats", min(0.15, 0.05 * (len(unproductive) - (cfg["min_repeats"] - 1))), "repeats beyond the minimum")
        avoidable = self._subtree_avoidable(ctx, unproductive, "repeated delegation of an identical task with no progress")
        evidence = [
            Evidence("delegations", f"'{parent}' delegated task {short(task_fp)} to '{child}' {len(members)} times", [m.span_id for m in members]),
            Evidence("progress", f"{len(unproductive)} of {len(members) - 1} repeat(s) produced no meaningful state transition"),
        ]
        if states_same:
            evidence.append(Evidence("state", "task state fingerprint identical after every cycle"))
        if results_same:
            evidence.append(Evidence("results", "child results identical on every cycle"))
        return self.finding(
            ctx,
            cfg,
            summary=f"'{parent}' re-delegated the same task to '{child}' {len(members)} times without progress",
            confidence=conf,
            span_ids=[sid for m in members for sid in ([m.span_id] + ([m.child_run_span_id] if m.child_run_span_id else []))],
            attempt_count=len(members),
            evidence=evidence,
            root_cause=(
                f"The orchestration layer in '{parent}' judges each result from '{child}' incomplete and delegates again "
                f"with the same task and no new requirement, and nothing records what '{child}' already returned."
            ),
            responsible=f"{parent}: orchestration / delegation loop",
            avoidable=avoidable,
            metrics={
                "parent_agent": parent,
                "child_agent": child,
                "task_fingerprint": task_fp,
                "delegation_cycles": len(members),
                "repeated_cycles": len(unproductive),
            },
            baseline="Baseline: the delegation runs once; each repeat with an identical task and no progress is avoidable (its whole subtree).",
            key=f"{parent}>{child}:{task_fp}",
        )

    # ---- strict alternation ----------------------------------------------------------------
    def _ping_pong(
        self,
        ctx: DetectionContext,
        cfg: dict[str, Any],
        delegations: list[Delegation],
        consumed: set[int],
        result: RuleResult,
    ) -> None:
        pairs = {frozenset((d.parent_agent, d.child_agent)) for d in delegations}
        for pair in pairs:
            sequence = sorted(
                (d for d in delegations if frozenset((d.parent_agent, d.child_agent)) == pair),
                key=lambda d: (d.start, d.span_id),
            )
            if len(pair) != 2 or len(sequence) < cfg["min_bounces"]:
                continue
            runs: list[list[Delegation]] = [[sequence[0]]]
            for d in sequence[1:]:
                last = runs[-1][-1]
                if (d.parent_agent, d.child_agent) == (last.child_agent, last.parent_agent):
                    runs[-1].append(d)
                else:
                    runs.append([d])
            for run in runs:
                if len(run) < cfg["min_bounces"]:
                    continue
                by_direction: dict[tuple[str | None, str | None], set[str | None]] = defaultdict(set)
                for d in run:
                    by_direction[(d.parent_agent, d.child_agent)].add(d.task_fingerprint)
                if any(None in tasks for tasks in by_direction.values()):
                    continue  # left to the grouped check, which reports insufficient evidence
                if any(len(tasks) > 1 for tasks in by_direction.values()):
                    result.legitimate.append(
                        {
                            "rule_id": self.rule_id,
                            "span_ids": [d.span_id for d in run],
                            "operation": " <-> ".join(sorted(str(p) for p in pair)),
                            "attempts": len(run),
                            "reason": "agents exchange changing tasks (a real conversation)",
                        }
                    )
                    continue
                transitions = ctx.progress.count_between(run[0].end, run[-1].end)
                telemetry = ctx.progress.has_telemetry
                if telemetry and transitions > 0:
                    continue
                a, b = sorted(str(p) for p in pair)
                conf = ConfidenceBuilder(0.55)
                conf.add("repeating_requests", 0.20, "each direction repeats one task fingerprint")
                conf.add_if(telemetry, "no_progress", 0.10, "no state transition during the exchange")
                conf.add_if(not telemetry, "progress_unobservable", -0.15, "progress cannot be observed")
                conf.add("bounces", min(0.15, 0.05 * (len(run) - cfg["min_bounces"])), "bounces beyond the minimum")
                for d in run:
                    consumed.add(id(d))
                result.findings.append(
                    self.finding(
                        ctx,
                        cfg,
                        summary=f"'{a}' and '{b}' handed the same tasks back and forth {len(run)} times",
                        confidence=conf,
                        span_ids=[d.span_id for d in run],
                        attempt_count=len(run),
                        evidence=[
                            Evidence("alternation", f"{len(run)} strictly alternating delegations between '{a}' and '{b}'", [d.span_id for d in run]),
                            Evidence("progress", f"{transitions} meaningful state transition(s) after the first exchange"),
                        ],
                        root_cause=(
                            f"'{a}' and '{b}' each treat the other's reply as a reason to delegate again, and neither "
                            "has a stop condition tied to task state."
                        ),
                        responsible=f"delegation protocol between {a} and {b}",
                        avoidable=self._subtree_avoidable(ctx, run[2:], "ping-pong exchange beyond the first round trip"),
                        metrics={"agents": [a, b], "delegation_cycles": len(run), "repeated_cycles": len(run) - 2},
                        baseline="Baseline: one request and one reply; later bounces of the same tasks are avoidable.",
                        key=f"pingpong:{a}<>{b}:{run[0].span_id}",
                    )
                )

    @staticmethod
    def _subtree_avoidable(ctx: DetectionContext, delegations: list[Delegation], basis: str) -> list[AvoidableSpan]:
        spans: list[str] = []
        for d in delegations:
            spans.extend(ctx.usage_spans(d.subtree_span_ids))
        return [AvoidableSpan(s, 1.0, "all", basis) for s in dict.fromkeys(spans)]

    def remediate(self, finding: Finding) -> list[Remediation]:
        parent = finding.metrics.get("parent_agent") or " / ".join(finding.metrics.get("agents", ["orchestrator"]))
        child = finding.metrics.get("child_agent", "the child agent")
        repeats = finding.metrics.get("repeated_cycles", 0)
        return [
            Remediation(
                title="Make delegation state-aware and idempotent",
                description=(
                    "Record each (agent, task hash) the orchestrator has already delegated and the result it got. "
                    "Before delegating again, require that the task has changed or the previous result was rejected "
                    "for a stated reason. Otherwise reuse the stored result or stop with a clear reason."
                ),
                example_code=(
                    "import hashlib\n\n"
                    "class Delegations:\n"
                    "    def __init__(self, max_repeats=1):\n"
                    "        self.done = {}\n"
                    "        self.max_repeats = max_repeats\n\n"
                    "    def delegate(self, agent, task, requirements, run):\n"
                    "        key = (agent, hashlib.sha256((task + '|' + requirements).encode()).hexdigest())\n"
                    "        entry = self.done.setdefault(key, {'count': 0, 'result': None})\n"
                    "        if entry['count'] >= self.max_repeats:\n"
                    "            return entry['result']  # same task, same requirements: reuse, do not re-run\n"
                    "        entry['count'] += 1\n"
                    "        entry['result'] = run(agent, task, requirements)\n"
                    "        return entry['result']\n"
                ),
                expected_impact=(
                    f"Removes {repeats} repeated delegation cycle(s) from '{parent}' to '{child}', "
                    "including the retrieval, processing and replayed context inside each."
                ),
                validation_steps=[
                    "Replay the workflow and confirm each (agent, task) pair is delegated once unless requirements change.",
                    "Confirm that adding a genuinely new requirement still triggers a fresh delegation.",
                    "Re-run agent-efficiency-inspector analyze and confirm AEI-006 no longer appears.",
                ],
            )
        ]
