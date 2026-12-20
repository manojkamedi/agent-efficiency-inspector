"""Generate docs/anti-patterns/*.md from the rule metadata, so the docs cannot drift from the code.

    python scripts/gen_rule_docs.py            # write
    python scripts/gen_rule_docs.py --check    # exit 1 if the committed docs are stale
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from agent_efficiency_inspector.detectors import RULES  # noqa: E402
from agent_efficiency_inspector.schema import Finding  # noqa: E402
from benchmarks.scenarios import all_scenarios  # noqa: E402

DOCS = ROOT / "docs" / "anti-patterns"
TAXONOMY = {
    "AEI-001": "Repeated attempts with unchanged inputs and outcomes",
    "AEI-002": "Repeated parent-child execution patterns",
    "AEI-003": "Repeated tool argument fingerprints",
    "AEI-004": "Repeated prompt segments across calls",
    "AEI-005": "Repeated correction attempts without improvement",
    "AEI-006": "Repeated delegation between agents",
    "AEI-007": "Nested retry layers and underlying request counts",
    "AEI-008": "Repeated schema failures without meaningful correction",
    "AEI-009": "Repeated planning without observable progress",
    "AEI-010": "Execution continuing after completion signals",
    "AEI-011": "Reprocessing unchanged large tool outputs",
    "AEI-012": "Repeated transport attempts beneath application-level instrumentation",
    "AEI-013": "Cached conversations processed again after the cache was lost",
}


def demonstrations() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for scenario in all_scenarios():
        for rule_id in {e["rule_id"] for e in scenario.expected} | set(scenario.expected_insufficient):
            found.setdefault(rule_id, []).append(scenario.name)
    return found


def render(rule_id: str, demos: dict[str, list[str]]) -> str:
    rule = RULES[rule_id]
    sample = Finding(rule_id, rule.name, rule.severity, 0.8, "confirmed", "example", "", attempt_count=4)
    remediation = rule.remediate(sample)
    lines = [
        f"# {rule_id}: {rule.name}",
        "",
        "Generated from the rule's own metadata by `scripts/gen_rule_docs.py`. Edit the rule, not this file.",
        "",
        f"- Taxonomy: {TAXONOMY[rule_id]}",
        f"- Default severity: {rule.severity} (raised one level when avoidable tokens reach the configured share of the trace)",
        "",
        "## What it detects",
        "",
        rule.description,
        "",
        "## Detection logic",
        "",
        rule.detection_logic,
        "",
        "## Required telemetry",
        "",
        *[f"- {item}" for item in rule.required_telemetry],
        "",
        "If the telemetry is missing, the rule reports `insufficient_evidence` when a suspicious signal exists, "
        "and lists the gap under `rule_coverage`. It does not guess.",
        "",
        "## Configurable thresholds",
        "",
        "Override under `rules." + rule_id + "` in the configuration file. `enabled` and `severity` are always available.",
        "",
        "| Threshold | Default |",
        "|---|---|",
        *[f"| `{key}` | `{value}` |" for key, value in rule.defaults.items()],
        "",
        "## Confidence",
        "",
        rule.confidence_model,
        "",
        "Every finding lists the exact factors applied, with their signed contributions.",
        "",
        "## False-positive considerations",
        "",
        *[f"- {note}" for note in rule.false_positive_notes],
        "",
        "## Remediation",
        "",
        rule.remediation_summary,
        "",
    ]
    for item in remediation:
        lines += [f"### {item.title}", "", item.description, ""]
        if item.example_code:
            lines += ["```python", item.example_code.rstrip(), "```", ""]
        if item.validation_steps:
            lines += ["Validation:", "", *[f"1. {step}" for step in item.validation_steps], ""]
    where = demos.get(rule_id, [])
    lines += ["## Demonstrated and tested by", ""]
    lines += [f"- `benchmarks/synthetic_traces/{name}.json` (ground truth in `benchmarks/ground_truth/{name}.json`)" for name in where] or ["- unit tests only"]
    lines += ["- `tests/unit/test_rules.py` (positive, negative, insufficient-evidence and threshold cases)", ""]
    return "\n".join(lines)


def index(demos: dict[str, list[str]]) -> str:
    lines = [
        "# Anti-pattern catalog",
        "",
        f"{len(RULES)} deterministic rules. Each page lists what the rule needs, how it decides, how confident it is, when it can be wrong, and how to fix it.",
        "",
        "| Rule | Anti-pattern | Detection approach | Severity |",
        "|---|---|---|---|",
    ]
    for rule_id, rule in RULES.items():
        lines.append(f"| [{rule_id}]({rule_id}.md) | {rule.name} | {TAXONOMY[rule_id]} | {rule.severity} |")
    lines += ["", "Run `agent-efficiency-inspector rules list` for the same information, including current thresholds, in your terminal.", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    demos = demonstrations()
    outputs = {DOCS / "README.md": index(demos), **{DOCS / f"{rid}.md": render(rid, demos) for rid in RULES}}
    stale = [p for p, text in outputs.items() if not p.exists() or p.read_text(encoding="utf-8") != text]
    if args.check:
        for path in stale:
            print(f"stale: {path.relative_to(ROOT)}")
        return 1 if stale else 0
    DOCS.mkdir(parents=True, exist_ok=True)
    for path, text in outputs.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {len(outputs)} files to {DOCS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
