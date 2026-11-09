"""Regenerate synthetic traces and ground truth.

    python -m benchmarks.generate_traces

Writes benchmarks/synthetic_traces/<scenario>.json, benchmarks/ground_truth/<scenario>.json,
benchmarks/scenarios/index.json and the four traces under examples/. Output is
deterministic: a virtual clock and content hashes mean two runs are byte-identical.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .scenarios import all_scenarios

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT.parent / "examples"
EXAMPLE_MAP = {
    "normal_success": "normal_execution.json",
    "multi_agent_research_loop": "multi_agent_research_loop.json",
    "retry_multiplication": "retry_multiplication.json",
    "context_inflation": "context_inflation.json",
}


def main() -> int:
    traces = ROOT / "synthetic_traces"
    truth = ROOT / "ground_truth"
    for directory in (traces, truth):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True)
    index = []
    for scenario in all_scenarios():
        scenario.builder.write(traces / f"{scenario.name}.json", scenario.description)
        (truth / f"{scenario.name}.json").write_text(json.dumps(scenario.truth(), indent=2) + "\n", encoding="utf-8", newline="\n")
        index.append({"scenario": scenario.name, "category": scenario.category, "description": scenario.description})
    (ROOT / "scenarios" / "index.json").write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8", newline="\n")
    EXAMPLES.mkdir(exist_ok=True)
    for name, target in EXAMPLE_MAP.items():
        shutil.copyfile(traces / f"{name}.json", EXAMPLES / target)
    print(f"wrote {len(index)} scenario(s) to {traces} and {truth}; refreshed {len(EXAMPLE_MAP)} example(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
