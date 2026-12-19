# Developer report template

Use when the user wants a write-up. Prefer summarizing the tool's own Markdown (`--format markdown`) over rewriting it. Plain, direct prose. Keep every number identical to the tool's.

```markdown
# <workflow>: agent efficiency review

Trace <trace id>, analyzed <date> with agent-efficiency-inspector <version>. Pricing: <version and source, or "none supplied">.

## Summary
Two or three sentences: what the agent did, what was wasted, the headline observed numbers, the headline estimated avoidable number (labelled as an estimate with its baseline).

## What happened
Observed facts only: requests, tool calls, tokens in and out, cached tokens, actual cost, duration, whether the trace is complete.

## Findings
For each finding, most severe first:
- **<rule id> <name>** (<severity>, confidence <number> <label>, <status>)
- Evidence: the evidence lines, with span ids.
- Root cause and the responsible component, from the tool.
- Estimated avoidable: tokens and cost, with the baseline sentence.

## What is estimated and what is measured
A short table: observed, repeated-context estimate, suspected inefficient, estimated avoidable. State that estimates are modeled.

## Fixes
For each: the change, example code adapted to the user's code, expected impact, how to validate.

## What the tool could not tell us
Rules with insufficient evidence or unavailable metrics, the telemetry that is missing, and how to emit it. Provisional findings and why.

## Next step
Re-run on a fresh trace after the fix, or `agent-efficiency-inspector compare baseline optimized`.
```

Do not include raw prompts, tool arguments or customer content. Span ids, agent and tool names, counts and fingerprints are fine.
