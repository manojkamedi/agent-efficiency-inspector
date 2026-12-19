"""Live monitoring: incremental graphs, provisional findings, alerts, finalization.

The monitor reuses the offline pipeline and analyzer unchanged. Between events it keeps one
``ExecutionGraph`` per trace and re-runs the deterministic rules when enough new events have
arrived. Findings stay ``provisional`` while a trace is open. They can become ``confirmed``
only when the trace is finalized AND looks complete (a root span, no orphan spans, a
terminated root). An idle trace that never completes is finalized as incomplete and its
findings stay provisional: an unfinished execution is never reported as a confirmed loop.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ..analysis.analyzer import Analyzer, TraceAnalysis
from ..config.settings import Settings
from ..graph import ExecutionGraph
from ..ingestion.pipeline import EventPipeline, merge_duplicate
from ..logging_utils import event as log_event
from ..normalization import DataQuality, Normalizer
from ..schema.findings import STATUS_INSUFFICIENT, Finding
from .alerts import Alert, AlertSink

log = logging.getLogger(__name__)


@dataclass
class TraceState:
    trace_id: str
    graph: ExecutionGraph
    quality: DataQuality = field(default_factory=DataQuality)
    last_event_at: float = 0.0
    finalized_at: float | None = None
    events_since_eval: int = 0
    event_count: int = 0
    emitted: dict[str, tuple[float, str]] = field(default_factory=dict)
    ingest_clock: dict[str, float] = field(default_factory=dict)
    last_analysis: TraceAnalysis | None = None
    dropped_events: int = 0

    @property
    def finalized(self) -> bool:
        return self.finalized_at is not None


class LiveMonitor:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        sinks: Iterable[AlertSink] = (),
        clock: Callable[[], float] = time.monotonic,
        perf: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.settings = settings or Settings()
        self.analyzer = Analyzer(self.settings)
        self.pipeline = EventPipeline(Normalizer(self.settings.normalizer))
        self.sinks = list(sinks)
        self._clock = clock
        self._perf = perf
        self._states: dict[str, TraceState] = {}
        self._seq = 0
        self._lock = threading.RLock()
        self.global_quality = DataQuality()
        self.alerts_emitted = 0

    # ---- ingestion ---------------------------------------------------------------------
    def ingest(self, raw_events: Iterable[Mapping[str, Any]], *, source: str = "live", flush: bool = False) -> list[Alert]:
        """Normalize and add events, then evaluate any trace that is due. Returns new alerts."""
        alerts: list[Alert] = []
        touched: dict[str, TraceState] = {}
        with self._lock:
            for raw in raw_events:
                self._seq += 1
                event = self.pipeline.process_one(raw, self.global_quality, source=source, seq=self._seq)
                if event is None:
                    continue
                state = self._states.get(event.trace_id)
                if state is None:
                    state = TraceState(event.trace_id, ExecutionGraph(event.trace_id))
                    self._states[event.trace_id] = state
                    self._evict_if_needed()
                if state.event_count >= self.settings.monitor.max_events_per_trace:
                    state.dropped_events += 1
                    state.quality.note("event dropped: max_events_per_trace reached")
                    if state.dropped_events == 1:
                        log_event(log, logging.WARNING, "trace hit max_events_per_trace; further events dropped", trace_id=state.trace_id, limit=self.settings.monitor.max_events_per_trace)
                    continue
                existing = state.graph.get(event.span_id)
                if existing is not None:
                    merge_duplicate(existing, event, state.quality)
                    state.graph.add(existing)
                else:
                    state.graph.add(event)
                    state.event_count += 1
                state.ingest_clock[event.span_id] = self._perf()
                state.events_since_eval += 1
                state.last_event_at = self._clock()
                if state.finalized:
                    state.finalized_at = None  # late evidence reopens the trace
                touched[event.trace_id] = state
            for state in touched.values():
                if flush or self._due(state):
                    alerts.extend(self._evaluate(state, final=False))
                if self._root_closed(state):
                    alerts.extend(self.finalize_state(state, reason="root span ended"))
        return alerts

    def _due(self, state: TraceState) -> bool:
        return state.events_since_eval >= self.settings.monitor.eval_every_n_events

    @staticmethod
    def _root_closed(state: TraceState) -> bool:
        completeness = state.graph.completeness()
        return completeness.complete and not state.finalized

    # ---- evaluation ----------------------------------------------------------------------
    def _evaluate(self, state: TraceState, *, final: bool) -> list[Alert]:
        analysis = self.analyzer.analyze_graph(state.graph, state.quality, final=final)
        state.last_analysis = analysis
        state.events_since_eval = 0
        return self._alerts_for(state, analysis, final=final)

    def _alerts_for(self, state: TraceState, analysis: TraceAnalysis, *, final: bool) -> list[Alert]:
        out: list[Alert] = []
        now = self._perf()
        for finding in analysis.findings:
            if finding.status == STATUS_INSUFFICIENT:
                continue
            previous = state.emitted.get(finding.finding_id)
            kind = None
            if previous is None:
                kind = "new_finding"
            elif finding.status != previous[1] or finding.confidence - previous[0] >= 0.10:
                kind = "finalized" if final and finding.status != previous[1] else "updated_finding"
            if kind is None:
                continue
            state.emitted[finding.finding_id] = (finding.confidence, finding.status)
            out.append(self._make_alert(kind, state, analysis, finding, now))
        for alert in out:
            self.alerts_emitted += 1
            log_event(log, logging.INFO, "alert", trace_id=alert.trace_id, rule_id=alert.rule_id, kind=alert.kind, status=alert.status, severity=alert.severity)
            for sink in self.sinks:
                sink(alert)
        return out

    def _make_alert(self, kind: str, state: TraceState, analysis: TraceAnalysis, finding: Finding, now: float) -> Alert:
        known = [state.ingest_clock[s] for s in finding.span_ids if s in state.ingest_clock]
        cost = finding.cost.get("estimated_avoidable")
        avoid = finding.tokens.get("estimated_avoidable", {})
        return Alert(
            kind=kind,
            trace_id=state.trace_id,
            rule_id=finding.rule_id,
            finding_id=finding.finding_id,
            severity=finding.severity,
            confidence=round(finding.confidence, 3),
            status=finding.status,
            message=finding.summary,
            span_ids=finding.span_ids[:20],
            avoidable_tokens_so_far=avoid.get("input_tokens", 0) + avoid.get("output_tokens", 0),
            avoidable_cost_so_far=cost,
            currency=finding.cost.get("currency"),
            events_seen=state.event_count,
            emitted_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            latency_ms=round((now - max(known)) * 1000, 3) if known else None,
        )

    # ---- finalization ----------------------------------------------------------------------
    def finalize(self, trace_id: str, *, reason: str = "explicit") -> TraceAnalysis | None:
        with self._lock:
            state = self._states.get(trace_id)
            if state is None:
                return None
            self.finalize_state(state, reason=reason)
            return state.last_analysis

    def finalize_state(self, state: TraceState, *, reason: str) -> list[Alert]:
        """Final analysis. Confirmed status requires a complete trace; otherwise stays provisional."""
        with self._lock:
            alerts = self._evaluate(state, final=True)
            state.finalized_at = self._clock()
            complete = state.last_analysis is not None and state.last_analysis.completeness.complete
            if state.last_analysis is not None and not complete:
                state.quality.note(f"finalized ({reason}) with an incomplete trace: findings remain provisional")
            log_event(log, logging.INFO, "trace finalized", trace_id=state.trace_id, reason=reason, complete=complete, events=state.event_count, alerts=len(alerts))
            return alerts

    def finalize_all(self, *, reason: str = "shutdown") -> list[TraceAnalysis]:
        with self._lock:
            for state in list(self._states.values()):
                if not state.finalized:
                    self.finalize_state(state, reason=reason)
            return [s.last_analysis for s in self._states.values() if s.last_analysis is not None]

    def sweep(self) -> list[Alert]:
        """Finalize idle traces and drop finalized ones past the retention window."""
        alerts: list[Alert] = []
        with self._lock:
            now = self._clock()
            cfg = self.settings.monitor
            for state in list(self._states.values()):
                if not state.finalized and now - state.last_event_at >= cfg.idle_timeout_seconds:
                    alerts.extend(self.finalize_state(state, reason="idle timeout"))
                elif state.finalized_at is not None and now - state.finalized_at >= cfg.retention_seconds:
                    del self._states[state.trace_id]
        return alerts

    def _evict_if_needed(self) -> None:
        limit = self.settings.monitor.max_traces
        while len(self._states) > limit:
            victim = min(
                self._states.values(),
                key=lambda s: (not s.finalized, s.last_event_at),
            )
            del self._states[victim.trace_id]
            self.global_quality.note("trace evicted: max_traces reached")
            log_event(log, logging.WARNING, "trace evicted: max_traces reached", trace_id=victim.trace_id, limit=limit)

    # ---- inspection ----------------------------------------------------------------------------
    def analysis(self, trace_id: str) -> TraceAnalysis | None:
        with self._lock:
            state = self._states.get(trace_id)
            return state.last_analysis if state else None

    def trace_ids(self) -> list[str]:
        with self._lock:
            return list(self._states)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for state in self._states.values():
                analysis = state.last_analysis
                out.append(
                    {
                        "trace_id": state.trace_id,
                        "events": state.event_count,
                        "finalized": state.finalized,
                        "complete": state.graph.completeness().complete,
                        "findings": [
                            {"rule_id": f.rule_id, "severity": f.severity, "status": f.status, "confidence": round(f.confidence, 3)}
                            for f in (analysis.actionable_findings if analysis else [])
                        ],
                    }
                )
            return out


def replay(monitor: LiveMonitor, raw_events: Iterable[Mapping[str, Any]], *, batch_size: int = 1) -> list[Alert]:
    """Feed events to a monitor in timestamp order, as a live exporter would deliver them."""
    ordered = sorted(raw_events, key=lambda e: str(e.get("timestamp")))
    alerts: list[Alert] = []
    for start in range(0, len(ordered), batch_size):
        alerts.extend(monitor.ingest(ordered[start : start + batch_size], source="replay"))
    return alerts
