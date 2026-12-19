# Custom agents

For anything without an adapter, emit canonical events from your own code. Both emitters fingerprint at the source, so raw prompts, arguments and results never reach the file.

## Python

```python
from agent_efficiency_inspector.sdk import Tracer

tracer = Tracer("traces/run-001.jsonl", workflow_id="research")

with tracer.agent("orchestrator", task="summarize the incident reports"):
    with tracer.llm("example-large", provider="example_provider", purpose="route") as call:
        reply = my_llm(prompt)
        call.set_usage(input_tokens=1200, output_tokens=90)    # or call.set_usage(usage=provider_usage_object)
        call.set_output(reply)
    with tracer.retrieval("search_docs", arguments={"query": "retries"}) as call:
        docs = search("retries")
        call.set_documents([{"id": d.id, "content": d.text, "tokens": d.tokens} for d in docs])
    with tracer.delegation("orchestrator", "summarizer", task="summarize documents"):
        ...
```

Spans nest through a context variable, so threads and async tasks keep their own parents. Exceptions mark the span as an error with a signature (never the message). Pass `usage=` the provider's own usage object and OpenAI-style and Anthropic-style shapes are converted correctly. Do not pass 0 for "unknown": leave usage unset.

Useful extras: `set_state(label, completion="completed")`, `set_prompt(messages)` (hashed segments, token counts estimated from length and scaled to your reported input), `set_task(text)`, `tracer.complete(agent)` for an explicit completion signal, and `Tracer(salt=...)`.

Tested in `tests/integration/test_emitters.py`.

## JavaScript and TypeScript

[`js/agent_emitter.mjs`](js/agent_emitter.mjs) is plain ESM with no dependencies (Node 18 or newer). It works from TypeScript; typings are not provided.

```javascript
import { Tracer } from "./agent_emitter.mjs";

const tracer = new Tracer({ file: "traces/run.jsonl", workflowId: "research" });

await tracer.span("agent_run", { agent_name: "orchestrator" }, async (agent) => {
  agent.setTask("summarize the incident reports");
  await tracer.span("llm_call", { agent_name: "orchestrator", model_name: "example-large", model_provider: "example_provider", purpose: "route" }, async (call) => {
    call.setUsage({ inputTokens: 1200, outputTokens: 90 });
  });
  await tracer.span("tool_call", { agent_name: "orchestrator", tool_name: "search_docs" }, async (call) => {
    call.setArguments({ query: "retries" });
    call.setResult(["doc-1", "doc-2"]);
  });
});
```

Parents are tracked with `AsyncLocalStorage`, so they survive `await`. A thrown error marks the span as an error. Fingerprints use the same canonicalization as Python and match it for ASCII input (tested by running Node); non-ASCII text can differ, so compare traces within one language when text is non-ASCII.

## What to emit for each rule

| To get a firm verdict on | Emit |
|---|---|
| Tool cycling | `tool_name`, argument fingerprint, result fingerprint (and `corpus_fingerprint` for searches) |
| Delegation loops, recursion | task fingerprint on delegations or agent runs, plus state fingerprints |
| Context replay, tool-result amplification | `prompt_segments` with kind, fingerprint and tokens (or `consumed_fingerprints`), and `purpose` |
| Retries | a shared `operation_id` and `execution_attempt` on each attempt |
| Missing termination | a completion signal or `task_completion_status="completed"` |
| Cost | `model_provider`, `model_name` and provider usage |

Run `agent-efficiency-inspector rules list` for each rule's required telemetry, and look at `rule_coverage` in any report to see what yours was missing.
