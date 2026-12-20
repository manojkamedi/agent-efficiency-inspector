# Agent Efficiency Inspector

[![ci](https://github.com/manojkamedi/agent-efficiency-inspector/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/manojkamedi/agent-efficiency-inspector/actions/workflows/ci.yml)

See what your Claude Code sessions spend their input tokens on, which repeated work cost you, and what the logs cannot tell.

```bash
pip install agent-efficiency-inspector
agent-efficiency-inspector claude-code
```

It needs Python 3.10 or newer and no setup. It reads the logs that Claude Code already keeps on your computer, runs without an LLM, and sends nothing anywhere.

```text
$ agent-efficiency-inspector claude-code

CLAUDE CODE: 3 sessions, 2026-12-01 to 2026-12-03

34% of your input cost was re-reading conversations from the cache. The average model call
carried 112,954 tokens.
That is how long sessions work, not waste in itself. Shorter sessions cost less: start a new
one for unrelated work.

80 model calls, 9.0 million input tokens, 25,600 output tokens.
Largest: 2026-12-01 10:00, session 3f1c09aa, 81% of the input cost.

WHAT TO CHANGE, most expensive first

  1. Long conversations had to be cached again (AEI-013)
     1 time in 1 session, about 22% of your input cost.
     Before a break longer than the cache lifetime (5 minutes or 1 hour), finish the task or
     run /compact while the cache is still there. Start a new session for unrelated work.

  2. The same call was made again and nothing had changed (AEI-003)
     2 times (Read 2) in 1 session, about 0.9% of your input cost.
     Usually the agent looks again at something it already has. A line in CLAUDE.md can
     help, such as "do not read a file again unless it has changed".

ALSO
  1 session ended on an error, so the work may be unfinished (rate_limit 1).

COULD NOT CHECK
  Claude Code's logs do not record what these need: Context replay, Self-correction cycling,
  Retry multiplication, Unproductive planning, Missing termination, Tool-result
  amplification.
  Did not come up: Blind retries, Multi-agent ping-pong, Structured-output retry loops.
  It also cannot tell whether a step was a good idea. A short list here does not prove that
  nothing was wasted.

Shares are estimates of input cost at Anthropic's list prices of 2026-12-20. On a
subscription they count toward your limits. Read from this computer only; nothing was sent.
```

This output is from three invented sessions. On real ones, expect less: on the maintainer's own 91 sessions it found 20 things, together under 3% of the input cost ([details](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/real-traces.md)).

```bash
agent-efficiency-inspector claude-code --last 50        # more than the newest 20 sessions
agent-efficiency-inspector claude-code --project .      # only sessions started in this folder
```

It is an alpha release: rules, thresholds and the report format may still change.

## Other agents

The same rules read traces from any framework that can export spans or events, such as [OpenTelemetry, OpenInference and the OpenAI Agents SDK](#getting-traces-in). Each finding names the exact spans, says how sure it is and why, and says how to fix it.

```text
$ agent-efficiency-inspector analyze examples/multi_agent_research_loop.json --pricing benchmarks/pricing.yaml

DETECTED INEFFICIENCIES (5)
  [HIGH    ] AEI-006  'orchestrator' re-delegated the same task to 'research' 4 times without progress
  [MEDIUM  ] AEI-003  'search_docs' repeated 3 time(s) with identical arguments and an unchanged outcome
  ...
  estimated avoidable   58,440 tokens (50% of observed)  [modeled baseline]
```

Abridged, from an invented trace with illustrative prices. [examples/reports/](https://github.com/manojkamedi/agent-efficiency-inspector/tree/main/examples/reports/) has the full reports.

## How often is it right?

Measured on [RedundancyBench](https://github.com/hu-my/RedundancyBench): real agent runs in which people marked the redundant steps.

| Labels | Flagged steps that were right | Labeled steps found | F1 |
|---|---|---|---|
| First release, 196 runs | 228 of 270 (84%) | 228 of 1,386 (16%) | 0.275 |
| Revised labels, 189 runs | 252 of 252 (100%) | 252 of 1,314 (19%) | 0.322 |

Only the rule for repeated tool calls (AEI-003) was measured. The other twelve rules have not been.

**So: trust the repeated calls it flags, but do not read a clean report as "no waste".** It finds about two thirds of the *duplicated* steps and almost none of the other kinds, such as exploring something irrelevant, because those need an understanding of the task. [docs/real-traces.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/real-traces.md) has the method, the caveats and the commands to repeat it.

## What it detects

| Rule | Anti-pattern | How it is found |
|---|---|---|
| [AEI-001](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-001.md) | Blind retries | repeated attempts with unchanged inputs and outcomes |
| [AEI-002](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-002.md) | Recursive agent execution | an agent nested in itself on the same task |
| [AEI-003](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-003.md) | Tool-call cycling | repeated tool argument fingerprints with unchanged results |
| [AEI-004](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-004.md) | Context replay | replayed documents and replies inside or across prompts |
| [AEI-005](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-005.md) | Self-correction cycling | correction rounds that repeat or leave state unchanged |
| [AEI-006](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-006.md) | Multi-agent ping-pong | the same task delegated again with no progress |
| [AEI-007](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-007.md) | Retry multiplication | nested retry layers, counted from observed spans |
| [AEI-008](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-008.md) | Structured-output retry loops | the same schema failure repeated |
| [AEI-009](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-009.md) | Unproductive planning | replanning with no observable progress |
| [AEI-010](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-010.md) | Missing termination | model and tool calls after the task completed |
| [AEI-011](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-011.md) | Tool-result amplification | an unchanged source processed again |
| [AEI-012](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-012.md) | Hidden SDK retries | transport attempts beneath one application call |
| [AEI-013](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/anti-patterns/AEI-013.md) | Cache rebuilds | a long cached conversation processed again, usually after a break |

The goal is not fewer LLM calls. The goal is no *unnecessary* ones. A retry that clears a timeout is fine. A repeated search over a corpus that changed is fine. The rules look for repeated operations, unchanged outcomes and missing progress, and they say "insufficient evidence" instead of guessing when telemetry is missing.

## Install from a copy of the source

```bash
git clone https://github.com/manojkamedi/agent-efficiency-inspector
cd agent-efficiency-inspector
pip install .
```

The test suite has been run on Python 3.10 to 3.14. Runtime dependencies are `jsonschema` and `PyYAML`. Everything else is the standard library.

## Use it

```bash
agent-efficiency-inspector claude-code                              # your newest Claude Code sessions, no path needed
agent-efficiency-inspector analyze trace.json                       # one trace, text report
agent-efficiency-inspector analyze ./traces/ --format json          # a directory, batch JSON
agent-efficiency-inspector analyze trace.json --format markdown -o report.md
agent-efficiency-inspector analyze trace.json --format html -o report.html      # self-contained page
agent-efficiency-inspector analyze ./traces/ --format sarif -o inspector.sarif  # code-scanning UIs
agent-efficiency-inspector analyze trace.json --format github --fail-on high    # CI annotations and exit code
agent-efficiency-inspector compare baseline.json optimized.json     # cost per successful task, findings resolved
agent-efficiency-inspector dashboard ./traces/ -o dashboard.html    # multi-trace dashboard
agent-efficiency-inspector rules list                               # every rule, threshold and required telemetry
agent-efficiency-inspector config validate agent-efficiency-inspector.yaml
agent-efficiency-inspector validate ./traces/                       # schema-check traces without analyzing
agent-efficiency-inspector monitor --endpoint localhost:4318        # live mode, see below
agent-efficiency-inspector --log-level info --log-format json analyze trace.json   # structured logs on stderr (ids and counts, never content)
```

Add `--pricing rates.yaml` to get money figures. Without a pricing file you get tokens and no invented currency amount. [`agent-efficiency-inspector config pricing-example`](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/src/agent_efficiency_inspector/config/pricing.example.yaml) prints the format.

### Two modes, one engine

- **Offline**: JSON, JSONL and OTLP/JSON files, single traces or whole directories, baseline comparison.
- **Live**: `agent-efficiency-inspector monitor` runs a local OTLP/HTTP (JSON) receiver on loopback. It rebuilds each trace's graph as spans arrive, runs the same rules, and raises alerts. Findings are *provisional* while a trace is open. They can become *confirmed* only when the trace finishes and looks complete (a root span, no missing parents, a terminated root). A trace that goes idle is finalized as incomplete and stays provisional, so an unfinished run is never called a confirmed loop.

## Getting traces in

| Source | Status |
|---|---|
| Claude Code sessions (`~/.claude/projects`) | Implemented, run on 4,438 public and 91 private real sessions. Counts each reply once, although the log repeats its usage on several lines |
| Canonical JSON / JSONL ([format](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/trace-format.md)) | Implemented and tested |
| OpenTelemetry OTLP/JSON, GenAI semantic conventions | Implemented, tested on fixtures modeled on the conventions |
| OpenInference attributes (over OTLP/JSON) | Implemented, tested on exports captured from LangGraph and the OpenAI Agents SDK with a scripted model |
| OpenAI Agents SDK trace export | Implemented, tested on live captures with a Claude model (`generation` spans, handoffs, errors) and on captures with a scripted model (`response` spans) |
| Custom Python agents ([`sdk.py`](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/src/agent_efficiency_inspector/sdk.py)) | Implemented and tested |
| Custom JavaScript / TypeScript agents ([emitter](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/integrations/custom/js/agent_emitter.mjs)) | Implemented and tested with Node 24 (plain JavaScript; usable from TypeScript) |
| OTLP over protobuf | Not supported. Use `OTEL_EXPORTER_OTLP_PROTOCOL=http/json` |
| LangGraph | Through OpenInference, see above. There is no adapter of its own |
| CrewAI, AutoGen | **Planned.** No adapter is shipped, so no support is claimed |

The captured exports come from the real frameworks. The live ones used a Claude model; the scripted ones used a local stand-in, and no run against OpenAI's own API has been captured. The plain OpenTelemetry GenAI adapter has only been tested on hand-modeled traces. See [docs/limitations.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/limitations.md).

## Reading a report

Each report has the sections a developer needs to act: execution overview, detected inefficiencies (rule, severity, confidence and the factors behind it, attempt count, span ids, evidence, root cause, responsible component), token consumption, financial impact, remediation with example code and validation steps, and data quality.

Tokens are kept in four tiers so estimates are never mistaken for measurements:

1. **Observed**: provider-reported usage, counted once.
2. **Detected duplicate context**: replayed segments (needs prompt segment fingerprints).
3. **Suspected inefficient**: everything in spans a finding touches (an upper bound, not a saving).
4. **Estimated avoidable**: what a leaner run would not have spent, against a stated baseline.

Unknown usage is never counted as zero. See [docs/token-accounting.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/token-accounting.md).

## Configuration

Copy the annotated defaults and edit:

```bash
agent-efficiency-inspector config default > agent-efficiency-inspector.yaml
agent-efficiency-inspector config validate agent-efficiency-inspector.yaml
```

Every rule threshold can be overridden under `rules.AEI-0xx`; `agent-efficiency-inspector rules list` shows them all.

## Privacy

Analysis is local. Reports and traces carry fingerprints, token counts, ids and names, never prompts, tool arguments or tool results. Raw content passed to the SDK, to an adapter or to the normalizer is hashed and dropped. Set a fingerprint salt if traces leave your machine. Details in [docs/privacy.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/privacy.md).

## Synthetic benchmark

25 synthetic scenarios with ground truth, including legitimate-behaviour negatives, an incomplete trace, an insufficient-evidence case and two optimized-versus-unoptimized pairs. On that suite the analyzer scores precision 1.0, recall 1.0, token accounting exact, cost exact, and live alert latency well under a millisecond in-process.

Read that carefully: the scenarios were written together with the rules, so this is a regression and consistency check, not evidence of accuracy on real traces. Methodology, per-rule tables and caveats are in [docs/benchmarks.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/docs/benchmarks.md). Reproduce with:

```bash
python -m benchmarks.generate_traces
python -m benchmarks.run_benchmarks
```

## Repository layout

```text
src/agent_efficiency_inspector/
  schema/ ingestion/ adapters/ normalization/   canonical model, readers, formats, fingerprints
  graph/ detectors/ scoring/                    hierarchy, the 13 rules, metrics and confidence
  accounting/ analysis/ reporting/              tokens and cost, the engine, report renderers
  monitoring/ cli/ config/ sdk.py testing/      live mode, commands, settings, emitter, trace builder
schemas/        JSON Schemas (event, finding, report, config)
docs/           architecture, methodology, research, anti-pattern catalog, privacy, limitations
integrations/   OpenTelemetry, OpenInference, OpenAI Agents, custom (Python, JavaScript), LangGraph (through OpenInference)
skill/          SKILL.md for coding agents, with references and examples
benchmarks/     scenarios, synthetic traces, ground truth, scoring, results
examples/       four example traces and generated sample reports
dashboard/      sample dashboard
tests/          unit, integration, regression, performance
```

## Other tools, and when they are the better choice

Read on 2026-12-20, from each project's README at the commit named.

- **[optimAIzr](https://github.com/blendbunjaku/optimaizr)** (`271688b`) is the better choice if you mainly want to spend less on Claude Code. It warns you before a cached conversation expires, shows dollars and your plan's 5-hour limit, applies fixes and measures whether they worked. It also covers Codex and opencode, and has a VS Code extension. This project only reports afterwards.
- **[agent-waste-audit](https://github.com/Nithinfgs/agent-waste-audit)** (`c0f11bd`) also checks finished Claude Code sessions without a path. It finds tool results that are too large and estimates what they cost on later turns, which this project does not do. It has no runtime dependencies. It skips subagents, which this project includes.
- **[AgentSight](https://github.com/eunomia-bpf/agentsight)** (`23cb283`) is the better choice for watching agents live. It connects model calls to the processes, files and network connections they cause, works with many agents, and can observe them from outside on Linux.
- [redundo](https://github.com/CogentWizards/redundo) also finds repeated calls, and has its own trace collector.
- [Clew](https://github.com/JEONSEWON/Clew-by-Custos) (`6bf542d`), now called Boxdawn, also finds repeated calls in Claude Code sessions and OpenTelemetry traces. It reports [its own results](https://github.com/JEONSEWON/Clew-by-Custos/blob/main/docs/REDUNDANCY_BENCH.md) on the first release of the benchmark above, and they are close to this project's: 218 of 264 flagged steps right (83%), 16% of the labeled steps found. Its authors now work on a different tool, which checks shell commands.

**Use this one** for traces from your own agents as well as Claude Code, when you want to know how often the findings are right (measured on runs that people labeled, see above), what could not be checked, or a way to compare two runs and fail a build.

## Development

```bash
pip install -e ".[dev]"                # or: pip install -r requirements/dev.lock.txt for the exact tested versions
python -m pytest                       # about 470 tests
python scripts/gen_rule_docs.py        # regenerate docs/anti-patterns from rule metadata
python -m benchmarks.run_benchmarks --check
```

See [CONTRIBUTING.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/CONTRIBUTING.md). Security reports: [SECURITY.md](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/SECURITY.md).

## License

MIT. See [LICENSE](https://github.com/manojkamedi/agent-efficiency-inspector/blob/main/LICENSE).
