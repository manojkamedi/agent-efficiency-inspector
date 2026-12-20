# Commands

## claude-code

```text
agent-efficiency-inspector claude-code [--last N] [--project FOLDER] [--logs FOLDER] [-o FILE] [--config FILE]
```

Checks the newest Claude Code sessions on this computer (default 20). It needs no path. The report starts with where the input cost went, then what to change, most expensive first, then what could not be checked. It holds no prompts, tool arguments, results, file names or project folder names.

Exit codes: 0 success, 2 no logs found or none readable.

## analyze

```text
agent-efficiency-inspector analyze PATH [PATH ...] [options]
  --format {text,json,markdown,html,sarif,github}   default text
  -o, --output FILE            write to a file
  --output-dir DIR             one report file per trace
  --min-severity {info,low,medium,high,critical}
  --fail-on SEVERITY           exit 1 if a finding at or above this severity exists
  --verbose                    text format: include confidence factors and baselines
  --pricing FILE               pricing catalog (YAML or JSON)
  --config FILE                configuration (default: ./agent-efficiency-inspector.yaml)
  --adapter NAME               force canonical, otlp-json, openai-agents or claude-code
  --no-validate                skip per-event schema validation (faster on huge traces)
  --generated-at ISO8601       fixed timestamp for reproducible reports
```

One trace gives a single report. Several traces (a directory, or a file holding several) give a batch report with a summary and every report inside.

Exit codes: 0 success, 1 findings at or above `--fail-on`, 2 error.

## compare

```text
agent-efficiency-inspector compare BASELINE OPTIMIZED [--format {text,json,markdown}] [-o FILE] [--pricing FILE]
```

Reports requests, tool calls, tokens, cost, cost per successful task, successful tasks, cost amplification (baseline cost over optimized cost) and which rules were resolved, remaining or introduced. A run with no successful task has no cost per successful task.

## rules

```text
agent-efficiency-inspector rules list [--format json]
agent-efficiency-inspector rules show AEI-006
```

## config

```text
agent-efficiency-inspector config validate [FILE ...]
agent-efficiency-inspector config default            # annotated default configuration
agent-efficiency-inspector config pricing-example    # example pricing catalog, illustrative prices
```

## validate

```text
agent-efficiency-inspector validate PATH [PATH ...] [--adapter NAME]
```

Checks trace files against the event schema and prints the detected format and any invalid events. No analysis.

## dashboard

```text
agent-efficiency-inspector dashboard PATH [PATH ...] -o dashboard.html [--pricing FILE]
```

## monitor

```text
agent-efficiency-inspector monitor [--endpoint HOST:PORT] [--allow-remote] [--alerts-jsonl FILE] [--report-dir DIR] [--duration SECONDS]
agent-efficiency-inspector monitor --replay trace.json [--batch-size N]     # run a file through the live engine
```

Listens for OTLP/JSON on `/v1/traces` (and canonical events on `/v1/events`), loopback only unless `--allow-remote`. Alerts are provisional until a trace finishes. Ctrl+C finalizes everything and writes reports to `--report-dir`.

## schema

```text
agent-efficiency-inspector schema --out schemas      # write the four JSON Schemas
```

## Python API

```python
from agent_efficiency_inspector import Settings, analyze_path
from agent_efficiency_inspector.reporting import build_report

settings = Settings.load(pricing_path="rates.yaml")
for analysis in analyze_path("traces/", settings).analyses:
    report = build_report(analysis, settings)   # a JSON-ready dict
```
