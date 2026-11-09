"""Generous bounds that catch accidental quadratic behaviour, not micro-benchmarks."""

from __future__ import annotations

import time

import pytest

from benchmarks.run_benchmarks import _large_trace
from manoj_agent_efficiency_inspector.analysis import Analyzer, make_pipeline
from manoj_agent_efficiency_inspector.config import Settings
from manoj_agent_efficiency_inspector.monitoring import LiveMonitor

pytestmark = pytest.mark.performance


def test_ingest_and_analyze_five_thousand_events_in_seconds():
    settings = Settings()
    events = _large_trace(2500)
    start = time.perf_counter()
    bundle = make_pipeline(settings).build_bundles(events, source="memory")[0]
    analysis = Analyzer(settings).analyze_bundle(bundle)
    elapsed = time.perf_counter() - start
    assert len(analysis.graph) == len(events) == 5001
    assert elapsed < 10, f"{elapsed:.2f}s for {len(events)} events"


def test_cost_per_event_does_not_explode_with_trace_size():
    settings = Settings()

    def per_event(steps):
        events = _large_trace(steps)
        start = time.perf_counter()
        bundle = make_pipeline(settings).build_bundles(events, source="memory")[0]
        Analyzer(settings).analyze_bundle(bundle)
        return (time.perf_counter() - start) / len(events)

    small, large = per_event(300), per_event(2400)  # 8x more events
    assert large < small * 6, f"per-event cost grew {large / small:.1f}x for 8x the events"


def test_live_monitor_keeps_up_with_a_stream():
    events = sorted(_large_trace(300), key=lambda e: e["timestamp"])
    monitor = LiveMonitor(Settings())
    start = time.perf_counter()
    for index in range(0, len(events), 10):
        monitor.ingest(events[index : index + 10])
    monitor.finalize_all()
    assert time.perf_counter() - start < 20
