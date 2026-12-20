"""One short answer for many Claude Code sessions: where the input cost went and what to change.

It holds numbers, dates, shortened session ids, rule names and tool names. Prompts, tool arguments,
results, file names and project folder names never reach it.
"""

from __future__ import annotations

import re
import textwrap
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from ..accounting.claude_prices import InputCost, input_cost
from ..analysis import TraceAnalysis
from ..schema.findings import STATUS_INSUFFICIENT, Finding
from .formatting import fmt_int, join_lines

SMALL_SHARE = 0.01

_ADVICE = {
    "AEI-002": "Tell the agent in its instructions not to start a copy of itself for the same task.",
    "AEI-003": "Usually the agent looks again at something it already has. A line in CLAUDE.md can help, such as "
    '"do not read a file again unless it has changed".',
    "AEI-006": "Give each subagent a different task, or have the first result reused.",
    "AEI-013": "Before a break longer than the cache lifetime (5 minutes or 1 hour), finish the task or run /compact "
    "while the cache is still there. Start a new session for unrelated work.",
}
_NAMES = {
    "AEI-002": "An agent started itself again with the same task",
    "AEI-003": "The same call was made again and nothing had changed",
    "AEI-006": "The same task was given to a subagent again",
    "AEI-013": "Long conversations had to be cached again",
}


@dataclass
class _Group:
    """Every finding of one rule."""

    cost: float = 0.0
    times: int = 0
    sessions: set[str] = field(default_factory=set)
    tools: Counter[str] = field(default_factory=Counter)
    worst: tuple[float, str] = (0.0, "")


@dataclass
class Summary:
    """Totals over sessions. Each is added and then let go, so many sessions fit in memory."""

    sessions: int = 0
    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    output_unknown: int = 0
    cost: float = 0.0
    read_cost: float = 0.0
    unpriced: int = 0
    first: datetime | None = None
    last: datetime | None = None
    largest: tuple[float, str] = (0.0, "")
    ended: Counter[str] = field(default_factory=Counter)
    groups: dict[str, _Group] = field(default_factory=dict)
    states: dict[str, set[str]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    running: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    _seen: set[str] = field(default_factory=set)

    def add(self, analysis: TraceAnalysis, *, ended_on_error: str | None, running: bool = False) -> None:
        label = _label(analysis)
        self.sessions += 1
        self.running += running
        new: dict[str, InputCost] = {}
        total = 0.0
        for call in analysis.ctx.llm_calls:
            # A resumed session can start with a copy of the earlier one. Reply ids tell.
            reply = call.span_id.rsplit(":", 1)[-1]
            if reply in self._seen:
                continue
            self._seen.add(reply)
            self.calls += 1
            self.input_tokens += call.input_tokens or 0
            self.cached_tokens += call.cached_input_tokens or 0
            self.output_tokens += call.output_tokens or 0
            self.output_unknown += call.output_tokens is None
            cost = input_cost(call)
            self.unpriced += cost is None
            cost = cost or InputCost(0.0, 0.0, 0.0, 0.0)
            new[call.span_id] = cost
            self.read_cost += cost.read
            total += cost.total
            when = call.timestamp.astimezone()
            self.first = min(self.first or when, when)
            self.last = max(self.last or when, when)
        self.cost += total
        self.largest = max(self.largest, (total, label))
        if ended_on_error and not running:
            self.ended[ended_on_error] += 1
        for finding in analysis.findings:
            if finding.status != STATUS_INSUFFICIENT:
                self._add_finding(finding, new, label)
        for entry in analysis.coverage:
            self.names[entry["rule_id"]] = entry["name"]
            self.states.setdefault(entry["rule_id"], set()).add(entry["state"])

    def _add_finding(self, finding: Finding, new: dict[str, InputCost], label: str) -> None:
        group = self.groups.setdefault(finding.rule_id, _Group())
        if finding.rule_id == "AEI-013":
            # Dearer, not avoidable: the difference between writing the conversation and reading it.
            rebuilt = [new[s] for s in finding.span_ids if s in new]
            if not rebuilt:
                self._drop_if_empty(finding.rule_id)
                return
            times = len(rebuilt)
            cost = finding.metrics["recached_tokens"] * times / finding.metrics["rebuilds"] * rebuilt[-1].extra_per_rebuilt_token
        else:
            times = int(finding.metrics.get("duplicate_calls") or finding.metrics.get("repeated_cycles") or 1)
            cost = sum(a.fraction * new[a.span_id].total for a in finding.avoidable if a.span_id in new)
        group.times += times
        group.cost += cost
        group.sessions.add(label)
        if finding.metrics.get("tool"):
            group.tools[str(finding.metrics["tool"])] += times
        group.worst = max(group.worst, (cost, label))

    def _drop_if_empty(self, rule_id: str) -> None:
        if not self.groups[rule_id].times:
            del self.groups[rule_id]


def _label(analysis: TraceAnalysis) -> str:
    """Enough to find the session again, without naming its project."""
    events = analysis.graph.sorted_events()
    started = f"{events[0].timestamp.astimezone():%Y-%m-%d %H:%M}, " if events else ""
    return f"{started}session {re.sub('[^0-9A-Za-z-]', '', analysis.trace_id)[:8]}"


def _share(part: float, whole: float) -> str:
    share = part / whole if whole else 0.0
    if 0 < share < 0.001:
        return "under 0.1%"
    return f"{share:.1%}" if share < 0.1 else f"{share:.0%}"


def _about(part: float, whole: float) -> str:
    share = _share(part, whole)
    return share if share.startswith("under") else f"about {share}"


def _big(tokens: float) -> str:
    for size, unit in ((1e9, "billion"), (1e6, "million")):
        if tokens >= size:
            return f"{tokens / size:.1f} {unit}"
    return fmt_int(int(tokens))


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _wrap(text: str, indent: str = "  ") -> list[str]:
    return textwrap.wrap(text, 92, initial_indent=indent, subsequent_indent=indent)


def render_claude_code(s: Summary) -> str:
    span = f", {s.first:%Y-%m-%d} to {s.last:%Y-%m-%d}" if s.first and s.last else ""
    out = [f"CLAUDE CODE: {_plural(s.sessions, 'session')}{span}", ""]
    if s.cost:
        out += _wrap(
            f"{_share(s.read_cost, s.cost)} of your input cost was re-reading conversations from the cache. "
            f"The average model call carried {_big(s.input_tokens / s.calls)} tokens.", "",
        )
        out += _wrap("That is how long sessions work, not waste in itself. Shorter sessions cost less: start a new one for unrelated work.", "")
    out += ["", f"{_plural(s.calls, 'model call')}, {_big(s.input_tokens)} input tokens, {_output(s)} output tokens."]
    if s.sessions > 1 and s.cost:
        out += _wrap(f"Largest: {s.largest[1]}, {_share(s.largest[0], s.cost)} of the input cost.", "")

    paid = sorted(((r, g) for r, g in s.groups.items() if g.cost > 0), key=lambda item: -item[1].cost)
    free = {r: g for r, g in s.groups.items() if g.cost <= 0}
    found = sum(g.cost for _, g in paid)
    out += ["", "WHAT TO CHANGE, most expensive first" if paid else "WHAT TO CHANGE"]
    if not paid:
        out += _wrap("Nothing found by the checks that could run.")
    elif found < SMALL_SHARE * s.cost:
        out += _wrap(f"Nothing big. Everything below adds up to {_share(found, s.cost)} of your input cost.")
    for number, (rule_id, g) in enumerate(paid, start=1):
        out += ["", *_wrap(f"{number}. {_NAMES.get(rule_id, s.names.get(rule_id, rule_id))} ({rule_id})")]
        tools = f" ({', '.join(f'{_tool(t)} {n}' for t, n in g.tools.most_common(4))})" if g.tools else ""
        out += _wrap(f"{_plural(g.times, 'time')}{tools} in {_plural(len(g.sessions), 'session')}, {_about(g.cost, s.cost)} of your input cost.", "     ")
        if len(g.sessions) > 1:
            out += _wrap(f"Most in: {g.worst[1]}.", "     ")
        out += _wrap(_ADVICE.get(rule_id) or _fallback(rule_id), "     ")

    notes: list[str] = []
    if s.ended:
        kinds = ", ".join(f"{kind} {n}" for kind, n in s.ended.most_common(4))
        notes.append(f"{_plural(sum(s.ended.values()), 'session')} ended on an error, so the work may be unfinished ({kinds}).")
    if free:
        notes.append("Seen, at no measurable cost: " + ", ".join(f"{s.names.get(r, r)} {g.times}" for r, g in sorted(free.items())) + ".")
    if s.running:
        notes.append(f"{_plural(s.running, 'session')} may still be running. Its numbers will change." if s.running == 1 else f"{s.running} sessions may still be running. Their numbers will change.")
    if s.output_unknown:
        notes.append(f"Claude Code did not record the final output count of {_plural(s.output_unknown, 'model call')}, so output is a lower bound.")
    if s.unpriced:
        notes.append(f"{_plural(s.unpriced, 'model call')} used a model whose price is not known here, so the shares leave them out.")
    notes += [f"Left out: {_plural(n, 'file')} {why}." for why, n in s.skipped.items() if n]
    if notes:
        out += ["", "ALSO"] + [line for note in notes for line in _wrap(note)]

    blind = [f"{s.names[r]}" for r, states in sorted(s.states.items()) if "evaluated" not in states and "insufficient_telemetry" in states]
    quiet = [f"{s.names[r]}" for r, states in sorted(s.states.items()) if states <= {"not_applicable"}]
    out += ["", "COULD NOT CHECK"]
    out += _wrap(f"Claude Code's logs do not record what these need: {', '.join(blind)}." if blind else "Nothing: every check could run.")
    if quiet:
        out += _wrap(f"Did not come up: {', '.join(quiet)}.")
    out += _wrap("It also cannot tell whether a step was a good idea. A short list here does not prove that nothing was wasted.")
    out += ["", *_wrap("Shares are estimates of input cost at Anthropic's list prices of 2026-12-20. On a subscription they count toward your limits. Read from this computer only; nothing was sent.", "")]
    return join_lines(out)


def _output(s: Summary) -> str:
    return "unknown" if s.output_unknown >= s.calls else _big(s.output_tokens)


def _tool(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.:-]", "?", name)[:60]


def _fallback(rule_id: str) -> str:
    from ..detectors import RULES

    return RULES[rule_id].remediation_summary
