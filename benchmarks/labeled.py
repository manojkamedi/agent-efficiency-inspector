"""Score the inspector against RedundancyBench: real agent runs with redundancy labels from people.

    git clone https://github.com/hu-my/RedundancyBench
    python -m benchmarks.labeled RedundancyBench

The benchmark (arXiv:2605.29893, MIT) is not bundled. Both layouts are read: the first release
(``data/domain``) and the revised labels (``data/human_annotation`` in
https://github.com/LiangZhu419/RedundancyBench).

A step is *predicted* redundant only when a finding lists its tool call as avoidable. The labels
mark the call and its result as a pair, so a prediction does too. Steps count across all runs
(micro average), as in the benchmark's own ``evaluate.py``.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agent_efficiency_inspector.analysis import analyze_raw_events
from agent_efficiency_inspector.config import Settings

DOMAINS = ("airline", "retail", "telecom")
LAYOUTS = ("data/domain", "data/human_annotation")
CONFIGS: dict[str, dict[str, dict[str, Any]]] = {
    "defaults": {},
    "min_repeats 3": {"AEI-003": {"min_repeats": 3}},
}


def to_events(messages: list[dict[str, Any]], trace_id: str) -> tuple[list[dict[str, Any]], dict[str, set[int]]]:
    """Raw events for one run, and the message indexes each tool call covers."""
    base = {"trace_id": trace_id, "agent_name": "agent"}
    # Timestamps are missing in the revised release and only order matters, so positions stand in.
    events: list[dict[str, Any]] = [
        {**base, "span_id": "run", "event_type": "agent_run", "timestamp": 1_700_000_000, "end_timestamp": 1_700_000_000 + len(messages)}
    ]
    steps: dict[str, set[int]] = {}
    waiting: dict[str, dict[str, Any]] = {}
    for index, message in enumerate(messages):
        when = 1_700_000_000 + index
        if message["role"] == "assistant":
            usage = message.get("usage") or {}
            events.append({
                **base, "span_id": f"llm-{index}", "parent_span_id": "run", "event_type": "llm_call",
                "timestamp": when, "end_timestamp": when, "usage": usage, "status": "ok",
            })
            for position, call in enumerate(message.get("tool_calls") or []):
                span_id = f"tool-{index}-{position}"
                event = {
                    **base, "span_id": span_id, "parent_span_id": "run", "event_type": "tool_call",
                    "timestamp": when, "tool_name": call["name"], "tool_arguments": call["arguments"],
                }
                events.append(event)
                steps[span_id] = {index}
                waiting[str(call["id"])] = event
        elif message["role"] == "tool" and str(message.get("id")) in waiting:
            event = waiting.pop(str(message["id"]))
            event["end_timestamp"] = when
            steps[event["span_id"]].add(index)
            if message.get("error"):
                event.update(status="error", error_type="ToolError", error_message=str(message.get("content")))
            else:
                event.update(status="ok", tool_result=message.get("content") or "")
    return events, steps


def runs(root: Path) -> Iterator[tuple[str, list[dict[str, Any]], dict[int, str]]]:
    """(domain, messages, {labeled message index: category})."""
    for domain in DOMAINS:
        labels = json.loads((root / domain / "annotation.json").read_text(encoding="utf-8"))
        traces = json.loads((root / domain / "final_traces.json").read_text(encoding="utf-8"))["simulations"]
        by_task: dict[str, list[dict[str, Any]]] = {}
        for trace in traces:
            by_task.setdefault(str(trace["task_id"]), []).append(trace)
        for label in labels:
            candidates = by_task[str(label["task_id"])]
            if len(candidates) != 1:
                raise SystemExit(f"{domain}: task {label['task_id']} is ambiguous ({len(candidates)} runs)")
            marked: dict[int, str] = {}
            for step, kind in zip(label["redundant_step_idx"], label["redundant_step_type"], strict=True):
                for index in step if isinstance(step, list) else [step]:
                    marked[index] = kind.lower().removesuffix(" step")
            yield domain, candidates[0]["messages"], marked


def score(root: Path, overrides: dict[str, dict[str, Any]]) -> dict[str, Any]:
    settings = Settings()
    settings.rule_overrides.update(overrides)
    right = wrong = missed = flagged_runs = total_runs = 0
    found: Counter[str] = Counter()
    labeled: Counter[str] = Counter()
    for number, (domain, messages, marked) in enumerate(runs(root)):
        events, steps = to_events(messages, f"{domain}-{number}")
        analysis = analyze_raw_events(events, settings)[0]
        predicted: set[int] = set()
        for finding in analysis.actionable_findings:
            for span in finding.avoidable:
                predicted |= steps.get(span.span_id, set())
        truth = set(marked)
        right += len(predicted & truth)
        wrong += len(predicted - truth)
        missed += len(truth - predicted)
        labeled.update(marked.values())
        found.update(marked[i] for i in predicted & truth)
        flagged_runs += bool(predicted)
        total_runs += 1
    precision = right / (right + wrong) if right + wrong else None
    recall = right / (right + missed)
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else 0.0
    return {
        "runs": total_runs, "runs_flagged": flagged_runs, "right": right, "wrong": wrong, "missed": missed,
        "precision": precision, "recall": recall, "f1": f1,
        "by_category": {k: [found[k], labeled[k]] for k in sorted(labeled)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Score the inspector against RedundancyBench.")
    parser.add_argument("path", type=Path, help="a clone of the RedundancyBench repository")
    parser.add_argument("--json", action="store_true", help="print the numbers as JSON")
    args = parser.parse_args()
    root = next((args.path / layout for layout in LAYOUTS if (args.path / layout).is_dir()), None)
    if root is None:
        raise SystemExit(f"{args.path}: neither {' nor '.join(LAYOUTS)} found")
    results = {name: score(root, overrides) for name, overrides in CONFIGS.items()}
    if args.json:
        print(json.dumps(results, indent=2))
        return
    for name, r in results.items():
        precision = "n/a" if r["precision"] is None else f"{r['precision']:.3f}"
        print(f"{name}: precision {precision}, recall {r['recall']:.3f}, F1 {r['f1']:.3f}")
        print(f"  steps right {r['right']}, wrong {r['wrong']}, missed {r['missed']}; runs flagged {r['runs_flagged']} of {r['runs']}")
        print("  found by category: " + ", ".join(f"{k} {a}/{b}" for k, (a, b) in r["by_category"].items()))


if __name__ == "__main__":
    main()
