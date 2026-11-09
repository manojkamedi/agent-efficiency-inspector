"""Nested retry reconstruction from the span hierarchy.

Attempts are identified only from explicit telemetry, never guessed from "looks similar":

* events sharing an ``operation_id`` (a retry wrapper stamped them as one logical operation),
* sibling events carrying ``execution_attempt``,
* sibling ``http_request`` events with the same request fingerprint (transport attempts).

Nesting uses the span tree. An operation-like span is a *nested attempt* of its nearest
operation-like ancestor when both share an ``operation_id``, when the child is an
``http_request`` beneath an LLM/tool/retrieval span, or when both carry the same input
fingerprint and event type (a framework retry wrapper).

Underlying attempts are counted from the leaves up, so the result reflects the requests
that actually happened, not the product of configured retry limits.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..schema.models import OPERATION_TYPES, CanonicalEvent, EventType
from .execution_graph import ExecutionGraph


@dataclass
class RetryGroup:
    """Two or more sibling attempts of the same logical operation at one layer."""

    layer: str
    events: list[CanonicalEvent]


@dataclass
class RetryTree:
    """One top-level logical operation and everything that ran underneath it."""

    root_members: list[CanonicalEvent]
    attempts: int
    layer_attempts: dict[str, int]
    span_ids: list[str]
    nodes: list[CanonicalEvent] = field(default_factory=list)
    groups: list[RetryGroup] = field(default_factory=list)

    @property
    def retrying_layers(self) -> list[str]:
        return sorted(layer for layer, n in self.layer_attempts.items() if n > 1)

    @property
    def explicit_members(self) -> bool:
        return any(m.operation_id or m.execution_attempt for m in self.root_members)


@dataclass
class RetryReconstruction:
    trees: list[RetryTree]
    total_attempts: int
    logical_operations: int

    @property
    def amplification_ratio(self) -> float | None:
        """Retry Amplification Ratio: underlying attempts / unique logical operations."""
        if self.logical_operations == 0:
            return None
        return self.total_attempts / self.logical_operations

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_attempts": self.total_attempts,
            "logical_operations": self.logical_operations,
            "amplification_ratio": self.amplification_ratio,
        }


def layer_of(event: CanonicalEvent) -> str:
    if event.retry_layer:
        return event.retry_layer
    return "transport" if event.event_type is EventType.HTTP_REQUEST else "application"


def _input_fp(event: CanonicalEvent) -> str | None:
    return event.tool_arguments_fingerprint or event.prompt_fingerprint


def same_logical_operation(parent: CanonicalEvent, child: CanonicalEvent) -> bool:
    if parent.operation_id and child.operation_id:
        return parent.operation_id == child.operation_id
    if child.event_type is EventType.HTTP_REQUEST and parent.event_type in OPERATION_TYPES:
        return True
    fp_parent, fp_child = _input_fp(parent), _input_fp(child)
    return bool(fp_parent and fp_parent == fp_child and parent.event_type is child.event_type)


def _top_level_key(event: CanonicalEvent) -> tuple[Any, ...]:
    if event.operation_id:
        return ("op", event.operation_id)
    if event.event_type is EventType.HTTP_REQUEST:
        return ("http", event.parent_span_id, event.tool_arguments_fingerprint)
    if event.execution_attempt is not None:
        return (
            "attempt",
            event.event_type.value,
            event.tool_name or event.model_name,
            layer_of(event),
            event.parent_span_id,
            _input_fp(event),
        )
    return ("single", event.span_id)


def _attempt_order(event: CanonicalEvent) -> tuple[int, Any, int]:
    return (event.execution_attempt or 0, event.timestamp, event.seq)


def _sibling_identity(event: CanonicalEvent) -> tuple[Any, ...]:
    return (event.event_type.value, layer_of(event), _input_fp(event), event.operation_id)


def reconstruct_retries(graph: ExecutionGraph) -> RetryReconstruction:
    ops = [e for e in graph.sorted_events() if e.event_type in OPERATION_TYPES]
    op_ids = {e.span_id for e in ops}
    nested_children: dict[str, list[CanonicalEvent]] = defaultdict(list)
    is_nested: set[str] = set()
    for event in ops:
        ancestor = graph.nearest_ancestor(event.span_id, lambda a: a.span_id in op_ids)
        if ancestor is not None and same_logical_operation(ancestor, event):
            nested_children[ancestor.span_id].append(event)
            is_nested.add(event.span_id)

    # Underlying attempts per node, computed deepest-first so no recursion is needed.
    multiplicity: dict[str, int] = {}
    for event in sorted(ops, key=lambda e: graph.depth(e.span_id), reverse=True):
        kids = nested_children.get(event.span_id, [])
        multiplicity[event.span_id] = sum(multiplicity[k.span_id] for k in kids) if kids else 1

    groups: dict[tuple[Any, ...], list[CanonicalEvent]] = defaultdict(list)
    for event in ops:
        if event.span_id not in is_nested:
            groups[_top_level_key(event)].append(event)

    trees: list[RetryTree] = []
    total_attempts = 0
    for members in groups.values():
        attempts = sum(multiplicity[m.span_id] for m in members)
        total_attempts += attempts
        layer_attempts: Counter[str] = Counter()
        nodes: list[CanonicalEvent] = list(members)
        retry_groups: list[RetryGroup] = []
        if len(members) > 1:
            layer_attempts[layer_of(members[0])] = max(
                layer_attempts[layer_of(members[0])], len(members)
            )
            retry_groups.append(RetryGroup(layer_of(members[0]), sorted(members, key=_attempt_order)))
        stack = list(members)
        while stack:
            node = stack.pop()
            kids = nested_children.get(node.span_id, [])
            if not kids:
                continue
            by_identity: dict[tuple[Any, ...], list[CanonicalEvent]] = defaultdict(list)
            for kid in kids:
                by_identity[_sibling_identity(kid)].append(kid)
            for siblings in by_identity.values():
                layer = layer_of(siblings[0])
                layer_attempts[layer] = max(layer_attempts[layer], len(siblings))
                if len(siblings) > 1:
                    retry_groups.append(RetryGroup(layer, sorted(siblings, key=_attempt_order)))
            nodes.extend(kids)
            stack.extend(kids)
        if attempts > 1 or len(members) > 1:
            ordered = sorted(nodes, key=lambda e: (e.timestamp, e.seq))
            trees.append(
                RetryTree(
                    root_members=sorted(members, key=_attempt_order),
                    attempts=attempts,
                    layer_attempts=dict(layer_attempts),
                    span_ids=[n.span_id for n in ordered],
                    nodes=ordered,
                    groups=retry_groups,
                )
            )
    trees.sort(key=lambda t: t.root_members[0].timestamp)
    return RetryReconstruction(trees, total_attempts, len(groups))
