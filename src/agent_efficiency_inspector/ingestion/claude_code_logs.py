"""Find Claude Code's session logs on this computer. Nothing is written and nothing is sent."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# Claude Code shortens long folder names and adds a hash, so only this many characters are compared.
_COMPARED_CHARS = 180


@dataclass(frozen=True)
class SessionFile:
    path: Path
    modified: float
    size: int  # with its subagents


def log_folders(environ: Mapping[str, str] | None = None, home: Path | None = None) -> list[tuple[Path, str]]:
    """Where Claude Code keeps sessions, each with a label that does not reveal the user name."""
    env = os.environ if environ is None else environ
    configured = [part.strip() for part in env.get("CLAUDE_CONFIG_DIR", "").split(",") if part.strip()]
    if configured:
        return [(Path(part).expanduser() / "projects", "projects in the folder that CLAUDE_CONFIG_DIR names") for part in configured]
    base = home or Path.home()
    return [
        (base / ".claude" / "projects", "~/.claude/projects"),
        (base / ".config" / "claude" / "projects", "~/.config/claude/projects"),
    ]


def folder_name(project: str) -> str:
    """The name Claude Code gives a project's log folder: every other character becomes a dash."""
    return re.sub(r"[^A-Za-z0-9]", "-", project)


def _matches(folder: str, wanted: str) -> bool:
    # Windows ignores case, and Claude Code has written drive letters both ways.
    return folder[:_COMPARED_CHARS].casefold() == wanted[:_COMPARED_CHARS].casefold()


def find_sessions(folders: list[Path], project: str | None = None) -> tuple[list[SessionFile], int]:
    """Session files, newest first, and how many places could not be read.

    Subagent logs are read with their session. Very old versions kept them beside the session, as
    ``agent-*.jsonl``, without saying which one they belong to; those are left out.
    """
    wanted = None
    if project is not None:
        given = Path(project).expanduser()
        # An absolute Windows path is kept as typed when this runs elsewhere, for example in WSL.
        wanted = folder_name(project if re.match(r"[A-Za-z]:[\\/]", project) else str(given.resolve()))
    found: list[SessionFile] = []
    unreadable = 0
    for root in folders:
        try:
            projects = [p for p in root.iterdir() if p.is_dir() and (wanted is None or _matches(p.name, wanted))]
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            unreadable += 1
            continue
        for folder in projects:
            try:
                files = [p for p in folder.iterdir() if p.suffix == ".jsonl" and not p.name.startswith("agent-")]
            except OSError:
                unreadable += 1
                continue
            for path in files:
                try:
                    info = path.stat()
                    size = info.st_size + sum(p.stat().st_size for p in (path.with_suffix("") / "subagents").rglob("agent-*.jsonl"))
                    found.append(SessionFile(path, info.st_mtime, size))
                except OSError:
                    unreadable += 1
    found.sort(key=lambda s: (-s.modified, str(s.path)))
    return found, unreadable
