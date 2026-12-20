# Interpreting findings

For each rule: what it means, what to verify with the user's code, and the telemetry that turns "insufficient evidence" into a firm verdict. Rule pages with thresholds and false-positive notes are in `docs/anti-patterns/`.

| Rule | Means | Check in the user's code | Emit for a firm verdict |
|---|---|---|---|
| AEI-001 Blind retries | The same call was retried with the same input and the same permanent failure | Is there a retry wrapper that does not classify errors? Is backoff missing? | shared `operation_id`, `execution_attempt`, `error_type` or `error_signature` |
| AEI-002 Recursive agent execution | An agent invoked itself on the same task | A handoff or tool that targets the calling agent; no recursion guard | `task_fingerprint` on agent runs |
| AEI-003 Tool-call cycling | Same tool, same arguments, same result, repeatedly | Does the planner know the result is final? Is there a per-task cache? Is the corpus really unchanged? | tool argument and result fingerprints; `corpus_fingerprint` for searches |
| AEI-004 Context replay | Documents or replies are resent, inside one prompt or across calls | How the prompt is assembled: is history appended without deduplication? | `prompt_segments` (kind, fingerprint, tokens) |
| AEI-005 Self-correction cycling | Correction rounds repeat outputs or leave state unchanged | Is there an improvement test or a round cap? | `purpose`, `output_fingerprint` or `state_fingerprint` |
| AEI-006 Multi-agent ping-pong | The same task was delegated again with no progress, or two agents bounce it | Does the orchestrator remember what each child returned? Does it add a new requirement when re-delegating? | `task_fingerprint` on delegations, `state_fingerprint` |
| AEI-007 Retry multiplication | Several layers each retry, so requests multiply | Retry settings at application, framework and SDK; own retries in one layer | `operation_id`, `retry_layer`, transport spans |
| AEI-008 Structured-output retry loops | The same schema failure repeated | Is the validator's error fed back? Is constrained decoding available? | `error_type`, `error_signature` on LLM or validation events |
| AEI-009 Unproductive planning | Replanning with no new observation | What triggers the planner? Is there a stalled-state limit? | `purpose=plan`, state or result fingerprints |
| AEI-010 Missing termination | Calls after the task was marked complete | Is completion checked at the top of the loop? | completion signal or `task_completion_status` |
| AEI-011 Tool-result amplification | The same unchanged source was processed again | Is processed output cached by source hash? | `purpose`, `consumed_fingerprints` or document segments |
| AEI-012 Hidden SDK retries | HTTP attempts beneath one application call | The SDK `max_retries` default; are retries visible in your logs? | HTTP client spans under the LLM span |
| AEI-013 Cache rebuilds | A long conversation was processed again because the cache had gone | Was there a break longer than the cache lifetime? Did the system prompt or tools change? | cached and cache-write tokens on LLM calls |

## Reading confidence

The label is high at 0.85 or more, medium at 0.60, low below. The `confidence_factors` list is the whole calculation: a base and signed adjustments. When confidence is lower than expected, the factors usually say why (outcome unknown, progress unobservable, transient error type, partial segment coverage), and the cause is usually missing telemetry rather than a weak finding.

## When a finding looks wrong

1. Read `evidence` and `false_positive_considerations`.
2. Check `legitimate_repetition` in the report: the tool may have judged related repetition fine.
3. Ask whether the situation the rule cannot see applies (an external side effect, a server-side fix between retries).
4. If it is a true false positive, ask the user for a reduced trace (fingerprints only) and suggest filing it. These become regression tests.

## Quantities to quote carefully

- "Estimated avoidable" is a modeled saving. Quote its baseline.
- AEI-004 counts only duplicates inside one prompt as avoidable. Real waste is probably higher, and the tool says so.
- A retry multiplication count (for example 27 attempts for one call) is observed from spans, not computed from settings.
- "Suspected inefficient" is an upper bound and must not be quoted as a saving.
