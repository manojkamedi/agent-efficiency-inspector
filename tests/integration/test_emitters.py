"""Custom-agent emitters: the Python SDK and the JavaScript emitter, verified for real."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from manoj_agent_efficiency_inspector.analysis import analyze_path, analyze_raw_events
from manoj_agent_efficiency_inspector.normalization import fingerprint, fingerprint_text
from manoj_agent_efficiency_inspector.sdk import Tracer
from tests.helpers import by_rule

SECRET = "ACCOUNT-9921-PRIVATE"


def agent_run_with_repeated_search(tracer: Tracer):
    with tracer.agent("researcher", task="answer the retry question"):
        for _ in range(4):
            with tracer.llm("example-large", provider="example_provider", purpose="act") as call:
                call.set_usage(input_tokens=800, output_tokens=60)
                call.set_output("which docs?")
            with tracer.retrieval("search_docs", arguments={"query": SECRET}) as call:
                call.set_documents([{"id": "d1", "content": f"{SECRET} one", "tokens": 400}, {"id": "d2", "content": "two", "tokens": 500}])
            with tracer.span("state_transition") as state:
                state.set_state("searching")


def test_python_sdk_emits_events_the_analyzer_understands(tmp_path, settings):
    path = tmp_path / "run.jsonl"
    agent_run_with_repeated_search(Tracer(path, workflow_id="sdk-demo"))
    analysis = analyze_path(path, settings).analyses[0]
    assert analysis.completeness.complete and analysis.totals.input_tokens == 3200
    finding = by_rule(analysis, "AEI-003")[0]
    assert finding.metrics["duplicate_calls"] == 3
    assert analysis.cost.complete and analysis.cost.total is not None


def test_python_sdk_never_writes_raw_content(tmp_path):
    path = tmp_path / "run.jsonl"
    tracer = Tracer(path)
    with tracer.agent("a", task=f"help with {SECRET}"):
        with tracer.tool("lookup", arguments={"id": SECRET}) as call:
            call.set_result({"record": SECRET})
            call.fail("ToolError", f"record {SECRET} locked, key sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        with tracer.llm("m", provider="p") as call:
            call.set_prompt([{"role": "user", "content": SECRET}])
            call.set_output(SECRET)
    text = path.read_text(encoding="utf-8")
    assert SECRET not in text and "sk-ABCDEF" not in text
    events = [json.loads(line) for line in text.splitlines()]
    tool = next(e for e in events if e["event_type"] == "tool_call")
    assert tool["status"] == "error" and tool["error_signature"].startswith("ToolError:") and "error_message" not in tool


def test_python_sdk_links_parents_and_marks_exceptions(tmp_path):
    tracer = Tracer()
    with pytest.raises(RuntimeError):
        with tracer.agent("outer"):
            with tracer.tool("inner", arguments={"a": 1}):
                raise RuntimeError("kaput")
    inner, outer = tracer.events
    assert inner["parent_span_id"] == outer["span_id"] and "parent_span_id" not in outer
    assert inner["status"] == outer["status"] == "error" and inner["error_type"] == "RuntimeError"
    assert outer["end_timestamp"] >= outer["timestamp"]


def test_python_sdk_accepts_provider_usage_objects():
    tracer = Tracer()
    with tracer.llm("claude-like", provider="anthropic") as call:
        call.set_usage(usage={"input_tokens": 50, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200, "output_tokens": 30})
    event = tracer.events[0]
    assert (event["input_tokens"], event["cached_input_tokens"], event["cache_write_input_tokens"]) == (1250, 1000, 200)


def test_python_sdk_is_safe_across_threads():
    tracer = Tracer()

    def work(n):
        with tracer.agent(f"agent-{n}"):
            with tracer.tool("t", arguments={"n": n}):
                pass

    threads = [threading.Thread(target=work, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    by_id = {e["span_id"]: e for e in tracer.events}
    tools = [e for e in tracer.events if e["event_type"] == "tool_call"]
    assert len(tools) == 10
    for event in tools:
        # each tool span must sit under the agent span of its own thread, never a neighbour's
        agent = by_id[event["parent_span_id"]]["agent_name"]
        assert event["tool_arguments_fingerprint"] == fingerprint({"n": int(agent.split("-")[1])})


def test_sdk_events_validate_against_the_schema(tmp_path):
    from manoj_agent_efficiency_inspector.schema import EventValidator

    tracer = Tracer()
    agent_run_with_repeated_search(tracer)
    validator = EventValidator()
    assert all(validator.errors(e) == [] for e in tracer.events)


# ---- JavaScript emitter ---------------------------------------------------------------------------------
NODE = shutil.which("node")
pytestmark_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run_node(tmp_path: Path, project_root: Path, body: str) -> subprocess.CompletedProcess:
    emitter = (project_root / "integrations" / "custom" / "js" / "manoj_emitter.mjs").as_uri()
    script = tmp_path / "script.mjs"
    script.write_text(f'import {{ Tracer, fingerprint, fingerprintText }} from "{emitter}";\n{body}', encoding="utf-8")
    return subprocess.run([NODE, str(script)], capture_output=True, text=True, cwd=tmp_path, timeout=60)


@pytestmark_node
def test_js_fingerprints_match_python_for_ascii_values(tmp_path, project_root):
    samples = [
        {"query": "agent retry loops", "top_k": 5},
        {"b": [1, 2.5, None, True], "a": {"z": "  spaced   out  ", "y": "x"}},
        '{ "top_k": 5,   "query": "agent retry loops" }',
        "plain text   with   spaces",
        [3, 2, 1],
        {"request_id": "ignored", "q": "x"},
    ]
    result = run_node(tmp_path, project_root, f"const samples = {json.dumps(samples)};\nconsole.log(JSON.stringify(samples.map((s) => fingerprint(s))));\nconsole.log(fingerprintText('hello   world'));")
    assert result.returncode == 0, result.stderr
    js_fps, js_text = result.stdout.strip().splitlines()
    assert json.loads(js_fps) == [fingerprint(s) for s in samples]
    assert js_text == fingerprint_text("hello   world")


@pytestmark_node
def test_js_emitter_produces_traces_the_analyzer_flags(tmp_path, project_root, settings):
    out = tmp_path / "js-trace.jsonl"
    body = f"""
const tracer = new Tracer({{ file: {json.dumps(str(out))}, workflowId: "js-demo" }});
await tracer.span("agent_run", {{ agent_name: "researcher" }}, async (agent) => {{
  agent.setTask("answer the retry question");
  for (let i = 0; i < 4; i++) {{
    await tracer.span("llm_call", {{ agent_name: "researcher", model_name: "example-large", model_provider: "example_provider", purpose: "act" }}, async (call) => {{
      call.setUsage({{ inputTokens: 800, outputTokens: 60 }});
    }});
    await tracer.span("tool_call", {{ agent_name: "researcher", tool_name: "search_docs" }}, async (call) => {{
      call.setArguments({{ query: "agent retry loops" }});
      call.setResult(["doc-1", "doc-2"]);
    }});
  }}
}});
"""
    result = run_node(tmp_path, project_root, body)
    assert result.returncode == 0, result.stderr
    analysis = analyze_path(out, settings).analyses[0]
    assert analysis.completeness.complete and analysis.totals.input_tokens == 3200
    assert by_rule(analysis, "AEI-003") and "agent retry loops" not in out.read_text(encoding="utf-8")


@pytestmark_node
def test_js_emitter_marks_failures_and_nests_across_await(tmp_path, project_root):
    out = tmp_path / "e.jsonl"
    body = f"""
const tracer = new Tracer({{ file: {json.dumps(str(out))} }});
try {{
  await tracer.span("agent_run", {{ agent_name: "a" }}, async () => {{
    await new Promise((r) => setTimeout(r, 5));
    await tracer.span("tool_call", {{ tool_name: "t" }}, async () => {{ throw new TypeError("nope"); }});
  }});
}} catch (e) {{ /* expected */ }}
"""
    assert run_node(tmp_path, project_root, body).returncode == 0
    inner, outer = [json.loads(line) for line in out.read_text().splitlines()]
    assert inner["parent_span_id"] == outer["span_id"] and inner["status"] == "error" and inner["error_type"] == "TypeError"


def test_raw_event_analysis_helper_matches_sdk_output():
    tracer = Tracer()
    agent_run_with_repeated_search(tracer)
    assert analyze_raw_events(tracer.events)[0].completeness.complete
