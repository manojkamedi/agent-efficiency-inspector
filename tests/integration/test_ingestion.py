from __future__ import annotations

import json

import pytest

from agent_efficiency_inspector.analysis import analyze_path
from agent_efficiency_inspector.ingestion import (
    EventPipeline,
    IngestError,
    ingest_file,
    ingest_path,
)
from agent_efficiency_inspector.normalization import DataQuality
from agent_efficiency_inspector.testing import TraceBuilder


def small_trace(trace_id="t1"):
    b = TraceBuilder(trace_id, workflow_id="wf")
    with b.agent_run("a"):
        b.llm("a", input_tokens=100, output_tokens=10)
        b.tool("a", "x", {"q": 1}, result={"r": 1})
    return b


def test_canonical_json_document(tmp_path):
    path = small_trace().write(tmp_path / "t.json")
    result = ingest_file(path, EventPipeline())
    assert result.adapter == "canonical" and len(result.traces) == 1 and len(result.traces[0].events) == 3


def test_jsonl_events_json_array_and_multi_trace_document(tmp_path):
    events = small_trace().events + small_trace("t2").events
    (tmp_path / "e.jsonl").write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    (tmp_path / "e.json").write_text(json.dumps(events), encoding="utf-8")
    (tmp_path / "multi.json").write_text(json.dumps({"traces": [small_trace("a").document(), small_trace("b").document()]}), encoding="utf-8")
    assert sorted(b.trace_id for b in ingest_file(tmp_path / "e.jsonl", EventPipeline()).traces) == ["t1", "t2"]
    assert len(ingest_file(tmp_path / "e.json", EventPipeline()).traces) == 2
    assert sorted(b.trace_id for b in ingest_file(tmp_path / "multi.json", EventPipeline()).traces) == ["a", "b"]


def test_jsonl_saved_with_json_extension_still_loads(tmp_path):
    (tmp_path / "lines.json").write_text("\n".join(json.dumps(e) for e in small_trace().events), encoding="utf-8")
    assert len(ingest_file(tmp_path / "lines.json", EventPipeline()).traces[0].events) == 3


def test_top_level_defaults_apply_to_events_without_them(tmp_path):
    doc = {"trace_id": "t9", "workflow_id": "wf9", "events": [{"span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"}]}
    (tmp_path / "d.json").write_text(json.dumps(doc), encoding="utf-8")
    bundle = ingest_file(tmp_path / "d.json", EventPipeline()).traces[0]
    assert bundle.trace_id == "t9" and bundle.events[0].workflow_id == "wf9"


def test_identical_duplicates_are_dropped_and_counted(tmp_path):
    events = small_trace().events
    (tmp_path / "dup.json").write_text(json.dumps(events + events[:2]), encoding="utf-8")
    bundle = ingest_file(tmp_path / "dup.json", EventPipeline()).traces[0]
    assert len(bundle.events) == 3 and bundle.quality.duplicates_dropped == 2


def test_conflicting_duplicates_keep_the_first_and_fill_gaps(tmp_path):
    first = {"trace_id": "t", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z", "input_tokens": 100}
    later = {**first, "output_tokens": 25, "input_tokens": 999}
    (tmp_path / "c.json").write_text(json.dumps([first, later]), encoding="utf-8")
    bundle = ingest_file(tmp_path / "c.json", EventPipeline()).traces[0]
    event = bundle.events[0]
    assert (event.input_tokens, event.output_tokens) == (100, 25)
    assert bundle.quality.duplicates_merged == 1 and any("conflicting duplicate" in n for n in bundle.quality.notes)


def test_invalid_events_and_bad_lines_are_counted_not_fatal(tmp_path):
    good = small_trace().events
    bad_event = {"trace_id": "t1", "span_id": "bad", "event_type": "llm_call"}  # no timestamp
    lines = [json.dumps(e) for e in good] + ["{not json", json.dumps(bad_event), ""]
    (tmp_path / "m.jsonl").write_text("\n".join(lines), encoding="utf-8")
    result = ingest_file(tmp_path / "m.jsonl", EventPipeline())
    bundle = result.traces[0]
    assert len(bundle.events) == 3
    # the bundle reports its own invalid event plus the file-level bad line; the file reports only the bad line
    assert bundle.quality.invalid_events == 2 and result.quality.invalid_events == 1
    notes = " ".join(bundle.quality.notes)
    assert "invalid JSON on line" in notes and "timestamp" in notes


def test_extreme_values_skip_the_event_not_the_file(tmp_path):
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=1, output_tokens=1)
    base = b.events[-1]
    bad = [
        {**base, "span_id": "huge", "timestamp": 10**30},
        {**base, "span_id": "inf", "timestamp": float("inf")},
        {**base, "span_id": "surrogate", "prompt_text": "PRIVATE \ud800"},
    ]
    path = tmp_path / "t.json"
    path.write_text(json.dumps([*bad, *b.events]), encoding="utf-8")
    bundle = ingest_file(path, EventPipeline()).traces[0]
    assert len(bundle.events) == len(b.events)
    assert bundle.quality.invalid_events == 3
    assert not any("PRIVATE" in note for note in bundle.quality.notes)


@pytest.mark.parametrize(
    "bad",
    [
        {"trace_id": "\ud800"},
        {"span_id": "\ud800"},
        {"agent_name": "a\ud800"},
        {"task_state": "\ud800"},
        {"document_ids": ["\ud800"]},
        {"consumed_fingerprints": ["\ud800"]},
        {"prompt_segments": [{"kind": "user", "fingerprint": "\ud800"}]},
        {"attributes": {"k": "\ud800"}},
        {"attributes": {"\ud800": "v"}},
    ],
)
def test_invalid_unicode_in_retained_strings_skips_the_event(bad):
    event = {"trace_id": "t", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"}
    quality = DataQuality()
    assert EventPipeline().process_one({**event, **bad}, quality, source=None, seq=0) is None
    assert quality.invalid_events == 1
    "".join(quality.notes).encode("utf-8")
    assert EventPipeline().process_one({**event, "agent_name": "Zoë 🤖"}, quality, source=None, seq=0).agent_name == "Zoë 🤖"


def test_naive_timestamps_are_assumed_utc_and_noted(tmp_path):
    event = {"trace_id": "t", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00"}
    (tmp_path / "n.json").write_text(json.dumps([event]), encoding="utf-8")
    bundle = ingest_file(tmp_path / "n.json", EventPipeline()).traces[0]
    assert bundle.quality.naive_timestamps == 1
    assert bundle.events[0].timestamp.isoformat() == "2026-01-15T10:00:00+00:00"


def test_events_are_sorted_by_time_regardless_of_file_order(tmp_path):
    events = list(reversed(small_trace().events))
    (tmp_path / "r.json").write_text(json.dumps(events), encoding="utf-8")
    bundle = ingest_file(tmp_path / "r.json", EventPipeline()).traces[0]
    assert [e.timestamp for e in bundle.events] == sorted(e.timestamp for e in bundle.events)


def test_directory_batch_and_empty_directory(tmp_path, settings):
    small_trace("a").write(tmp_path / "a.json")
    small_trace("b").write(tmp_path / "sub" / "b.json")
    assert len(ingest_path(tmp_path)) == 2
    assert len(analyze_path(tmp_path, settings).analyses) == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(IngestError):
        ingest_path(empty)
    with pytest.raises(IngestError):
        ingest_path(tmp_path / "missing.json")


def test_disabling_validation_still_normalizes(tmp_path):
    path = small_trace().write(tmp_path / "t.json")
    assert len(ingest_file(path, EventPipeline(validate=False)).traces[0].events) == 3
