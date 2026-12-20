"""Exports captured from real frameworks, and Claude Code session transcripts.

``tests/fixtures/captured`` is written by scripts/capture_framework_traces.py. The sessions here
are hand-written, in the record shapes seen in real ones (docs/real-traces.md).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_efficiency_inspector.adapters.claude_code import command_is_read_only
from agent_efficiency_inspector.analysis import TraceAnalysis, analyze_path
from agent_efficiency_inspector.reporting import build_report
from tests.helpers import by_rule

CAPTURED = Path(__file__).parents[1] / "fixtures" / "captured"


# ---- captured from real frameworks ------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(p.name for p in CAPTURED.glob("*.json")))
def test_the_planted_loop_is_found_in_every_captured_export(name):
    (analysis,) = analyze_path(CAPTURED / name).analyses
    (finding,) = by_rule(analysis, "AEI-003")
    assert finding.metrics["tool"] == "lookup_invoice"
    assert finding.metrics["duplicate_calls"] == 2
    calls = analysis.ctx.llm_calls
    assert sum(c.input_tokens or 0 for c in calls) == 400 + 460 + 520 + 580
    assert sum(c.output_tokens or 0 for c in calls) == 80
    assert sum(c.cached_input_tokens or 0 for c in calls) == 400
    assert {c.model_name for c in calls} == {"scripted-model"}


# ---- Claude Code sessions ---------------------------------------------------------------------
class Session:
    """Writes transcript lines the way Claude Code does."""

    def __init__(self, agent_id: str | None = None) -> None:
        self.lines: list[dict[str, Any]] = []
        self.agent_id = agent_id
        self.messages = 0
        self.writes_final_usage = True

    def line(self, **fields: Any) -> None:
        base: dict[str, Any] = {
            "sessionId": "s-1",
            "isSidechain": self.agent_id is not None,
            "timestamp": f"2026-12-01T10:{len(self.lines) // 60:02d}:{len(self.lines) % 60:02d}.000Z",
            "version": "2.1.300",
        }
        if self.agent_id:
            base["agentId"] = self.agent_id
        self.lines.append({**base, **fields})

    def says(self, text: str) -> None:
        self.line(type="user", message={"role": "user", "content": text})

    def call(self, tool: str, arguments: dict[str, Any], result: Any = "done", *, error: bool = False, **extra: Any) -> None:
        self.messages += 1
        tool_id = f"toolu_{self.agent_id or 'main'}_{self.messages}"
        self.reply([{"type": "text", "text": "Looking."}, {"type": "tool_use", "id": tool_id, "name": tool, "input": arguments}])
        block = {"type": "tool_result", "tool_use_id": tool_id, "content": result, "is_error": error}
        self.line(type="user", message={"role": "user", "content": [block]}, **extra)

    def reply(self, blocks: list[dict[str, Any]]) -> None:
        for position, block in enumerate(blocks, start=1):
            # Every line repeats the usage. Only the last one has the final output count.
            usage = {
                "input_tokens": 10, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 90,
                "output_tokens": 50 if position == len(blocks) else 1,
            }
            message = {"id": f"msg_{self.messages}", "role": "assistant", "model": "claude-x", "content": [block], "usage": usage}
            message["stop_reason"] = "tool_use" if position == len(blocks) and self.writes_final_usage else None
            self.line(type="assistant", message=message)

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in self.lines), encoding="utf-8")
        return path

    def analyze(self, tmp_path: Path) -> TraceAnalysis:
        (analysis,) = analyze_path(self.write(tmp_path / "s-1.jsonl")).analyses
        return analysis


READ = ("Read", {"file_path": "/p/a.py"}, "content")
TEST = ("Bash", {"command": "npm test"}, "1 failed")


def test_usage_repeated_on_every_line_is_counted_once(tmp_path):
    s = Session()
    s.says("go")
    s.call(*READ)
    (call,) = s.analyze(tmp_path).ctx.llm_calls
    assert (call.input_tokens, call.cached_input_tokens, call.cache_write_input_tokens) == (1000, 900, 90)
    assert call.output_tokens == 50


def test_an_output_count_that_was_never_finished_is_unknown_not_small(tmp_path):
    s = Session()
    s.writes_final_usage = False
    s.says("go")
    s.call(*READ)
    analysis = s.analyze(tmp_path)
    (call,) = analysis.ctx.llm_calls
    assert call.output_tokens is None and call.input_tokens == 1000
    assert analysis.totals.calls_missing_output == 1 and not analysis.totals.complete


def test_reading_an_unchanged_file_again_is_found(tmp_path):
    s = Session()
    s.says("go")
    s.call(*READ)
    s.call("Bash", {"command": "git status && ls | head -5 2>/dev/null"}, "clean")
    s.call(*READ)
    analysis = s.analyze(tmp_path)
    assert len(by_rule(analysis, "AEI-003")) == 1
    assert analysis.ctx.completeness.complete


@pytest.mark.parametrize(
    "between",
    [
        ("Edit", {"file_path": "/p/b.py"}, "ok"),
        ("Bash", {"command": "make build"}, "ok"),
        ("mcp__db__run", {"q": 1}, "ok"),
        ("Agent", {"subagent_type": "fixer", "prompt": "fix it"}, "fixed"),
    ],
)
def test_running_the_tests_again_after_something_changed_is_not_waste(tmp_path, between):
    s = Session()
    s.says("go")
    for _ in range(3):
        s.call(*TEST)
        s.call(*between)
    assert not by_rule(s.analyze(tmp_path), "AEI-003")


def test_a_new_request_or_a_compaction_makes_a_repeat_legitimate(tmp_path):
    s = Session()
    s.says("go")
    s.call(*READ)
    s.says("look again")
    s.call(*READ)
    s.line(type="system", subtype="compact_boundary")
    s.call(*READ)
    assert not by_rule(s.analyze(tmp_path), "AEI-003")


def test_a_failed_edit_changes_nothing_so_the_loop_around_it_is_found(tmp_path):
    s = Session()
    s.says("go")
    for _ in range(3):
        s.call(*READ)
        s.call("Edit", {"file_path": "/p/a.py", "old_string": "x"}, "String to replace not found", error=True)
    tools = {f.metrics["tool"] for f in by_rule(s.analyze(tmp_path), "AEI-003")}
    assert tools == {"Read", "Edit"}


def test_polling_and_declined_calls_are_not_waste(tmp_path):
    s = Session()
    s.says("go")
    for _ in range(3):
        s.call("BashOutput", {"id": "1"}, "still running")
        s.call("Bash", {"command": "sleep 30; cat log"}, "still running")
        s.call("Bash", {"command": "ls"}, "The user doesn't want to proceed with this tool use.", error=True)
    assert not by_rule(s.analyze(tmp_path), "AEI-003")


@pytest.mark.parametrize("tool", ["Write", "mcp__board__post"])
def test_a_tool_that_changes_something_and_says_ok(tmp_path, tool):
    """The same change made twice in a row is reported. With anything else in between it is not."""
    arguments = {"file_path": "/p/a.py", "content": "x"}
    twice, between = Session(), Session()
    for s in (twice, between):
        s.says("go")
        s.call(tool, arguments, "ok")
        if s is between:
            s.call("Bash", {"command": "npm test"}, "1 failed")
        s.call(tool, arguments, "ok")
    assert len(by_rule(twice.analyze(tmp_path), "AEI-003")) == 1
    assert not by_rule(between.analyze(tmp_path), "AEI-003")


def test_api_errors_are_transport_retries_of_the_next_call(tmp_path):
    s = Session()
    s.says("go")
    for attempt in (1, 2, 3):
        s.line(type="system", subtype="api_error", retryAttempt=attempt, error={"status": 529, "type": "overloaded_error"})
    s.call(*READ)
    analysis = s.analyze(tmp_path)
    (finding,) = by_rule(analysis, "AEI-012")
    assert "3 hidden" in finding.summary
    assert len(analysis.ctx.llm_calls) == 1


def _ended(analysis: TraceAnalysis) -> str | None:
    end = build_report(analysis)["execution_overview"]["errors"]["ended_on_error"]
    return end["error_type"] if end else None


def _api_error_reply(s: Session, text: str, error: str) -> None:
    message = {"id": "x", "role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": text}]}
    s.line(type="assistant", isApiErrorMessage=True, error=error, uuid=f"u{len(s.lines)}", message=message)


def test_a_session_that_dies_while_retrying_reports_every_attempt(tmp_path):
    s = Session()
    s.says("go")
    s.call(*READ)
    for attempt in (1, 2, 3):
        s.line(type="system", subtype="api_error", retryAttempt=attempt, error={"status": 529, "type": "overloaded_error"})
    analysis = s.analyze(tmp_path)
    assert _ended(analysis) == "overloaded_error"
    errors = build_report(analysis)["execution_overview"]["errors"]
    assert errors["failed_spans"] == 3
    assert len(analysis.ctx.llm_calls) == 1 and analysis.totals.complete
    assert not analysis.actionable_findings  # an outage is not the agent's waste


@pytest.mark.parametrize(
    ("text", "error", "expected"),
    [
        ('API Error: 500 {"message":"secret"}', "unknown", "http_500"),
        ("You've hit your limit", "rate_limit", "rate_limit"),
        ("secret words", "secret words", "api_error"),
    ],
)
def test_a_session_that_ends_on_an_api_error_message_says_so(tmp_path, text, error, expected):
    s = Session()
    s.says("go")
    s.call(*READ)
    _api_error_reply(s, text, error)
    analysis = s.analyze(tmp_path)
    assert _ended(analysis) == expected
    assert "secret" not in json.dumps(build_report(analysis), default=str)


def test_an_api_error_that_the_session_recovered_from_is_not_its_end(tmp_path):
    s = Session()
    s.says("go")
    _api_error_reply(s, "API Error: 500", "unknown")
    s.says("again")
    s.call(*READ)
    analysis = s.analyze(tmp_path)
    assert _ended(analysis) is None
    assert build_report(analysis)["execution_overview"]["errors"]["failed_spans"] == 1


def test_a_failed_helper_does_not_mean_the_session_failed(tmp_path):
    main = Session()
    main.says("go")
    main.call(*READ)
    helper = Session("aprompt_suggestion-1")
    for _ in range(6):
        helper.says("Suggest")
    _api_error_reply(helper, "API Error: 400", "unknown")
    helper.write(tmp_path / "s-1" / "subagents" / "agent-aprompt_suggestion-1.jsonl")
    assert _ended(main.analyze(tmp_path)) is None


@pytest.mark.parametrize(("kind", "expired"), [("ephemeral_5m_input_tokens", 1), ("ephemeral_1h_input_tokens", 0)])
@pytest.mark.parametrize("compacted", [False, True])
def test_the_cache_lifetime_and_compactions_are_read_from_the_log(tmp_path, kind, expired, compacted):
    s = Session()
    s.says("go")
    for index, (minute, read, write) in enumerate([("00", 0, 50_000), ("30", 0, 51_000)]):
        if index and compacted:
            s.line(type="system", subtype="compact_boundary", timestamp="2026-12-01T10:30:00.000Z")
        usage = {
            "input_tokens": 5, "cache_read_input_tokens": read, "cache_creation_input_tokens": write,
            "cache_creation": {kind: write}, "output_tokens": 9,
        }
        message = {"id": f"m{index}", "model": "claude-x", "stop_reason": "end_turn", "content": [{"type": "text", "text": "x"}], "usage": usage}
        s.line(type="user", message={"role": "user", "content": "more"}, timestamp=f"2026-12-01T10:{minute}:01.000Z")
        s.line(type="assistant", message=message, timestamp=f"2026-12-01T10:{minute}:05.000Z")
    found = by_rule(s.analyze(tmp_path), "AEI-013")
    assert [f.metrics["after_cache_expired"] for f in found] == ([] if compacted else [expired])


def test_a_subagent_joins_the_session_that_started_it(tmp_path):
    main = Session()
    main.says("go")
    main.call("Agent", {"subagent_type": "explorer", "prompt": "look"}, "found", toolUseResult={"agentId": "abc"})
    main.write(tmp_path / "s-1.jsonl")
    sub = Session("abc")
    sub.says("look")
    sub.call(*READ)
    sub.write(tmp_path / "s-1" / "subagents" / "agent-abc.jsonl")
    for path in (tmp_path / "s-1.jsonl", tmp_path):  # the file alone, and a scan of the folder
        (analysis,) = analyze_path(path).analyses
        assert len(analysis.ctx.llm_calls) == 2
        (delegation,) = analysis.ctx.delegations
        assert delegation.child_run_span_id == "run-abc"


@pytest.mark.parametrize(
    ("ids", "prompt"),
    [
        (["aprompt_suggestion-1", "aprompt_suggestion-2", "aprompt_suggestion-3"], "Suggest the next step"),
        (["a1", "a2", "a3"], "Warmup"),
    ],
)
def test_helpers_that_claude_code_starts_for_itself_are_not_delegations(tmp_path, ids, prompt):
    main = Session()
    main.says("go")
    main.call(*READ)
    for agent_id in ids:
        helper = Session(agent_id)
        helper.says(prompt)
        helper.messages = 1
        helper.reply([{"type": "text", "text": "ok"}])
        helper.write(tmp_path / "s-1" / "subagents" / f"agent-{agent_id}.jsonl")
    analysis = main.analyze(tmp_path)
    assert not by_rule(analysis, "AEI-006", include_insufficient=True)
    assert len(analysis.ctx.llm_calls) == 4  # their tokens still count
    assert analysis.totals.input_tokens == 4000


def test_the_same_task_given_to_three_subagents_is_still_found(tmp_path):
    main = Session()
    main.says("go")
    for agent_id in ("a1", "a2", "a3"):
        main.call("Agent", {"subagent_type": "explorer", "prompt": "Warmup"}, "same", toolUseResult={"agentId": agent_id})
        sub = Session(agent_id)
        sub.says("Warmup")
        sub.messages = 1
        sub.reply([{"type": "text", "text": "ok"}])
        sub.write(tmp_path / "s-1" / "subagents" / f"agent-{agent_id}.jsonl")
    analysis = main.analyze(tmp_path)
    assert len(analysis.ctx.delegations) == 3
    assert len(by_rule(analysis, "AEI-006")) == 1


def test_subagents_that_a_workflow_started_belong_to_the_session(tmp_path):
    main = Session()
    main.says("go")
    main.call(*READ)
    main.write(tmp_path / "s-1.jsonl")
    for agent_id in ("w1", "w2", "w3"):
        sub = Session(agent_id)
        sub.says(f"task {agent_id}")
        sub.call(*READ)
        sub.write(tmp_path / "s-1" / "subagents" / "workflows" / "wf_1" / f"agent-{agent_id}.jsonl")
    for path in (tmp_path / "s-1.jsonl", tmp_path):
        (analysis,) = analyze_path(path).analyses
        assert analysis.trace_id == "s-1" and len(analysis.ctx.llm_calls) == 4
        assert not analysis.actionable_findings  # each agent read the file once


def test_a_workflow_that_starts_agents_with_one_prompt_is_not_repeated_delegation(tmp_path):
    """The log does not say who started them, so it cannot show one agent handing out a task again."""
    main = Session()
    main.says("go")
    main.call(*READ)
    for agent_id in ("w1", "w2", "w3", "w4"):
        sub = Session(agent_id)
        sub.says("Follow the instructions in your task file")
        sub.messages = 1
        sub.reply([{"type": "text", "text": "ok"}])
        sub.write(tmp_path / "s-1" / "subagents" / "workflows" / "wf_1" / f"agent-{agent_id}.jsonl")
    analysis = main.analyze(tmp_path)
    assert not by_rule(analysis, "AEI-006", include_insufficient=True)
    assert analysis.avoidable.total_tokens == 0
    assert analysis.totals.input_tokens == 5000


def test_a_scan_that_starts_inside_the_session_folder_reads_the_subagents(tmp_path, monkeypatch):
    Session().write(tmp_path / "s-1.jsonl")
    sub = Session("abc")
    sub.says("look")
    sub.call(*READ)
    sub.write(tmp_path / "s-1" / "subagents" / "agent-abc.jsonl")
    for folder in (tmp_path / "s-1", tmp_path / "s-1" / "subagents"):
        monkeypatch.chdir(folder)
        for path in (folder, "."):
            (analysis,) = analyze_path(path).analyses
            assert analysis.trace_id == "s-1/abc"


def test_one_unreadable_file_does_not_stop_a_folder_scan(tmp_path):
    (tmp_path / "bad.json").write_bytes(b"\xff\xfe{")
    (tmp_path / "deep.jsonl").write_text("[" * 200_000, encoding="utf-8")
    s = Session()
    s.says("go")
    s.call(*READ)
    s.write(tmp_path / "s-1.jsonl")
    assert [a.trace_id for a in analyze_path(tmp_path).analyses] == ["s-1"]


def test_unicode_line_separators_inside_a_record_do_not_split_it(tmp_path):
    s = Session()
    s.says("one\u2028two\x85three")
    s.call(*READ)
    (analysis,) = analyze_path(s.write(tmp_path / "s-1.jsonl")).analyses
    assert analysis.quality.invalid_events == 0


def test_no_content_survives_ingestion(tmp_path):
    s = Session()
    s.says("secret-prompt")
    s.call("Bash", {"command": "echo secret-argument"}, "secret-result")
    s.call("Bash", {"command": "false"}, "secret-error", error=True)
    events = json.dumps([e.to_dict() for e in s.analyze(tmp_path).graph.sorted_events()], default=str)
    assert "secret" not in events


@pytest.mark.parametrize("command", ["git status", "cd x && ls -la | wc -l", "grep -rn foo src 2>/dev/null", "git log --oneline 2>&1 | head"])
def test_plainly_read_only_commands(command):
    assert command_is_read_only(command)


@pytest.mark.parametrize("command", ["echo x > f", "git checkout main", "cat $(make)", "ls; rm f", "npm test", "sed -i s/a/b/ f", "git diff --output=f", "tee f"])
def test_anything_unclear_is_not_read_only(command):
    assert not command_is_read_only(command)
