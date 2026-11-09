# Detection methodology

Everything here is deterministic. The same input always produces the same findings.

## Principle

Do not count LLM calls. Look for evidence of unnecessary execution: operations repeated with the same inputs, outcomes that did not change, context the model already holds, and no observable progress. Legitimate retries and repeated work over changed data are not waste, and the rules are built to let them through.

## Building blocks

**Fingerprint.** First 16 hex characters of SHA-256 over a canonical form: keys sorted, whitespace collapsed, JSON-in-strings parsed, volatile keys (request ids, timestamps) ignored, numbers normalized. Optional salt. Collision odds at this length are negligible at trace scale.

**Error signature.** `ErrorType:hash` where the hash covers the message after removing volatile detail (numbers, ids, paths, timestamps, quoted strings, secrets). Two failures that differ only in a session number get the same signature.

**Meaningful state transition.** The only definition of progress the rules use. One of:

| Kind | When |
|---|---|
| `state_change` | an agent's state fingerprint differs from the last one that agent reported (the first observation is not a change) |
| `completion` | the task completion status becomes `completed` |
| `novel_result` | a successful tool or retrieval call returns a result fingerprint not seen earlier in the trace |
| `validated` | a validation event succeeds |

LLM output alone is never progress. A model can emit different text on every call without moving the task.

**Retry attempts.** Recognized only from explicit telemetry (see [architecture](architecture.md)). Nested attempts are counted from the leaves up, so the figure is the number of requests that actually ran, not a product of configured limits.

**Completeness.** A trace is complete when it has a root span, no span references a parent that was never seen, and every root has an end time or terminal status.

## Metrics

| Metric | Definition | Available when |
|---|---|---|
| RAR, Retry Amplification Ratio | underlying attempts / unique logical operations | the trace has LLM, tool, retrieval or HTTP spans |
| CGR, Context Growth Ratio | input tokens of an agent run's last call / its first call; the largest run per agent is reported | two or more calls with known input in one run |
| DTCR, Duplicate Tool-Call Ratio | repeated equivalent tool calls / total tool calls with a fingerprint. Equivalent means same tool and argument fingerprint | tool calls carry argument fingerprints |
| ERR, Error Recurrence Ratio | repeated error signatures / total error events. Errors that merely propagate to a parent are excluded | error events carry a signature or type |
| TRR, Token Replay Ratio | repeated input tokens / total input tokens over calls that have prompt segments. Only replay-eligible kinds count | prompt segments with token counts |
| PE, Progress Efficiency | meaningful state transitions / LLM calls | any state or result fingerprints |
| CA, Cost Amplification | actual cost / baseline cost | pricing configured and usage known |

CGR can be high for healthy work (a long conversation grows). It is a signal, not a verdict, and the rules combine it with progress and replay evidence before flagging anything.

CA uses a **modeled baseline** by default: actual cost minus the estimated avoidable cost. When nothing is avoidable it is exactly 1.0. In `compare`, the optimized run is the documented baseline and CA is baseline cost over optimized cost.

## Qualifying repetition

A repeated operation is waste only if the world did not change. Before flagging, the rules check:

- **Results** (`tool_result_fingerprint`) and **error signature** equal to one already seen.
- **Corpus** (`corpus_fingerprint`): a changed corpus makes the same search legitimate.
- **Freshness**: per-tool windows (`freshness_windows`) treat calls farther apart than the window as refreshes. Timestamps order calls and measure those gaps.
- **Task** (`task_fingerprint`): a delegation with a new task is new work.
- **State**: a state transition between repeats means the repeat achieved something.

## Confidence

Every rule starts from a base and adds named signed factors. Typical positives: identical inputs, identical outcomes, no progress, more repeats than the minimum. Typical penalties: unknown outcome, transient error type, progress that cannot be observed, partial telemetry. The finding carries the full list. Labels: high at 0.85 and above, medium at 0.60, low below.

## Insufficient evidence

If a suspicious signal exists but the telemetry to confirm it does not (growing input with no prompt segments, repeated delegations with no task fingerprint, correction rounds with no output or state hashes), the rule emits an explicit `insufficient_evidence` finding naming the missing fields, with confidence 0 and no savings estimate. Every report also lists, per rule, whether it was evaluated, not applicable, or lacked telemetry.

## Provisional and confirmed

`confirmed` requires a final analysis of a complete trace. Otherwise findings are `provisional`. The live monitor reports provisional findings as a trace runs and upgrades them only at finalization.

## Token and cost estimates

Four tiers (observed, detected duplicate context, suspected inefficient, estimated avoidable) are kept apart in every report. Each avoidable estimate names its baseline and assumptions. The conservative choices:

- AEI-004 counts only duplicates *inside a single prompt* as avoidable. Replay across calls is reported as an estimate, not as savings.
- AEI-006 counts a repeated delegation's whole subtree, but not the orchestrator's own decision call, which is only "suspected".
- Retries count only attempts after a demonstrated identical failure.
- Transport retries claim no tokens unless an attempt reported usage.

## What is not decided here

Whether a repeated operation was *necessary* in a way telemetry cannot show (an external side effect, a retry that fixes a server-side condition) is out of reach. The false-positive notes on each rule page say where that matters.
