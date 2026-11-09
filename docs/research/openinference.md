# OpenInference

Researched 2026-11-09 from https://github.com/Arize-ai/openinference/blob/main/spec/semantic_conventions.md.

**Verified.** Attribute keys:

| Purpose | Key |
|---|---|
| Span kind | `openinference.span.kind`: `LLM`, `EMBEDDING`, `CHAIN`, `RETRIEVER`, `RERANKER`, `TOOL`, `AGENT`, `GUARDRAIL`, `EVALUATOR`, `PROMPT`, `DECISION` |
| Model | `llm.model_name` (should match the response model when known), `llm.provider` |
| Tokens | `llm.token_count.prompt`, `llm.token_count.completion`, `llm.token_count.total` |
| Cache | `llm.token_count.prompt_details.cache_read`, `llm.token_count.prompt_details.cache_write` |
| Tools | `tool.name`, `tool.parameters`, `tool_call.function.name`, `tool_call.function.arguments` |
| Content | `input.value`, `output.value` |
| Session | `session.id` |
| Graph | `graph.node.id`, `graph.node.parent_id`, `graph.node.name` |
| Agent | `agent.name` |

Messages and retrieved documents are flattened lists (`llm.input_messages.0.message.role`, `retrieval.documents.0.document.id`). The adapter rebuilds them and then fingerprints the content, so it is not retained.

## Mapping used

| OpenInference | Canonical |
|---|---|
| `LLM`, `EMBEDDING` | `llm_call` |
| `TOOL` | `tool_call` |
| `AGENT` | `agent_run` |
| `RETRIEVER` | `retrieval` (documents become ids and fingerprints) |
| anything else | `other` (the span stays in the tree) |

`llm.token_count.prompt` is treated as including `prompt_details.cache_read`. That is an assumption: the page read lists the keys but this question was not examined in detail. If an instrumentation reports them exclusively, the normalizer will flag `cached > input` rather than adjust silently.

**Not verified:** how Arize Phoenix itself relates to OpenInference. The Phoenix page fetched did not mention it.

## Tested on

`integrations/openinference/example_trace.otlp.json`, a trace built to follow the keys above. It is not a capture from a live OpenInference instrumentor.
