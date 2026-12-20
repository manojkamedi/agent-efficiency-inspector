"""Delegation extraction: who handed which task to whom, and what that cost."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..schema.models import CanonicalEvent, EventType
from .execution_graph import ExecutionGraph


@dataclass
class Delegation:
    span_id: str
    parent_agent: str | None
    child_agent: str | None
    task_fingerprint: str | None
    start: datetime
    end: datetime
    explicit: bool
    child_run_span_id: str | None = None
    result_fingerprint: str | None = None
    state_fingerprint: str | None = None
    subtree_span_ids: list[str] = field(default_factory=list)


def _first_not_none(*values: str | None) -> str | None:
    for value in values:
        if value:
            return value
    return None


def extract_delegations(graph: ExecutionGraph) -> list[Delegation]:
    """Explicit ``delegation`` events first, then implicit parent->child agent runs.

    An implicit delegation is an ``agent_run`` span that has an ``agent_run`` ancestor and
    is not already the child run of an explicit delegation. Runs an adapter marked
    ``background_run`` (the framework started them) or ``starter_unknown`` are skipped: nothing
    shows that an agent handed them a task.
    """
    out: list[Delegation] = []
    claimed_runs: set[str] = set()

    for event in graph.by_type(EventType.DELEGATION):
        parent_agent = event.agent_name or graph.agent_of(event)
        child = event.target_agent_name
        below = graph.descendants(event.span_id)
        runs = [e for e in below if e.event_type is EventType.AGENT_RUN]
        run = next((r for r in runs if child is None or r.agent_name == child), None)
        if run is None and event.parent_span_id:
            siblings = [
                s
                for s in graph.children(event.parent_span_id)
                if s.event_type is EventType.AGENT_RUN
                and s.span_id not in claimed_runs
                and s.timestamp >= event.timestamp
                and (child is None or s.agent_name == child)
            ]
            run = siblings[0] if siblings else None
        subtree: dict[str, CanonicalEvent] = {event.span_id: event}
        for node in below:
            subtree[node.span_id] = node
        if run is not None:
            claimed_runs.add(run.span_id)
            for node in graph.descendants(run.span_id, include_self=True):
                subtree[node.span_id] = node
        nodes = list(subtree.values())
        out.append(
            Delegation(
                span_id=event.span_id,
                parent_agent=parent_agent,
                child_agent=child or (run.agent_name if run else None),
                task_fingerprint=_first_not_none(
                    event.task_fingerprint, run.task_fingerprint if run else None
                ),
                start=event.timestamp,
                end=max(n.end_or_start for n in nodes),
                explicit=True,
                child_run_span_id=run.span_id if run else None,
                result_fingerprint=_first_not_none(
                    event.output_fingerprint,
                    event.tool_result_fingerprint,
                    run.output_fingerprint if run else None,
                ),
                state_fingerprint=_first_not_none(
                    event.state_fingerprint, run.state_fingerprint if run else None
                ),
                subtree_span_ids=[n.span_id for n in sorted(nodes, key=lambda n: (n.timestamp, n.seq))],
            )
        )

    for run in graph.by_type(EventType.AGENT_RUN):
        unproven = run.attributes.get("background_run") or run.attributes.get("starter_unknown")
        if run.span_id in claimed_runs or unproven:
            continue
        parent_run = graph.nearest_ancestor(run.span_id, lambda a: a.event_type is EventType.AGENT_RUN)
        if parent_run is None:
            continue
        nodes = graph.descendants(run.span_id, include_self=True)
        out.append(
            Delegation(
                span_id=run.span_id,
                parent_agent=parent_run.agent_name,
                child_agent=run.agent_name,
                task_fingerprint=run.task_fingerprint,
                start=run.timestamp,
                end=max(n.end_or_start for n in nodes),
                explicit=False,
                child_run_span_id=run.span_id,
                result_fingerprint=run.output_fingerprint,
                state_fingerprint=run.state_fingerprint,
                subtree_span_ids=[n.span_id for n in nodes],
            )
        )
    out.sort(key=lambda d: (d.start, d.span_id))
    return out
