"""Adapter for Claude Code session transcripts (``~/.claude/projects/<project>/<session>.jsonl``).

How the records map:

* one ``assistant`` message is one LLM call. Claude Code writes a line per content block and
  repeats ``message.id`` and ``usage`` on each, so lines are folded by message id. Early lines
  can carry an unfinished ``output_tokens``; the last line has the final one. Some releases never
  wrote the final one: ``stop_reason`` stays null on every line, and the count is then unknown.
* each ``tool_use`` block is a tool call, closed by the ``tool_result`` with the same id.
* ``Agent`` (formerly ``Task``) calls are delegations. The subagent's own transcript lives in
  ``<session>/subagents/agent-*.jsonl`` and is joined through ``toolUseResult.agentId``. Agents
  that a workflow starts are kept in folders below that one and are joined to the session itself.
  The log does not say who started those, so they are marked ``starter_unknown`` and are never
  read as one agent handing a task to another.
* agents that Claude Code starts for itself (suggesting your next prompt, warming up, compacting)
  are marked ``background_run``. Their tokens count, but nobody delegated work to them.
* ``system`` / ``api_error`` records are transport retries beneath the next LLM call. If no call
  follows, or Claude Code writes its own ``isApiErrorMessage`` reply (an API error, a usage limit),
  the request failed for good and is kept as a failed ``http_request``.

The transcript format is not a documented interface and changes between releases. This was
written against sanitized real sessions of versions 2.1.150 to 2.1.301; see
docs/real-traces.md. Unknown records are skipped.

Repeating a command is only waste if nothing changed in between. ``corpus_fingerprint``
therefore holds a workspace version that moves on whenever something *else* could have changed
the answer: a successful edit, a shell command that is not plainly read-only, a subagent, an
unknown tool, a new user message, or a context compaction (the model no longer has the earlier
result). Doubt always moves the version on, which can hide waste but does not invent it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import Adapter, as_docs

_DELEGATING_TOOLS = {"Agent", "Task"}
# Tools that cannot change the files or state another call reads.
_READ_ONLY_TOOLS = {
    "Read", "Grep", "Glob", "LS", "NotebookRead", "WebFetch", "WebSearch", "ToolSearch",
    "TodoWrite", "TodoRead", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet",
    "BashOutput", "TaskOutput",
}
# Asking again is the point of these, so no two calls count as the same question.
_POLLING_TOOLS = {"BashOutput", "TaskOutput", "Monitor"}
_READ_ONLY_COMMANDS = {
    "cat", "cd", "cut", "diff", "du", "echo", "egrep", "fgrep", "file", "grep", "head", "jq",
    "ls", "nl", "pwd", "rg", "stat", "tail", "tr", "true", "uniq", "wc", "which",
}
_READ_ONLY_GIT = {"blame", "diff", "log", "ls-files", "rev-parse", "show", "status"}
_HARMLESS_REDIRECT = re.compile(r"\d?>\s*/dev/null|\d>&\d")
_POLLING_COMMAND = re.compile(r"(^|[;&|]\s*)(sleep|watch)\b")
# Ids of agents that Claude Code runs for itself, and the whole prompt of the ones it warms up.
_HELPER_IDS = ("aprompt_suggestion-", "acompact-")
_WARMUP_PROMPT = "Warmup"
_HELPER_NAME = "claude-code-helper"
_ERROR_STATUS = re.compile(r"API Error: (\d{3})\b")
_ERROR_CATEGORY = re.compile(r"[a-z][a-z_]{2,40}")
_REJECTED = ("The user doesn't want to proceed", "<tool_use_error>Cancelled:")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _blocks(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    content = _mapping(record.get("message")).get("content")
    return [b for b in content if isinstance(b, Mapping)] if isinstance(content, list) else []


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, Mapping))
    return ""


def _cache_lifetime(usage: Mapping[str, Any]) -> int | None:
    """How long what this call wrote to the cache is kept. The longer one if it wrote both kinds."""
    written = _mapping(usage.get("cache_creation"))
    for key, seconds in (("ephemeral_1h_input_tokens", 3600), ("ephemeral_5m_input_tokens", 300)):
        tokens = written.get(key)
        if isinstance(tokens, int) and tokens > 0:
            return seconds
    return None


def command_is_read_only(command: str) -> bool:
    """True only for commands that plainly change nothing. Anything unclear is False."""
    text = _HARMLESS_REDIRECT.sub("", command)
    if any(token in text for token in (">", "`", "$(", "<(")):
        return False
    for segment in re.split(r"[\n;|&]+", text):
        words = segment.split()
        if not words:
            continue
        if words[0] == "git":
            if len(words) < 2 or words[1] not in _READ_ONLY_GIT or "--output" in segment:
                return False
        elif words[0] not in _READ_ONLY_COMMANDS:
            return False
    return True


def _may_change_workspace(tool: str, arguments: Mapping[str, Any]) -> bool:
    if tool == "Bash":
        return not command_is_read_only(str(arguments.get("command", "")))
    return tool not in _READ_ONLY_TOOLS


def _is_polling(tool: str, arguments: Mapping[str, Any]) -> bool:
    return tool in _POLLING_TOOLS or (
        tool == "Bash" and bool(_POLLING_COMMAND.search(str(arguments.get("command", ""))))
    )


def _is_human_message(record: Mapping[str, Any]) -> bool:
    """A typed prompt, as opposed to a tool result or text that Claude Code injected."""
    if record.get("isMeta"):
        return False
    content = _mapping(record.get("message")).get("content")
    return isinstance(content, str) or any(b.get("type") == "text" for b in _blocks(record))


@dataclass
class _Run:
    """One agent's transcript while it is being read."""

    span_id: str
    agent_id: str | None
    raw: dict[str, Any]
    last_timestamp: Any = None
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    changes: int = 0
    own_changes: Counter[str] = field(default_factory=Counter)
    api_errors: list[Mapping[str, Any]] = field(default_factory=list)
    is_helper: bool = False
    compacted: bool = False


class ClaudeCodeAdapter(Adapter):
    name = "claude-code"
    description = "Claude Code session transcript (JSONL), including its subagent transcripts."

    def can_handle(self, doc: Any) -> bool:
        return any(
            isinstance(d, Mapping)
            and d.get("type") in ("user", "assistant")
            and "sessionId" in d
            and isinstance(d.get("message"), Mapping)
            for d in as_docs(doc)
        )

    # ---- files ------------------------------------------------------------------------
    def companion_files(self, path: Path) -> list[Path]:
        return sorted((path.with_suffix("") / "subagents").rglob("agent-*.jsonl"))

    def is_companion(self, path: Path, root: Path) -> bool:
        if not (path.name.startswith("agent-") and path.suffix == ".jsonl"):
            return False
        # A scan that starts inside the session's folder never reaches the session file itself.
        return any(
            folder.name == "subagents"
            and root in folder.parent.parents
            and folder.parent.with_name(folder.parent.name + ".jsonl").is_file()
            for folder in path.parents
        )

    # ---- records ----------------------------------------------------------------------
    def to_raw_events(self, doc: Any) -> Iterator[dict[str, Any]]:
        records = [d for d in as_docs(doc) if isinstance(d, Mapping)]
        main = [r for r in records if not r.get("isSidechain")]
        # A file can open with lines copied from an earlier session, so the last id is its own.
        ids = [str(r["sessionId"]) for r in (main or records) if r.get("sessionId")]
        if not ids:
            return
        trace_id = ids[-1]
        if not any(r.get("type") in ("user", "assistant") for r in main):
            # A subagent transcript on its own: keep it apart from its parent's trace.
            own_id = next((str(r["agentId"]) for r in records if r.get("agentId")), "sidechain")
            trace_id = f"{trace_id}/{own_id}"

        runs: dict[str | None, _Run] = {}
        events: list[dict[str, Any]] = []
        spawned_by: dict[str, str] = {}
        for record in records:
            if record.get("type") not in ("user", "assistant", "system") or not record.get("timestamp"):
                continue
            agent_id = str(record.get("agentId") or "sidechain") if record.get("isSidechain") else None
            run = runs.get(agent_id)
            if run is None:
                run = runs[agent_id] = self._start_run(record, trace_id, agent_id)
                events.append(run.raw)
            if record["type"] == "assistant" and record.get("isApiErrorMessage"):
                self._failed_request(run, events, record)
            elif record["type"] == "assistant":
                self._assistant(record, run, events)
            elif record["type"] == "user":
                self._user(record, run, spawned_by)
            elif record.get("subtype") == "api_error":
                run.api_errors.append(record)
            elif record.get("subtype") == "compact_boundary":
                run.changes += 1
                run.compacted = True
            run.last_timestamp = record["timestamp"]

        main_run = runs.get(None)
        for agent_id, run in runs.items():
            if run.api_errors:
                self._failed_request(run, events)
            run.raw["end_timestamp"] = run.last_timestamp
            if agent_id is not None:
                if run.is_helper and agent_id not in spawned_by:
                    run.raw["agent_name"] = _HELPER_NAME
                    run.raw["task_text"] = None
                    run.raw["attributes"] = {**run.raw.get("attributes", {}), "background_run": True}
                elif agent_id not in spawned_by:
                    run.raw["attributes"] = {**run.raw.get("attributes", {}), "starter_unknown": True}
                parent = spawned_by.get(agent_id) or (main_run.span_id if main_run else None)
                if parent:
                    run.raw["parent_span_id"] = parent
                # The name it was asked for by, so the run and the delegation are seen as one.
                for spawner in runs.values():
                    target = spawner.calls.get(parent or "", {}).get("target_agent_name")
                    run.raw["agent_name"] = target or run.raw["agent_name"]
        for event in events:
            if event.pop("unfinished", False) and "usage" in event:
                event["usage"].pop("output_tokens", None)
            yield {k: v for k, v in event.items() if v is not None}

    @staticmethod
    def _base(record: Mapping[str, Any], trace_id: str) -> dict[str, Any]:
        return {
            "trace_id": trace_id,
            "timestamp": record["timestamp"],
            "framework_name": "claude-code",
            "session_id": record.get("sessionId"),
        }

    def _start_run(self, record: Mapping[str, Any], trace_id: str, agent_id: str | None) -> _Run:
        name = "main" if agent_id is None else str(record.get("attributionAgent") or "subagent")
        span_id = f"run-{agent_id or 'main'}"
        raw = {**self._base(record, trace_id), "span_id": span_id, "event_type": "agent_run", "agent_name": name}
        if record.get("version"):
            raw["attributes"] = {"claude_code_version": str(record["version"])}
        return _Run(span_id, agent_id, raw, is_helper=(agent_id or "").startswith(_HELPER_IDS))

    def _assistant(self, record: Mapping[str, Any], run: _Run, events: list[dict[str, Any]]) -> None:
        message = _mapping(record.get("message"))
        model = message.get("model")
        if model == "<synthetic>":  # written by Claude Code itself, for example after an interrupt
            return
        if record.get("attributionAgent") and run.raw["agent_name"] == "subagent":
            run.raw["agent_name"] = str(record["attributionAgent"])
        span_id = f"{run.span_id}:{message.get('id') or record.get('uuid')}"
        call = run.calls.get(span_id)
        if call is None:
            call = {
                **self._base(record, run.raw["trace_id"]),
                "span_id": span_id,
                "parent_span_id": run.span_id,
                "event_type": "llm_call",
                "model_provider": "anthropic",
                "model_name": model,
                "status": "ok",
            }
            # The line is written when its first block is done. The wait began at the record before.
            call["timestamp"] = run.last_timestamp or record["timestamp"]
            if run.api_errors:
                call["timestamp"] = run.api_errors[0]["timestamp"]
                self._transport_attempts(record, run, call, events)
            if run.compacted:
                call["attributes"] = {"context_compacted": True}
                run.compacted = False
            run.calls[span_id] = call
            events.append(call)
        call["end_timestamp"] = record["timestamp"]
        if isinstance(message.get("usage"), Mapping):
            call["usage"] = dict(message["usage"])
            lifetime = _cache_lifetime(message["usage"])
            if lifetime:
                call["attributes"] = {**call.get("attributes", {}), "cache_ttl_seconds": lifetime}
        if "stop_reason" in message:
            call["unfinished"] = message["stop_reason"] is None and call.get("unfinished", True)
        for block in _blocks(record):
            if block.get("type") == "text":
                call["output_text"] = call.get("output_text", "") + str(block.get("text", ""))
            elif block.get("type") == "tool_use" and block.get("id"):
                self._tool_use(record, block, run, events)

    def _transport_attempts(
        self, record: Mapping[str, Any], run: _Run, call: Mapping[str, Any], events: list[dict[str, Any]]
    ) -> None:
        base = {
            **self._base(record, run.raw["trace_id"]),
            "parent_span_id": call["span_id"],
            "event_type": "http_request",
            "retry_layer": "transport",
            "tool_arguments": {"target": "model api"},
        }
        for number, failed in enumerate(run.api_errors, start=1):
            events.append({
                **base,
                "span_id": f"{call['span_id']}:attempt-{number}",
                "timestamp": failed["timestamp"],
                "end_timestamp": failed["timestamp"],
                "execution_attempt": number,
                "status": "error",
                "error_type": self._error_type(failed),
            })
        events.append({
            **base,
            "span_id": f"{call['span_id']}:attempt-{len(run.api_errors) + 1}",
            "timestamp": run.last_timestamp or record["timestamp"],
            "end_timestamp": record["timestamp"],
            "execution_attempt": len(run.api_errors) + 1,
            "status": "ok",
        })
        run.api_errors = []

    @staticmethod
    def _error_type(record: Mapping[str, Any]) -> str:
        """A short category. The message itself can quote the request, so it is never used."""
        error = record.get("error")
        if isinstance(error, Mapping):
            kind, status = error.get("type"), error.get("status")
            return kind if kind and isinstance(kind, str) else f"http_{status if isinstance(status, int) else 'error'}"
        if isinstance(error, str) and error != "unknown" and _ERROR_CATEGORY.fullmatch(error):
            return error
        status_text = _ERROR_STATUS.match(_text_of(_mapping(record.get("message")).get("content")))
        return f"http_{status_text[1]}" if status_text else "api_error"

    def _failed_request(
        self, run: _Run, events: list[dict[str, Any]], reply: Mapping[str, Any] | None = None
    ) -> None:
        """A request that got no answer. It has no usage, so it is not counted as a model call."""
        attempts = run.api_errors or ([reply] if reply is not None else [])
        first = str(attempts[0].get("uuid") or f"{len(events)}")
        for number, failed in enumerate(attempts, start=1):
            events.append({
                **self._base(failed, run.raw["trace_id"]),
                "span_id": f"{run.span_id}:failed-{first}-{number}",
                "parent_span_id": run.span_id,
                "operation_id": f"{run.span_id}:failed-{first}",
                "event_type": "http_request",
                "retry_layer": "transport",
                "end_timestamp": failed["timestamp"],
                "execution_attempt": number,
                "status": "error",
                "error_type": self._error_type(failed),
            })
        run.api_errors = []

    def _tool_use(
        self, record: Mapping[str, Any], block: Mapping[str, Any], run: _Run, events: list[dict[str, Any]]
    ) -> None:
        span_id = str(block["id"])
        if span_id in run.calls:
            return
        tool = str(block.get("name") or "unknown")
        arguments = _mapping(block.get("input"))
        event = {
            **self._base(record, run.raw["trace_id"]),
            "span_id": span_id,
            "parent_span_id": run.span_id,
        }
        if tool in _DELEGATING_TOOLS:
            event.update(
                event_type="delegation",
                target_agent_name=str(arguments.get("subagent_type") or "general-purpose"),
                task_text=str(arguments.get("prompt") or "") or None,
            )
        else:
            key = json.dumps([tool, arguments], sort_keys=True, default=str)
            version = f"{run.span_id}:{run.changes - run.own_changes[key]}"
            if _is_polling(tool, arguments):
                version = f"{version}:{span_id}"
            event.update(
                event_type="tool_call",
                tool_name=tool,
                tool_arguments=dict(arguments),
                corpus_fingerprint=f"workspace:{version}",
            )
        run.calls[span_id] = event
        events.append(event)

    def _user(self, record: Mapping[str, Any], run: _Run, spawned_by: dict[str, str]) -> None:
        results = [b for b in _blocks(record) if b.get("type") == "tool_result"]
        if not results:
            if _is_human_message(record):
                if run.last_timestamp is None and run.agent_id is not None:
                    task = _text_of(_mapping(record.get("message")).get("content"))
                    run.raw["task_text"] = task or None
                    run.is_helper = run.is_helper or task.strip() == _WARMUP_PROMPT
                run.changes += 1
            return
        details = _mapping(record.get("toolUseResult"))
        for block in results:
            span_id = str(block.get("tool_use_id"))
            call = run.calls.get(span_id)
            if call is None:
                continue
            content = block.get("content")
            call["end_timestamp"] = record["timestamp"]
            if details.get("agentId"):
                spawned_by[str(details["agentId"])] = span_id
            text = _text_of(content)
            if text.startswith(_REJECTED):
                call["status"] = "cancelled"
                continue
            if block.get("is_error"):
                call.update(status="error", error_type="ToolError", error_message=text[:2000])
            else:
                call["status"] = "ok"
            if call["event_type"] == "delegation":
                call["output_text"] = text or None
                run.changes += 1
                continue
            call["tool_result"] = content if content is not None else ""
            tool, arguments = str(call["tool_name"]), call["tool_arguments"]
            failed_edit = bool(block.get("is_error")) and tool != "Bash"
            if _may_change_workspace(tool, arguments) and not failed_edit:
                run.changes += 1
                run.own_changes[json.dumps([tool, arguments], sort_keys=True, default=str)] += 1
