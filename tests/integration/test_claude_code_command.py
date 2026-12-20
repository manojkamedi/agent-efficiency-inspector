"""The command that needs no path. Sessions are invented (scripts/make_claude_code_fixture.py)."""

from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_efficiency_inspector.accounting.claude_prices import input_cost
from agent_efficiency_inspector.analysis import analyze_path
from agent_efficiency_inspector.ingestion import claude_code_logs
from agent_efficiency_inspector.ingestion.claude_code_logs import (
    find_sessions,
    folder_name,
    log_folders,
)
from agent_efficiency_inspector.schema.models import CanonicalEvent, EventType
from tests.integration.test_real_formats import READ, Session

cli = importlib.import_module("agent_efficiency_inspector.cli.main")
FIXTURE = Path(__file__).parents[1] / "fixtures" / "claude_code" / "projects"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder with Claude Code logs, an hour old."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    logs = tmp_path / ".claude" / "projects"
    shutil.copytree(FIXTURE, logs)
    age(logs)
    return logs


def age(logs: Path, seconds: float = 3600) -> None:
    for n, path in enumerate(sorted(logs.rglob("*.jsonl"))):
        os.utime(path, (time.time() - seconds + n, time.time() - seconds + n))


def run(capsys, *argv):
    code = cli.main(["claude-code", *map(str, argv)])
    out = capsys.readouterr()
    return code, " ".join(out.out.split()), " ".join(out.err.split())


def test_it_needs_no_path_and_starts_with_the_dearest_finding(home, capsys):
    code, out, _ = run(capsys)
    assert code == 0 and "3 sessions, 2026-12-01 to 2026-12-03" in out
    assert "of your input cost was re-reading conversations from the cache" in out
    assert out.index("(AEI-013)") < out.index("(AEI-003)")
    assert "1 session ended on an error, so the work may be unfinished (rate_limit 1)" in out
    assert "COULD NOT CHECK" in out and "Context replay" in out


def test_the_readme_shows_what_the_command_prints(home, capsys):
    cli.main(["claude-code"])
    printed = re.sub(r"\d\d:\d\d", "HH:MM", capsys.readouterr().out).strip()
    readme = (Path(__file__).parents[2] / "README.md").read_text(encoding="utf-8")
    shown = re.search(r"\$ agent-efficiency-inspector claude-code\n\n(.*?)```", readme, re.S)
    assert shown and re.sub(r"\d\d:\d\d", "HH:MM", shown[1]).strip() == printed


def test_last_takes_the_newest_sessions(home, capsys):
    assert "1 session, 2026-12-03 to 2026-12-03" in run(capsys, "--last", 1)[1]
    with pytest.raises(SystemExit):
        cli.main(["claude-code", "--last", "0"])


def test_nothing_wrong_is_said_plainly_with_what_was_not_checked(home, capsys):
    _, out, _ = run(capsys, "--last", 1)
    assert "Nothing found by the checks that could run." in out
    assert "does not prove that nothing was wasted" in out


def test_no_logs_says_where_it_looked_without_the_user_name(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "secret-user")
    code, out, err = run(capsys)
    assert code == 2 and not out
    assert "no Claude Code logs found. Looked in ~/.claude/projects" in err and "secret-user" not in err


def test_the_folder_that_claude_code_is_told_to_use(tmp_path, monkeypatch, capsys):
    shutil.copytree(FIXTURE, tmp_path / "elsewhere" / "projects")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "elsewhere"))
    assert "3 sessions" in run(capsys)[1]
    assert log_folders({}, tmp_path)[0][0] == tmp_path / ".claude" / "projects"


@pytest.mark.parametrize(
    ("project", "folder"),
    [
        (r"C:\Users\dev\My App", "C--Users-dev-My-App"),
        (r"c:\Users\dev\My App", "C--Users-dev-My-App"),
        ("C:/Users/dev/My App", "c--Users-dev-My-App"),
    ],
)
def test_windows_project_paths(tmp_path, project, folder):
    (tmp_path / folder).mkdir()
    (tmp_path / folder / "s.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / "C--Users-dev-Other").mkdir()
    (tmp_path / "C--Users-dev-Other" / "t.jsonl").write_text("{}\n", encoding="utf-8")
    found, _ = find_sessions([tmp_path], project)
    assert [s.path.name for s in found] == ["s.jsonl"]


def test_one_project_only(home, capsys, tmp_path):
    project = tmp_path / "my.app"
    project.mkdir()
    s = Session()
    s.says("go")
    s.call(*READ)
    s.write(home / folder_name(str(project.resolve())) / "s-1.jsonl")
    assert "1 session" in run(capsys, "--project", project)[1]
    code, _, err = run(capsys, "--project", tmp_path / "secret-client")
    assert code == 2 and "no Claude Code logs for that project" in err and "secret-client" not in err


def test_a_session_that_is_still_being_written(home, capsys):
    newest = sorted(home.rglob("*.jsonl"))[-1]
    data = newest.read_bytes()
    newest.write_bytes(data + '{"type":"assistant","message":{"content":"é'.encode()[:-1])
    age(home)
    code, out, err = run(capsys, "--last", 1)
    assert code == 0 and not err
    assert "1 session may still be running" in out
    assert "ended on an error" not in out  # it may be about to retry
    (analysis,) = analyze_path(newest).analyses
    assert analysis.quality.invalid_events == 0


def test_unreadable_files_are_counted_not_fatal_and_not_named(home, capsys, monkeypatch):
    (home / "-home-secret-client").mkdir()
    (home / "-home-secret-client" / "bad.jsonl").write_bytes(b"\xff\xfe\x00not json")
    real = Path.open

    def locked(self, *args, **kwargs):
        if self.name.startswith("81b7e2dd"):
            raise PermissionError(13, "denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", locked)
    code = cli.main(["--log-level", "debug", "--log-format", "json", "claude-code"])
    out = capsys.readouterr()
    assert code == 0 and "2 sessions" in out.out and "Left out: 2 files could not be read" in out.out
    assert "secret" not in out.out + out.err and "invented" not in out.out + out.err


def test_a_locked_file_does_not_stop_a_folder_analysis(home, monkeypatch):
    real = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError()) if self.name.startswith("81b7e2dd") else real(self, *a, **k))
    batch = analyze_path(home)
    assert len(batch.analyses) == 2 and "PermissionError" in batch.skipped[0]


def test_a_log_too_large_to_hold_is_left_out_and_said(home, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_MAX_SESSION_BYTES", 20_000)
    _, out, _ = run(capsys)
    assert "2 sessions" in out and "Left out: 1 file larger than 1 GB" in out


def test_a_session_copied_into_a_resumed_one_is_counted_once(home, capsys):
    first = sorted(home.rglob("*.jsonl"))[0]
    _, before, _ = run(capsys)
    copy = [{**json.loads(line), "sessionId": "resumed"} for line in first.read_text(encoding="utf-8").splitlines()]
    (first.parent / "resumed.jsonl").write_text("".join(json.dumps(x) + "\n" for x in copy), encoding="utf-8")
    age(home)
    _, after, _ = run(capsys)
    calls = r"([\d,]+) model calls, ([\d.]+ \w+) input"
    assert re.search(calls, before)[0] == re.search(calls, after)[0]
    assert re.search(r"\(AEI-013\) (\d+)", before)[1] == re.search(r"\(AEI-013\) (\d+)", after)[1]


def test_no_content_or_folder_name_in_the_output(home, capsys):
    s = Session()
    s.says("secret-prompt")
    for _ in range(2):
        s.call("Bash", {"command": "cat secret-argument"}, "secret-result")
    s.write(home / "-home-secret-client" / "s-1.jsonl")
    code, out, err = run(capsys)
    assert code == 0 and "Bash 1" in out
    assert "secret" not in out + err and "invented" not in out + err


def test_nothing_is_written_next_to_the_logs(home, capsys):
    before = {p: p.stat().st_mtime_ns for p in home.rglob("*")}
    run(capsys)
    assert {p: p.stat().st_mtime_ns for p in home.rglob("*")} == before


def test_old_subagent_files_beside_a_session_are_not_sessions(home):
    folder = next(p for p in home.iterdir() if p.is_dir())
    (folder / "agent-1.jsonl").write_text("{}\n", encoding="utf-8")
    assert len(find_sessions([home])[0]) == 3
    assert claude_code_logs.folder_name("/a/b_c.d") == "-a-b-c-d"


def _call(model: str, **tokens: int) -> CanonicalEvent:
    when = datetime(2026, 12, 1, tzinfo=timezone.utc)
    return CanonicalEvent("t", "s", EventType.LLM_CALL, when, model_name=model, **tokens)


@pytest.mark.parametrize(
    ("model", "read"),
    [("claude-opus-5-5", 0.20), ("claude-opus-4-5-20251101", 0.50), ("claude-opus-4-20250514", 1.50), ("us.anthropic.claude-haiku-4-5-20251001-v1:0", 0.10), ("claude-fable-5-2", 0.20)],
)
def test_a_cache_read_has_the_price_of_its_model(model, read):
    cost = input_cost(_call(model, input_tokens=1_000, cached_input_tokens=1_000))
    assert cost is not None and cost.total == pytest.approx(read * 1_000)


def test_long_haiku_prompts_and_unknown_models():
    long = input_cost(_call("claude-haiku-5-5", input_tokens=200_000, cached_input_tokens=200_000))
    assert long is not None and long.read == pytest.approx(0.05 * 200_000)
    assert input_cost(_call("claude-opus-9", input_tokens=10)) is None
    assert input_cost(_call("claude-opus-5-5")) is None
