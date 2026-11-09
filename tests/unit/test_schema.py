from __future__ import annotations

import copy
import json
import random
from pathlib import Path

from benchmarks.scenarios import all_scenarios
from manoj_agent_efficiency_inspector.schema import EventValidator, SchemaValidator, load_schema
from manoj_agent_efficiency_inspector.schema.validation import SCHEMA_FILES


def test_all_schemas_are_valid_json_schema():
    for name in SCHEMA_FILES:
        SchemaValidator(name)  # runs Draft 2020-12 check_schema


def test_top_level_schema_copies_match_the_package(project_root: Path):
    for name, filename in SCHEMA_FILES.items():
        shipped = json.loads((project_root / "schemas" / filename).read_text(encoding="utf-8"))
        assert shipped == load_schema(name), f"schemas/{filename} is out of sync; run `manoj-inspector schema --out schemas`"


def test_benchmark_events_validate():
    validator = SchemaValidator("event")
    for scenario in all_scenarios():
        for event in scenario.builder.events:
            assert validator.errors(event) == [], (scenario.name, event["span_id"])


def test_invalid_events_are_rejected_with_readable_errors():
    validator = EventValidator()
    base = {"trace_id": "t", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"}
    assert validator.errors(base) == []
    cases = [
        {k: v for k, v in base.items() if k != "trace_id"},
        {**base, "event_type": "banana"},
        {**base, "input_tokens": -1},
        {**base, "input_tokens": "12"},
        {**base, "retry_layer": "sideways"},
        {**base, "prompt_segments": [{"kind": "system"}]},
        {**base, "execution_attempt": 0},
    ]
    for case in cases:
        assert validator.errors(case), case


def _mutate(rng: random.Random, event: dict) -> dict:
    mutated = copy.deepcopy(event)
    key = rng.choice(list(mutated))
    junk = [None, True, False, -1, 0, 1, 2.5, "", "x", "1.0", [], {}, [1], {"a": 1}, ["a"], [{"fingerprint": "f"}], "completed", "llm_call"]
    action = rng.random()
    if action < 0.2:
        del mutated[key]
    elif action < 0.9:
        mutated[key] = rng.choice(junk)
    else:
        mutated[rng.choice(["input_tokens", "retry_layer", "status", "prompt_segments", "document_ids", "attributes", "task_completion_status", "execution_attempt"])] = rng.choice(junk)
    return mutated


def test_fast_path_never_accepts_what_the_full_schema_rejects():
    """Soundness fuzz: quick_check(x) must imply the JSON Schema accepts x."""
    rng = random.Random(20260109)
    validator = EventValidator()
    corpus = [e for s in all_scenarios() for e in s.builder.events]
    accepted_quick = 0
    for _ in range(6000):
        candidate = _mutate(rng, rng.choice(corpus))
        if validator.quick_check(candidate):
            accepted_quick += 1
            assert validator.full_errors(candidate) == [], candidate
    assert accepted_quick > 500  # the fuzz must exercise the accepting branch too


def test_fast_path_accepts_every_valid_benchmark_event():
    validator = EventValidator()
    assert all(validator.quick_check(e) for s in all_scenarios() for e in s.builder.events)
