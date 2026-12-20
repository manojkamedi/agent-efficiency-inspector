# Dashboard

A single self-contained HTML file: no server, no network requests, no external fonts or scripts. Open it in a browser, offline if you like.

```bash
agent-efficiency-inspector dashboard ./traces/ --pricing rates.yaml -o dashboard.html
agent-efficiency-inspector analyze trace.json --format html -o report.html      # one trace, same page
```

A sample built from the 25 benchmark scenarios is in [`sample/dashboard.html`](sample/dashboard.html). It uses the illustrative benchmark rates and synthetic traces.

## What it shows

- Key figures: execution count, retry amplification (highest RAR), LLM calls, tokens observed, estimated avoidable tokens, cost.
- Cost by model, findings per anti-pattern, findings by severity.
- Historical comparison: tokens per execution in start-time order, with the estimated avoidable share.
- An executions table. Select a row for its findings, execution graph and timeline.
- Filters for workflow and rule above everything, scoping every figure.

## Notes on reading it

- Severity uses a glyph and a word as well as colour, so it never relies on colour alone. Agent colours in the graph and timeline follow a fixed order by agent name.
- Every chart has a "View as table" fallback or a table beside it. Tooltips repeat on keyboard focus.
- Estimated avoidable figures come from a modeled baseline, not a measured optimized run. The page says so.
- A star after an execution number means some LLM calls report no usage, so its tokens are a lower bound.
- Theme follows the operating system and can be toggled; the choice is kept in the browser only.
- The embedded data holds fingerprints, ids, names and counts, never raw prompts or tool arguments. It does list agent, tool and model names.

The graph and timeline show the first 300 spans of a trace; the JSON report has all of them. The dashboard is a static file built from traces. It does not update live; `agent-efficiency-inspector monitor` is the live path.

The source is `src/agent_efficiency_inspector/reporting/assets/dashboard.html`, rendered by `reporting/html.py`.
