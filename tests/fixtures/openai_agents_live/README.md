# Live OpenAI Agents SDK captures

Span and trace exports written by a real run, not modeled by hand. Captured on 2026-12-19 with
openai-agents 0.28.0, driving `claude-haiku-5-5` through the SDK's LiteLLM model. Each line is what
`trace.export()` or `span.export()` returned, written by a `TracingProcessor`.

The agents are a made-up shop's order support. All orders, tracking numbers and policies are
invented. The files hold the prompts, model output and tool arguments of those runs.

| File | Run | What happened |
|---|---|---|
| `simple.jsonl` | Triage hands off to Order Support; two orders. The first carrier lookup times out once | The model did not retry and answered without that order's status. No waste |
| `harder_neutral.jsonl` | Three agents, four orders, two returns. One tracking number times out every time | The model retried the lookup once, then moved on. Below the rule's threshold |
| `harder_retry_prompt.jsonl` | The same, with "if a lookup fails, try it again" added to the prompt | Three identical failing lookups (AEI-003), then the run aborted on "Tool not found" |

What was planted: the carrier timeouts, and in the third run the retry line in the prompt.
Everything else is what the model chose to do.

Not covered: these runs emit `generation` spans. `response` spans, which the SDK emits for
OpenAI's Responses API, have not been captured live. `../captured` has them from a scripted model.
