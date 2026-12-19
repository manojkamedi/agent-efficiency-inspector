"""Live monitoring: same engine, provisional vs confirmed, alerts, server."""

from __future__ import annotations

import gzip
import http.client
import json
import random
import threading
import urllib.error
import urllib.request

import pytest

from agent_efficiency_inspector.config import Settings
from agent_efficiency_inspector.monitoring import (
    ListSink,
    LiveMonitor,
    OtlpReceiver,
    parse_endpoint,
    replay,
)
from agent_efficiency_inspector.monitoring import server as server_module
from agent_efficiency_inspector.monitoring.alerts import JsonlSink
from agent_efficiency_inspector.testing import TraceBuilder
from benchmarks.scenarios import basic, research


def research_events():
    return sorted(research.primary_scenario().builder.events, key=lambda e: e["timestamp"])


def test_live_replay_matches_the_offline_findings(settings):
    sink = ListSink()
    monitor = LiveMonitor(settings, sinks=[sink])
    replay(monitor, research_events())
    analyses = monitor.finalize_all()
    assert len(analyses) == 1
    live = sorted((f.rule_id, f.status) for f in analyses[0].actionable_findings)
    from tests.helpers import analyze

    offline = analyze(research.primary_scenario().builder, settings)
    assert live == sorted((f.rule_id, f.status) for f in offline.actionable_findings)
    assert analyses[0].avoidable.total_tokens == offline.avoidable.total_tokens


def test_findings_are_provisional_while_the_trace_is_open_then_confirmed_when_it_completes(settings):
    sink = ListSink()
    monitor = LiveMonitor(settings, sinks=[sink])
    events = research_events()
    root_ends_last = [e for e in events if "parent_span_id" not in e]
    others = [e for e in events if "parent_span_id" in e]
    for e in others:  # everything except the root, so the trace is not complete yet
        monitor.ingest([e])
    monitor.ingest([], flush=True)
    assert sink.alerts, "alerts should appear before the trace ends"
    assert all(a.status == "provisional" for a in sink.alerts)
    before = len(sink.alerts)
    monitor.ingest(root_ends_last)  # root arrives with an end timestamp: trace is complete and finalizes
    finals = [a for a in sink.alerts[before:] if a.kind == "finalized"]
    assert finals and all(a.status == "confirmed" for a in finals)


def test_an_unfinished_or_incomplete_trace_is_never_confirmed(settings):
    b = TraceBuilder("t-open")
    with b.agent_run("a"):
        for _ in range(4):
            b.llm("a", input_tokens=100, output_tokens=10, purpose="act")
            b.retrieval("a", "search", {"q": 1}, ["d1", "d2"], corpus="c1")
            b.state("a", "same")
    events = [e for e in b.events if e["event_type"] != "agent_run"]  # root never arrives
    sink = ListSink()
    monitor = LiveMonitor(settings, sinks=[sink])
    replay(monitor, events)
    analyses = monitor.finalize_all()
    assert analyses[0].actionable_findings
    assert all(f.status == "provisional" for f in analyses[0].actionable_findings)
    assert all(a.status != "confirmed" for a in sink.alerts)
    assert any("incomplete" in n for n in analyses[0].quality.notes)


def test_alert_carries_provisional_tokens_cost_and_latency(settings):
    sink = ListSink()
    monitor = LiveMonitor(settings, sinks=[sink])
    replay(monitor, research_events())
    alert = next(a for a in sink.alerts if a.rule_id == "AEI-006")
    assert alert.avoidable_tokens_so_far > 0 and alert.avoidable_cost_so_far is not None and alert.currency == "USD"
    assert alert.latency_ms is not None and alert.latency_ms < 2000
    assert "AEI-006" in alert.format_line()


def test_each_finding_alerts_once_until_it_changes(settings):
    sink = ListSink()
    monitor = LiveMonitor(settings, sinks=[sink])
    replay(monitor, research_events())
    keyed = [(a.finding_id, a.kind) for a in sink.alerts]
    assert len({a.finding_id for a in sink.alerts}) >= 5
    assert keyed.count(next(k for k in keyed if k[1] == "new_finding")) == 1


def test_duplicate_spans_from_exporter_retries_are_merged(settings):
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=100, output_tokens=10)
    monitor = LiveMonitor(settings)
    monitor.ingest(b.events + b.events)
    monitor.finalize_all()
    assert len(monitor.analysis("t").graph) == 2
    assert monitor.analysis("t").quality.duplicates_dropped == 2


def test_idle_traces_are_finalized_incomplete_then_evicted_after_retention(settings):
    clock = {"now": 0.0}
    cfg = Settings(pricing=settings.pricing)
    cfg.monitor.idle_timeout_seconds = 10
    cfg.monitor.retention_seconds = 30
    monitor = LiveMonitor(cfg, clock=lambda: clock["now"])
    monitor.ingest([{"trace_id": "idle", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z", "parent_span_id": "never-arrives"}])
    clock["now"] = 11
    monitor.sweep()
    assert monitor.snapshot()[0]["finalized"] is True and monitor.snapshot()[0]["complete"] is False
    clock["now"] = 50
    monitor.sweep()
    assert monitor.trace_ids() == []


def test_trace_limit_evicts_the_oldest(settings):
    cfg = Settings(pricing=settings.pricing)
    cfg.monitor.max_traces = 2
    monitor = LiveMonitor(cfg)
    for i in range(4):
        monitor.ingest([{"trace_id": f"t{i}", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"}])
    assert len(monitor.trace_ids()) == 2


def test_event_cap_per_trace(settings):
    cfg = Settings(pricing=settings.pricing)
    cfg.monitor.max_events_per_trace = 3
    monitor = LiveMonitor(cfg)
    monitor.ingest([{"trace_id": "t", "span_id": f"s{i}", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"} for i in range(6)])
    assert monitor.snapshot()[0]["events"] == 3


def test_jsonl_sink_appends_one_alert_per_line(tmp_path, settings):
    path = tmp_path / "alerts.jsonl"
    monitor = LiveMonitor(settings, sinks=[JsonlSink(path)])
    replay(monitor, research_events())
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines and {"rule_id", "severity", "status", "message"} <= set(lines[0])


# ---- OTLP/HTTP receiver ---------------------------------------------------------------------------
@pytest.fixture()
def receiver(settings):
    monitor = LiveMonitor(settings)
    server = OtlpReceiver(monitor, "127.0.0.1", 0)
    server.start()
    yield server
    server.stop()


def post(server, path, body, headers=None):
    host, port = server.address
    request = urllib.request.Request(f"http://{host}:{port}{path}", data=body, headers=headers or {"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def test_server_accepts_otlp_json_and_exposes_traces(receiver, project_root):
    body = (project_root / "integrations/opentelemetry/example_genai_trace.otlp.json").read_bytes()
    status, payload = post(receiver, "/v1/traces", body)
    assert status == 200 and payload == {}
    host, port = receiver.address
    with urllib.request.urlopen(f"http://{host}:{port}/api/traces", timeout=5) as response:
        traces = json.loads(response.read())["traces"]
    assert traces[0]["events"] == 7 and traces[0]["finalized"] is True and traces[0]["complete"] is True
    assert any(f["rule_id"] == "AEI-003" for f in traces[0]["findings"])
    with urllib.request.urlopen(f"http://{host}:{port}/healthz", timeout=5) as response:
        assert json.loads(response.read()) == {"status": "ok"}


def test_server_accepts_gzip_and_canonical_events(receiver):
    events = TraceBuilder("canon").events
    b = TraceBuilder("canon")
    with b.agent_run("a"):
        b.llm("a", input_tokens=1, output_tokens=1)
    body = gzip.compress(json.dumps(b.document()).encode())
    status, _ = post(receiver, "/v1/events", body, {"Content-Type": "application/json", "Content-Encoding": "gzip"})
    assert status == 200 and receiver.monitor.trace_ids() == ["canon"] and events == []


def test_server_rejects_protobuf_bad_json_and_unknown_paths(receiver):
    status, payload = post(receiver, "/v1/traces", b"\x0a\x00", {"Content-Type": "application/x-protobuf"})
    assert status == 415 and "http/json" in payload["error"]
    assert post(receiver, "/v1/traces", b"{nope")[0] == 400
    assert post(receiver, "/v1/metrics", b"{}")[0] == 404


def test_server_reports_partial_success_for_invalid_spans(receiver):
    doc = {"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": "aa", "spanId": "bb", "name": "x"}]}]}]}  # no start time
    status, payload = post(receiver, "/v1/traces", json.dumps(doc).encode())
    assert status == 200 and payload["partialSuccess"]["rejectedSpans"] == 1


def test_server_refuses_non_loopback_without_opt_in(settings):
    with pytest.raises(ValueError, match="non-loopback"):
        OtlpReceiver(LiveMonitor(settings), "0.0.0.0", 0)


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost:3000"])
def test_server_refuses_requests_from_web_pages(receiver, origin):
    status, _ = post(receiver, "/v1/traces", b"{}", {"Content-Type": "text/plain", "Origin": origin})
    assert status == 403


def send(server, method, path, headers, body=None):
    connection = http.client.HTTPConnection(*server.address, timeout=5)
    try:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_server_refuses_foreign_host_names_to_stop_dns_rebinding(receiver):
    for host in ("evil.example", "evil.example:4318", "localhost.evil.example", "[bad"):
        assert send(receiver, "GET", "/api/traces", {"Host": host})[0] == 403
        assert send(receiver, "POST", "/v1/traces", {"Host": host}, b"{}")[0] == 403
    for host in ("localhost", "LOCALHOST:4318", "127.0.0.1:4318", "[::1]:4318"):
        assert send(receiver, "GET", "/api/traces", {"Host": host})[0] == 200


def test_allow_remote_accepts_other_host_names_but_not_web_pages(settings):
    server = OtlpReceiver(LiveMonitor(settings), "127.0.0.1", 0, allow_remote=True)
    server.start()
    try:
        assert send(server, "POST", "/v1/traces", {"Host": "collector.internal"}, b"{}")[0] == 200
        assert send(server, "POST", "/v1/traces", {"Host": "collector.internal", "Origin": "https://evil.example"}, b"{}")[0] == 403
    finally:
        server.stop()


def test_server_limits_the_decompressed_size(receiver, monkeypatch):
    monkeypatch.setattr(server_module, "MAX_BODY_BYTES", 10_000)
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip"}
    assert post(receiver, "/v1/traces", gzip.compress(b"{}" + b" " * 9_998), headers)[0] == 200
    assert post(receiver, "/v1/traces", gzip.compress(b"{}" + b" " * 9_999), headers)[0] == 413
    two_members = gzip.compress(b"{}" + b" " * 6_000) + gzip.compress(b" " * 6_000)
    assert post(receiver, "/v1/traces", two_members, headers)[0] == 413
    assert post(receiver, "/v1/traces", gzip.compress(b"{") + gzip.compress(b"}"), headers)[0] == 200


def test_gunzip_handles_members_padding_and_chunk_boundaries():
    gunzip = server_module._gunzip
    noise = random.Random(0).randbytes(200_000)  # incompressible, so it spans several input chunks
    packed = gzip.compress(noise)
    assert gunzip(packed, 200_000) == noise
    assert gunzip(packed + b"\x00" * 70_000 + packed, 400_000) == noise * 2
    with pytest.raises(server_module.BodyTooLarge):
        gunzip(packed, 199_999)
    with pytest.raises(ValueError, match="truncated"):
        gunzip(packed[:-1], 200_000)


def test_server_limits_the_number_of_gzip_members(receiver):
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip"}
    empty, document = gzip.compress(b""), gzip.compress(b"{}")
    most = server_module.MAX_GZIP_MEMBERS
    assert post(receiver, "/v1/traces", document + empty * (most - 1), headers)[0] == 200
    assert post(receiver, "/v1/traces", document + empty * most, headers)[0] == 400


def test_server_answers_malformed_bodies_with_400(receiver):
    gz = {"Content-Type": "application/json", "Content-Encoding": "gzip"}
    packed = gzip.compress(b"{}" * 100)
    assert post(receiver, "/v1/traces", packed[:-10], gz)[0] == 400  # truncated
    assert post(receiver, "/v1/traces", packed[:10] + b"\xff" * 20, gz)[0] == 400  # corrupt
    assert post(receiver, "/v1/traces", b"not gzip", gz)[0] == 400
    assert post(receiver, "/v1/traces", b"[" * 200_000)[0] == 400  # nested too deeply
    for doc in ({"resourceSpans": 5}, {"resourceSpans": [1]}, {"resourceSpans": [{"scopeSpans": [{"spans": ["x"]}]}]}):
        assert post(receiver, "/v1/traces", json.dumps(doc).encode())[0] == 400
    assert post(receiver, "/v1/traces", b"{}")[0] == 200  # still serving


def test_server_validates_body_framing(receiver):
    assert send(receiver, "POST", "/v1/traces", {"Content-Length": "abc"})[0] == 400
    assert send(receiver, "POST", "/v1/traces", {"Content-Length": "-1"})[0] == 400
    assert send(receiver, "POST", "/v1/traces", {"Content-Length": "9" * 5_000})[0] == 413
    assert send(receiver, "POST", "/v1/traces", {"Transfer-Encoding": "chunked"}, b"0\r\n\r\n")[0] == 411


def test_concurrent_posts_are_safe(receiver):
    def worker(n):
        b = TraceBuilder(f"c{n}")
        with b.agent_run("a"):
            b.llm("a", input_tokens=1, output_tokens=1)
        post(receiver, "/v1/events", json.dumps(b.document()).encode())

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(receiver.monitor.trace_ids()) == 8


def test_endpoint_parsing():
    assert parse_endpoint("localhost:4318") == ("localhost", 4318)
    assert parse_endpoint("http://127.0.0.1:9999/") == ("127.0.0.1", 9999)
    assert parse_endpoint("collector") == ("collector", 4318)


def test_the_live_engine_is_the_offline_engine():
    import inspect

    from agent_efficiency_inspector.analysis import Analyzer
    from agent_efficiency_inspector.monitoring import live

    assert "Analyzer" in inspect.getsource(live) and isinstance(LiveMonitor().analyzer, Analyzer)
    assert basic  # imported for scenario parity checks elsewhere
