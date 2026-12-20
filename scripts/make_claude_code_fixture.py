"""Write tests/fixtures/claude_code: three invented Claude Code sessions, in the shape of real logs.

    python scripts/make_claude_code_fixture.py

Nothing in them comes from a real session. The README's example output is made from them.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "claude_code" / "projects" / "-home-dev-invented-shop"


class Log:
    def __init__(self, session: str, start: str) -> None:
        self.session, self.now = session, datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
        self.lines: list[dict[str, Any]] = []
        self.context = self.cached = self.replies = 0

    def line(self, **fields: Any) -> None:
        stamp = self.now.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.lines.append({"sessionId": self.session, "isSidechain": False, "timestamp": stamp, "version": "2.1.330", **fields})
        self.now += timedelta(seconds=4)

    def says(self, text: str, after_minutes: float = 0) -> None:
        self.now += timedelta(minutes=after_minutes)
        if after_minutes > 60:
            self.cached = 0
        self.line(type="user", message={"role": "user", "content": text})

    def step(self, tool: str, arguments: dict[str, Any], result: str, grows: int = 1500) -> None:
        self.replies += 1
        self.context += grows
        tool_id = f"toolu_{self.session[:4]}_{self.replies}"
        usage = {
            "input_tokens": 4, "cache_read_input_tokens": self.cached, "cache_creation_input_tokens": self.context - self.cached,
            "cache_creation": {"ephemeral_1h_input_tokens": self.context - self.cached, "ephemeral_5m_input_tokens": 0}, "output_tokens": 320,
        }
        self.cached = self.context
        block = {"type": "tool_use", "id": tool_id, "name": tool, "input": arguments}
        message = {"id": f"msg_{self.session[:4]}_{self.replies}", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [block], "usage": usage}
        self.line(type="assistant", message=message)
        self.line(type="user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": result}]})

    def limit(self) -> None:
        text = [{"type": "text", "text": "You've hit your limit"}]
        self.line(type="assistant", isApiErrorMessage=True, error="rate_limit", message={"id": "limit", "role": "assistant", "model": "<synthetic>", "content": text})

    def write(self) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{self.session}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in self.lines), encoding="utf-8", newline="\n")


def build() -> None:
    long = Log("3f1c09aa-0000-4000-8000-000000000001", "2026-12-01T10:00:00")
    long.context = 90_000
    long.says("Add a discount field to the invented checkout")
    for n in range(60):
        if n == 35:
            long.says("Carry on", after_minutes=190)
        long.step("Edit", {"file_path": f"/shop/part{n}.py", "old_string": "a", "new_string": "b"}, f"updated {n}")
    long.write()

    repeat = Log("81b7e2dd-0000-4000-8000-000000000002", "2026-12-02T10:00:00")
    repeat.context = 40_000
    repeat.says("Explain the invented price rules")
    for n in range(12):
        repeat.step("Read", {"file_path": f"/shop/rules{n % 10}.py"}, f"rule {n % 10}")
    repeat.write()

    limited = Log("c4d05e61-0000-4000-8000-000000000003", "2026-12-03T10:00:00")
    limited.context = 30_000
    limited.says("Write tests for the invented basket")
    for n in range(8):
        limited.step("Write", {"file_path": f"/shop/test{n}.py", "content": str(n)}, "created")
    limited.limit()
    limited.write()


if __name__ == "__main__":
    build()
