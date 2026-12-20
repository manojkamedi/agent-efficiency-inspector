from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml

from agent_efficiency_inspector.cli.main import _file_stems, main
from agent_efficiency_inspector.schema import SchemaValidator

PRIMARY = "examples/multi_agent_research_loop.json"
NORMAL = "examples/normal_execution.json"


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_analyze_text_is_the_default_and_succeeds(capsys, project_root, pricing_path):
    code, out, _ = run(capsys, "analyze", project_root / PRIMARY, "--pricing", pricing_path)
    assert code == 0 and "AEI-006" in out and "USD 0.192756" in out and "no LLM used" in out


@pytest.mark.parametrize("fmt", ["text", "markdown", "github"])
def test_names_in_a_trace_cannot_drive_the_terminal_or_forge_ci_commands(capsys, tmp_path, fmt):
    name = "x\x1b[2J\x9b1m\r\n::error::FORGED"
    event = {"trace_id": "t", "event_type": "tool_call", "tool_name": name, "agent_name": name, "tool_arguments": {}, "tool_result": "same"}
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{**event, "span_id": f"s{i}", "timestamp": f"2026-01-15T10:00:0{i}Z"} for i in range(6)]), encoding="utf-8")
    code, out, _ = run(capsys, "analyze", path, "--format", fmt)
    assert code == 0 and "FORGED" in out
    assert not any(ord(c) < 32 and c != "\n" or 127 <= ord(c) < 160 for c in out)
    assert not any(line.startswith("::error::") for line in out.splitlines())


def test_a_wrapped_name_after_a_unicode_space_cannot_forge_a_ci_command(capsys, tmp_path):
    # 70 characters of padding make the text report wrap just before the no-break space.
    name = "a" * 70 + " \u00a0::error::FORGED"
    event = {"trace_id": "t", "event_type": "tool_call", "tool_name": name, "agent_name": name, "tool_arguments": {}, "tool_result": "same"}
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{**event, "span_id": f"s{i}", "timestamp": f"2026-01-15T10:00:0{i}Z"} for i in range(6)]), encoding="utf-8")
    code, out, _ = run(capsys, "analyze", path)
    assert code == 0 and "FORGED" in out
    assert not any(line.lstrip().startswith("::") for line in out.split("\n"))


def test_bracket_ci_commands_are_broken_in_every_output(capsys, tmp_path):
    name = "##[error]FORGED"
    event = {"trace_id": name, "event_type": "tool_call", "tool_name": name, "agent_name": name, "tool_arguments": {}, "tool_result": "same"}
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{**event, "span_id": f"s{i}", "timestamp": f"2026-01-15T10:00:0{i}Z"} for i in range(6)]), encoding="utf-8")
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps([{**event, "span_id": name, "event_type": 5}]), encoding="utf-8")
    commands = [["analyze", path, "--format", fmt] for fmt in ("text", "markdown", "json", "sarif", "html")]
    commands += [["monitor", "--replay", path], ["validate", invalid]]
    for command in commands:
        _, out, _ = run(capsys, *command)
        assert "FORGED" in out, command
        assert "##[" not in out, command


def test_bracket_ci_commands_are_broken_in_json_logs_and_monitor_files(capsys, tmp_path):
    name = "##[error]FORGED"
    event = {"trace_id": name, "event_type": "tool_call", "tool_name": name, "agent_name": name, "tool_arguments": {}, "tool_result": "same"}
    path, alerts, reports = tmp_path / "t.json", tmp_path / "alerts.jsonl", tmp_path / "reports"
    path.write_text(json.dumps([{**event, "span_id": f"s{i}", "timestamp": f"2026-01-15T10:00:0{i}Z"} for i in range(6)]), encoding="utf-8")
    code, _, err = run(capsys, "--log-level", "info", "--log-format", "json", "monitor", "--replay", path, "--alerts-jsonl", alerts, "--report-dir", reports)
    assert code == 0
    logs = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    assert name in {record.get("trace_id") for record in logs}  # the data itself is unchanged
    (report,) = reports.iterdir()
    for text in (err, alerts.read_text(encoding="utf-8"), report.read_text(encoding="utf-8")):
        assert "FORGED" in text and "##[" not in text


def test_the_eviction_warning_cannot_forge_a_ci_command_at_the_default_log_level(capsys, tmp_path):
    config, path = tmp_path / "c.yaml", tmp_path / "t.json"
    config.write_text("monitor:\n  max_traces: 1\n", encoding="utf-8")
    event = {"span_id": "s", "event_type": "llm_call"}
    path.write_text(json.dumps([{**event, "trace_id": f"##[error]FORGED{i}", "timestamp": f"2026-01-15T10:00:0{i}Z"} for i in range(3)]), encoding="utf-8")
    code, _, err = run(capsys, "--log-format", "json", "monitor", "--replay", path, "--config", config)
    assert code == 0 and "trace evicted" in err and "FORGED" in err and "##[" not in err


def test_analyze_json_validates_and_matches_known_totals(capsys, project_root, pricing_path):
    code, out, _ = run(capsys, "analyze", project_root / PRIMARY, "--format", "json", "--pricing", pricing_path)
    report = json.loads(out)
    assert code == 0 and SchemaValidator("report").errors(report) == []
    tokens = report["token_consumption"]
    assert (tokens["input_tokens"], tokens["output_tokens"], tokens["cached_input_tokens"], tokens["llm_requests"]) == (113200, 3800, 4200, 16)
    assert tokens["estimated_avoidable_tokens"]["total_tokens"] == 58440
    assert {f["rule_id"] for f in report["findings"]} == {"AEI-003", "AEI-004", "AEI-006", "AEI-011"}


@pytest.mark.parametrize("fmt, needle", [("markdown", "## Execution overview"), ("html", "report-data"), ("sarif", '"version": "2.1.0"'), ("github", "::error title=AEI-006")])
def test_other_formats(capsys, project_root, fmt, needle):
    code, out, _ = run(capsys, "analyze", project_root / PRIMARY, "--format", fmt)
    assert code == 0 and needle in out


def test_analyze_to_file_and_per_trace_directory(capsys, project_root, tmp_path):
    out_file = tmp_path / "r.md"
    assert run(capsys, "analyze", project_root / PRIMARY, "--format", "markdown", "-o", out_file)[0] == 0
    assert out_file.read_text(encoding="utf-8").startswith("# Agent efficiency report")
    out_dir = tmp_path / "per-trace"
    code, _, err = run(capsys, "analyze", project_root / "examples", "--format", "json", "--output-dir", out_dir)
    assert code == 0 and len(list(out_dir.glob("*.json"))) == 4 and "wrote 4 report(s)" in err


def test_directory_analysis_yields_a_batch_report(capsys, project_root):
    code, out, _ = run(capsys, "analyze", project_root / "benchmarks" / "synthetic_traces", "--format", "json")
    batch = json.loads(out)
    assert code == 0 and batch["batch"] is True and batch["summary"]["traces"] == 25
    assert SchemaValidator("report").errors(batch) == []


def test_fail_on_sets_the_exit_code_for_ci(capsys, project_root):
    assert run(capsys, "analyze", project_root / PRIMARY, "--format", "github", "--fail-on", "high")[0] == 1
    assert run(capsys, "analyze", project_root / PRIMARY, "--format", "github", "--fail-on", "critical")[0] == 0
    assert run(capsys, "analyze", project_root / NORMAL, "--format", "github", "--fail-on", "low")[0] == 0


def test_min_severity_hides_lower_findings(capsys, project_root):
    _, out, _ = run(capsys, "analyze", project_root / PRIMARY, "--format", "json", "--min-severity", "high")
    assert {f["severity"] for f in json.loads(out)["findings"]} <= {"high", "critical"}


def test_errors_exit_with_status_two(capsys, tmp_path):
    code, _, err = run(capsys, "analyze", tmp_path / "missing.json")
    assert code == 2 and "error:" in err
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert run(capsys, "analyze", bad)[0] == 2
    assert run(capsys, "analyze", NORMAL, "--config", tmp_path / "none.yaml")[0] == 2


def test_compare_command(capsys, project_root, pricing_path):
    code, out, _ = run(capsys, "compare", project_root / "benchmarks/synthetic_traces/multi_agent_research_loop.json", project_root / "benchmarks/synthetic_traces/multi_agent_research_optimized.json", "--pricing", pricing_path)
    assert code == 0 and "BASELINE vs OPTIMIZED" in out and "AEI-006" in out
    code, out, _ = run(capsys, "compare", project_root / "benchmarks/synthetic_traces/multi_agent_research_loop.json", project_root / "benchmarks/synthetic_traces/multi_agent_research_optimized.json", "--format", "json")
    assert json.loads(out)["findings"]["resolved"]


def test_rules_list_and_show(capsys):
    code, out, _ = run(capsys, "rules", "list")
    assert code == 0 and all(f"AEI-{n:03d}" in out for n in range(1, 13))
    _, out, _ = run(capsys, "rules", "list", "--format", "json")
    assert len(json.loads(out)) == 13
    _, out, _ = run(capsys, "rules", "show", "aei-003")
    assert json.loads(out)["rule_id"] == "AEI-003"
    assert run(capsys, "rules", "show", "AEI-404")[0] == 2


def test_config_validate_default_example_and_invalid(capsys, tmp_path, project_root):
    good = tmp_path / "good.yaml"
    good.write_text(run(capsys, "config", "default")[1], encoding="utf-8")
    code, out, _ = run(capsys, "config", "validate", good)
    assert code == 0 and "OK" in out
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump({"rules": {"AEI-003": {"min_repeets": 3}, "AEI-777": {}}}), encoding="utf-8")
    code, out, _ = run(capsys, "config", "validate", bad)
    assert code == 2 and "INVALID" in out and "unknown threshold" in out and "unknown rule id" in out
    pricing = tmp_path / "pricing.yaml"
    pricing.write_text(run(capsys, "config", "pricing-example")[1], encoding="utf-8")
    assert run(capsys, "config", "validate", pricing)[0] == 0


def test_validate_command_reports_invalid_events(capsys, tmp_path, project_root):
    assert run(capsys, "validate", project_root / PRIMARY)[0] == 0
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"trace_id": "t", "span_id": "s", "event_type": "llm_call"}) + "\n", encoding="utf-8")
    code, out, _ = run(capsys, "validate", bad)
    assert code == 2 and "1 invalid" in out


def test_dashboard_command(capsys, project_root, tmp_path):
    target = tmp_path / "dash.html"
    assert run(capsys, "dashboard", project_root / "benchmarks" / "synthetic_traces", "-o", target)[0] == 0
    html = target.read_text(encoding="utf-8")
    assert "Agent efficiency dashboard" in html and "report-data" in html


def test_schema_export_writes_four_schemas(capsys, tmp_path):
    assert run(capsys, "schema", "--out", tmp_path / "schemas")[0] == 0
    assert sorted(p.name for p in (tmp_path / "schemas").iterdir()) == ["config.schema.json", "event.schema.json", "finding.schema.json", "report.schema.json"]


def test_monitor_replay_runs_the_live_engine(capsys, project_root, tmp_path):
    alerts = tmp_path / "alerts.jsonl"
    reports = tmp_path / "reports"
    code, out, err = run(capsys, "monitor", "--replay", project_root / PRIMARY, "--alerts-jsonl", alerts, "--report-dir", reports)
    assert code == 0 and "AEI-006" in out and "finalized 1 trace(s)" in err
    assert alerts.exists() and len(list(reports.glob("*.json"))) == 1


def test_monitor_refuses_remote_binding_and_listens_locally(capsys):
    assert run(capsys, "monitor", "--endpoint", "0.0.0.0:0")[0] == 2
    code, _, err = run(capsys, "monitor", "--endpoint", "127.0.0.1:0", "--duration", "0.2")
    assert code == 0 and "listening for OTLP/JSON" in err


def test_structured_logging_is_json_on_stderr_and_carries_no_content(capsys, project_root):
    code, out, err = run(capsys, "--log-level", "info", "--log-format", "json", "monitor", "--replay", project_root / PRIMARY)
    assert code == 0
    records = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    assert {"ts", "level", "logger", "message"} <= set(records[0])
    finalized = next(r for r in records if r["message"] == "trace finalized")
    assert finalized["complete"] is True and finalized["trace_id"] == "trace-research-loop-001"
    assert any(r["message"] == "alert" and r["rule_id"] == "AEI-006" for r in records)
    assert "search_docs" not in err  # ids, counts and rule names only


def test_default_logging_is_quiet(capsys, project_root):
    code, _, err = run(capsys, "analyze", project_root / NORMAL, "--format", "json")
    assert code == 0 and err == ""


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0 and "0.1.0" in capsys.readouterr().out


def test_module_entry_point_runs(project_root):
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-m", "agent_efficiency_inspector", "rules", "list", "--format", "json"], capture_output=True, text=True, cwd=project_root, env={"PYTHONPATH": str(project_root / "src"), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")})
    assert result.returncode == 0 and len(json.loads(result.stdout)) == 13
    assert Path(project_root / "pyproject.toml").exists()


@pytest.mark.parametrize(
    ("trace_ids", "stems"),
    [
        (["a/b", "a:b", "a_b"], {"a_b", "a_b-2", "a_b-3"}),
        (["Run", "run"], {"Run", "run-2"}),  # the same file on Windows and macOS
        (["a/b", "a:b", "a_b-2"], {"a_b", "a_b-2", "a_b-2-2"}),
        (["x" * 300, "x" * 301], {"x" * 100, "x" * 100 + "-2"}),
        (["\u00e9" * 150], {"\u00e9" * 50}),  # two bytes each, so the limit is 50 characters
        (["\uac00", "\u1100\u1161"], {"\uac00", "\u1100\u1161-2"}),  # one Korean syllable, the same file on macOS
        (["CON", "nul.x", "com1", "LPT\u00b9", "console"], {"CON_", "nul_.x", "com1_", "LPT\u00b9_", "console"}),  # Windows devices
        (["nul", "nul_"], {"nul_", "nul_-2"}),
    ],
)
@pytest.mark.parametrize("command", ["analyze", "monitor"])
def test_every_trace_gets_its_own_report_file(capsys, tmp_path, command, trace_ids, stems):
    event = {"span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"}
    path, out_dir = tmp_path / "t.json", tmp_path / "out"
    path.write_text(json.dumps([{**event, "trace_id": t} for t in trace_ids]), encoding="utf-8")
    if command == "analyze":
        code, _, _ = run(capsys, "analyze", path, "--format", "json", "--output-dir", out_dir)
    else:
        code, _, _ = run(capsys, "monitor", "--replay", path, "--report-dir", out_dir)
    files = list(out_dir.iterdir())
    assert code == 0 and {f.stem for f in files} == stems
    written = {json.loads(f.read_text(encoding="utf-8"))["execution_overview"]["trace_id"] for f in files}
    assert written == set(trace_ids)


def test_the_same_trace_id_in_two_files_keeps_both_reports(capsys, tmp_path):
    traces = tmp_path / "traces"
    traces.mkdir()
    event = {"trace_id": "t", "span_id": "s", "event_type": "llm_call", "timestamp": "2026-01-15T10:00:00Z"}
    for name in ("one.json", "two.json"):
        (traces / name).write_text(json.dumps([event]), encoding="utf-8")
    code, _, _ = run(capsys, "analyze", traces, "--format", "json", "--output-dir", tmp_path / "out")
    assert code == 0 and {f.name for f in (tmp_path / "out").iterdir()} == {"t.json", "t-2.json"}


def test_naming_many_reports_with_one_trace_id_is_fast():
    reports = [{"execution_overview": {"trace_id": "t"}}] * 20_000
    start = time.perf_counter()
    stems = _file_stems(reports)
    assert time.perf_counter() - start < 5  # quadratic search took over 20 seconds
    assert len(set(stems)) == 20_000 and stems[-1] == "t-20000"
