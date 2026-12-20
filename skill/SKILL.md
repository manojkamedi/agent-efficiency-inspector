---
name: agent-efficiency-inspector
description: Find wasted tokens, retries, loops and duplicated work in AI agent execution traces by running the deterministic agent-efficiency-inspector analyzer, then explain the findings and propose code-level fixes. Use when the user shares or points at agent traces (JSON, JSONL, OpenTelemetry OTLP/JSON, OpenAI Agents SDK exports, Claude Code sessions), asks why an agent is slow, expensive or looping, wants token or cost waste quantified, asks to compare a baseline run with an optimized run, or wants live monitoring for agent loops. Trigger phrases - "analyze this agent trace", "why did this agent burn so many tokens", "is my agent looping", "find duplicate tool calls", "retry storm", "how much did the retries cost", "compare these two runs".
---

# Agent Efficiency Inspector

This skill drives a Python tool, `agent-efficiency-inspector`. **The tool is the source of truth.** It is deterministic: it uses hashes, the span hierarchy, sliding windows and arithmetic, and it calls no LLM.

## The rule that matters most

**Do not analyze traces by reading and reasoning over them.** Do not count tokens, spot loops, judge whether a retry was legitimate, or estimate savings yourself. Run the analyzer and report what it says. Your job is to run it correctly, interpret its output faithfully, and turn it into fixes. If the tool says "insufficient evidence" or "unavailable", say that. Do not fill the gap with a guess.

## Steps

1. **Find the traces.** Look for `.json`, `.jsonl`, `.ndjson` files the user named, or likely folders (`traces/`, `logs/`, `otel/`, exports from an agent run). Do not open large trace files to read them; pass the path to the tool. They can be big, and their content is not needed.
2. **Check the tool is installed.** Run `agent-efficiency-inspector --version`. If missing, see Install.
3. **Check the format.** Supported: canonical JSON/JSONL, OTLP/JSON (OpenTelemetry GenAI and OpenInference attributes), OpenAI Agents SDK exports, and Claude Code sessions (`~/.claude/projects/`). LangGraph works through OpenInference. Not supported: OTLP protobuf, and CrewAI and AutoGen exports (no adapter yet). Run `agent-efficiency-inspector validate <path>` when unsure; it reports the detected format and any invalid events without analyzing.
4. **Analyze.** Start with the text report; ask for JSON when you need exact numbers:
   ```bash
   agent-efficiency-inspector claude-code                                     # the user's own Claude Code sessions, no path needed
   agent-efficiency-inspector analyze <path>                                  # readable report
   agent-efficiency-inspector analyze <path> --format json -o report.json     # for exact figures
   agent-efficiency-inspector analyze <path> --pricing rates.yaml             # adds money, if the user has a rate card
   ```
   For a directory, the same command produces a batch summary. Add `--min-severity high` to focus.
5. **Interpret** using the section below. Quote the tool's numbers, rule ids and span ids exactly.
6. **Explain evidence and confidence.** For each finding give the rule, severity, confidence label and number, and the two or three evidence lines. If asked why a confidence is what it is, list the `confidence_factors`.
7. **Separate observed from estimated** (see below), every time money or tokens are mentioned.
8. **Recommend fixes** from the finding's `remediation` (root cause, example code, expected impact, validation steps). Adapt the example to the user's code only after reading their code. Tell them how to confirm the fix: re-run the analyzer on a new trace, or use `agent-efficiency-inspector compare baseline.json optimized.json`.
9. **Write the report** for the developer (template: `references/report-template.md`) when asked. `--format markdown` already produces a complete one; summarize it instead of rewriting it.

## Install

```bash
git clone https://github.com/manojkamedi/agent-efficiency-inspector    # not on PyPI yet
cd agent-efficiency-inspector
pip install .
agent-efficiency-inspector --version
```

Python 3.10 or newer. No API key and no network access are needed to analyze.

## Reading a report

| Section | What to take from it |
|---|---|
| Execution overview | agents, models, LLM requests, tool calls, whether the trace is complete |
| Detected inefficiencies | rule, severity, confidence, status, attempts, span ids, evidence, root cause, responsible component |
| Token consumption | observed, repeated-context estimate, suspected inefficient, estimated avoidable |
| Financial impact | actual and avoidable cost, pricing version, baseline, assumptions |
| Metrics | RAR, CGR, DTCR, ERR, TRR, PE, CA (definitions are in each metric) |
| Rule coverage | per rule: evaluated, not applicable, or insufficient telemetry and what was missing |
| Data quality | missing telemetry, unknown usage, incomplete trace, unverified estimates |

### Status

- `confirmed`: complete trace, evidence present.
- `provisional`: evidence found but the trace is incomplete or still running. Never describe a provisional finding as a confirmed loop. Say the trace may simply be unfinished.
- `insufficient_evidence`: a suspicious signal exists but the telemetry to confirm it does not. Name the missing fields and tell the user how to emit them (`references/interpreting-findings.md`).

### Observed versus estimated

Always keep these apart when you summarize:

- **Observed**: input, output, cached and reasoning tokens as reported by the provider, and actual cost from the user's rates. If `usage_complete` is false these are lower bounds, because some calls report no usage. Unknown is never zero.
- **Repeated context (estimate)**: replayed segments. Needs prompt segment data.
- **Suspected inefficient**: all tokens in implicated spans. An upper bound, not a saving.
- **Estimated avoidable**: a conservative saving against a stated baseline. It is modeled, not measured. Say "estimated", name the baseline from the finding's `baseline_assumption`, and never present it as money actually saved.

If no pricing file was supplied, the report has no currency figures. Do not invent prices. Ask the user for their rate card, or report tokens only.

## Legitimate repetition

The tool lets legitimate repetition through and records it under `legitimate_repetition`: transient retries that succeed, repeated searches over a changed corpus, delegations that made progress. If the user disputes a finding, check the `evidence` and `false_positive_considerations` fields and the relevant rule page (`docs/anti-patterns/AEI-0xx.md`) rather than arguing from memory.

## Other commands

```bash
agent-efficiency-inspector compare baseline.json optimized.json     # cost per successful task, findings resolved
agent-efficiency-inspector analyze ./traces --format github --fail-on high    # CI annotations and exit code
agent-efficiency-inspector analyze ./traces --format sarif -o out.sarif       # code-scanning UIs
agent-efficiency-inspector dashboard ./traces -o dashboard.html     # multi-trace dashboard (self-contained)
agent-efficiency-inspector rules list                               # every rule, threshold and required telemetry
agent-efficiency-inspector rules show AEI-006
agent-efficiency-inspector config validate agent-efficiency-inspector.yaml
agent-efficiency-inspector monitor --endpoint localhost:4318        # live mode, OTLP/JSON over HTTP
```

More in `references/commands.md`.

## Configuration

An optional `agent-efficiency-inspector.yaml` in the working directory (or `--config`) overrides thresholds under `rules.AEI-0xx`, sets `fingerprint_salt`, and can embed pricing. `agent-efficiency-inspector config default` prints the annotated defaults and `config validate` checks a file. Change a threshold only when the user asks or a rule's false-positive note applies; say what you changed.

## Privacy

Analysis is local. Traces and reports carry fingerprints, ids, names and token counts, not prompts or tool arguments. Do not paste trace contents into the conversation, and do not upload traces anywhere. If a trace was saved with content attributes (some OpenTelemetry setups do this), tell the user the file itself holds that content even though the report does not. Claude Code sessions always hold the full conversation. For traces that will leave the machine, suggest a `fingerprint_salt`.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `unrecognized trace format` | Not canonical, OTLP/JSON, OpenAI Agents or a Claude Code session. For OTLP protobuf, set `OTEL_EXPORTER_OTLP_PROTOCOL=http/json`. For other frameworks, emit canonical events with the SDK (`integrations/custom/README.md`) |
| Everything is "insufficient evidence" | The trace lacks fingerprints, segments or task identity. `rule_coverage` lists what is missing per rule |
| Tokens look too low, `usage_complete: false` | Some LLM calls have no usage. Totals are lower bounds |
| No money figures | No pricing file. Pass `--pricing` |
| "no price for provider/model" | Model name not in the catalog. Add it, or an alias under `pricing_aliases` |
| Findings are `provisional` | Trace incomplete: no root span, a missing parent, or a root with no end. Re-export a finished trace |
| Exit code 2 | Bad input or config. The message after `error:` says which |
| Exit code 1 with `--fail-on` | A finding at or above that severity exists. This is the intended CI signal |

## Examples

- `examples/example-report.md`: the report for the multi-agent research workflow (repeated delegation, repeated search, repeated summarization, growing context).
- `examples/example-session.md`: how a session using this skill should go.
- `references/interpreting-findings.md`: what each rule means, what to check, what to emit to get a firmer verdict.
- `references/report-template.md`: structure for a developer-facing write-up.

All numbers in the examples come from synthetic traces with illustrative prices.
