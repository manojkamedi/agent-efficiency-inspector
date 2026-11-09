# Detection techniques

Design notes for duplicate-execution detection, distributed-trace correlation and live processing. Unlike the other research pages, this one is design reasoning, not a survey of sources; no external page was fetched for it.

## Duplicate execution

Content hashing is the standard technique: reduce an operation's input to a fingerprint and compare. The weakness of naive equality is false positives, because repetition is often legitimate. The qualifications used here are listed in [detection methodology](../detection-methodology.md): compare outcomes as well as inputs, include a corpus version, honour freshness windows, treat a changed task as new work, and require absence of progress.

Equivalence is done at normalization time: sorted keys, collapsed whitespace, JSON-in-strings parsed, volatile keys dropped. This makes `{"b":1,"a":2}` and `{ "a": 2, "b": 1 }` the same operation.

## Parent-child correlation

OpenTelemetry already gives each span a parent. That is enough to rebuild the hierarchy, find orphans (a parent never exported) and decide completeness. Two practical consequences:

- Exporters send a span when it ends, so children arrive before parents. The graph must accept any order and resolve parents later.
- "No root yet" is normal for a running trace. It is the reason live findings are provisional until a root closes.

Retry layers are not part of the standard. They are reconstructed from explicit attempt identity (`operation_id`, `execution_attempt`, sibling HTTP spans) and nesting, and attempts are counted from the leaves, so the result is requests that happened, not configured limits multiplied.

## Sliding windows and progress

Progress is evaluated over windows between repeated operations. For repeated delegations the window of cycle *n* runs from the end of cycle *n-1* to the end of cycle *n*; a cycle with no meaningful state transition in its window is unproductive. This avoids global thresholds and attributes the lack of progress to the specific repeat.

## Live processing

The monitor keeps one incrementally built graph per trace and re-runs the rules every few events. This is simple and keeps live and offline results identical, at the cost of re-evaluating the whole trace each time. A truly incremental rule engine would avoid that and is future work; the current design is fine for traces in the thousands of events, and `eval_every_n_events` trades latency for work.

Finalization turns provisional findings into confirmed ones only for complete traces. An idle trace is finalized as incomplete. Memory is bounded by retention time, trace count and per-trace event count.
