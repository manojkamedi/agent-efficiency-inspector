# Research notes

Researched on **2026-11-09** from official documentation where reachable. This page lists what was read, what each source established, what the project reuses, and what it had to define itself. It also lists what could **not** be verified, so nobody mistakes a gap for a finding. It is a record of that date; [limitations](../limitations.md) has the current status.

Method note: pages were fetched through a tool that summarizes the page with a small model. Claims below are marked **verified** only when that summary quoted the fact from the page. Quoted numbers (such as pricing multipliers) are not used anywhere in the code.

## Decision table

| Decision | Existing solution or standard | Advantages | Limitations | Reused | Implemented independently |
|---|---|---|---|---|---|
| Trace transport and ids | OTLP/HTTP, JSON encoding ([otlp](opentelemetry.md)) | Universal, exporters already speak it | JSON is verbose; protobuf is the default encoding | Endpoint paths, hex trace and span ids, int64-as-string, response codes, port 4318 | A stdlib HTTP receiver. No protobuf or gRPC |
| LLM, agent and tool span attributes | OpenTelemetry GenAI semantic conventions ([opentelemetry](opentelemetry.md)) | Vendor-neutral names for models, usage, agents, tools | Marked *Development*; names have moved; no field for delegation identity, task fingerprints, retry layers or prompt segments | `gen_ai.*` attribute mapping, operation names (`invoke_agent`, `chat`, `execute_tool`) | `aei.*` extension attributes for what the standard lacks |
| LLM tracing in practice | OpenInference ([openinference](openinference.md)) | Rich span kinds and flattened message attributes; used by Phoenix and many instrumentors | Different attribute names from OTel GenAI | Span kinds, `llm.*`, `tool.*`, `retrieval.documents.*` mapping | Normalization of both into one canonical event |
| Usage and cache accounting | Provider usage objects ([provider usage](provider-usage-and-pricing.md)) | Authoritative counts | Providers disagree whether "input" includes cached tokens | Provider-reported numbers | The normalization rule that makes input the total and cache a subset |
| Pricing | Provider rate cards | Real prices | Change often, differ by model and date, vary by contract | Cache-read and cache-write as separate rates | A user-supplied, dated, versioned catalog. No built-in prices |
| Framework tracing | OpenAI Agents SDK, LangGraph, CrewAI, AutoGen ([frameworks](agent-frameworks.md)) | Each exposes execution events | Four different models; only some are documented in detail | OpenAI Agents span types | A canonical model, plus one adapter (OpenAI Agents). The rest planned |
| Observability platforms | Langfuse, Arize Phoenix ([observability tools](observability-tools.md)) | Mature trace storage and UIs, built on OpenTelemetry | The pages read describe tracing and evaluation, not loop or duplicate-execution detection | Their trace and session vocabulary | Deterministic waste detection, which those pages do not describe |
| Duplicate and loop detection | General techniques ([detection techniques](detection-techniques.md)) | Hashing and graph correlation are well understood | Naive equality flags legitimate repetition | Content hashing, parent-child correlation, sliding windows | The qualification logic (corpus, freshness, task, progress) and the confidence model |
| Live processing | Incremental evaluation over a stream | Simple, predictable | Re-evaluation cost grows with trace length | Plain batching | The `LiveMonitor`, provisional versus confirmed rules |

## What could not be verified

- **OpenTelemetry `execute_tool` attributes** (`gen_ai.tool.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`): a direct fetch of the primary page returned 404. Secondary sources describe `gen_ai.tool.name` as required on `execute_tool` spans; the argument and result names are used by the adapter as best known and are tested only against a fixture built from them.
- **`gen_ai.usage.cache_creation.input_tokens`**: the page read defines `gen_ai.usage.cache_write.input_tokens`, not `cache_creation`. The adapter accepts both spellings.
- **LangGraph documentation**: the page fetched was a redirect with no content. Statements about `recursion_limit`, `RetryPolicy` and stream modes in project docs come from prior knowledge and are unverified.
- **OpenAI Agents SDK span payload fields** (`usage`, `from_agent`, `to_agent`, `input`, `output`, and a span `id`): the tracing page lists span types and `trace_id`, `parent_id`, `started_at`, `ended_at`, `span_data`, but did not describe the inner fields or a span id. Exports captured later from openai-agents 0.28.0 are read correctly.
- **HTTP client and SDK default retry behaviour** (retry counts, backoff, which statuses are retried): not researched. The design does not depend on defaults; it counts observed spans.
- **Provider usage for providers other than OpenAI-style and Anthropic-style APIs**: not covered.
- **OpenAI `reasoning_tokens`**: the caching page read did not mention it. The normalizer reads `output_tokens_details.reasoning_tokens` and `completion_tokens_details.reasoning_tokens` from prior knowledge.
- **Langfuse usage and cost details, Phoenix and OpenInference**: the Langfuse page did not cover them; the Phoenix page did not mention OpenInference.

## Source index

All fetched 2026-11-09. Links are to the official pages.

- OpenTelemetry GenAI semantic conventions (moved repository): https://github.com/open-telemetry/semantic-conventions-genai (`docs/gen-ai/client-inference.md`, `docs/gen-ai/gen-ai-agent-spans.md`)
- OpenTelemetry blog, GenAI observability: https://opentelemetry.io/blog/2026/genai-observability/
- OTLP specification: https://opentelemetry.io/docs/specs/otlp/
- OpenInference semantic conventions: https://github.com/Arize-ai/openinference/blob/main/spec/semantic_conventions.md
- OpenAI prompt caching: https://developers.openai.com/api/docs/guides/prompt-caching
- Anthropic prompt caching: https://platform.claude.com/docs/en/build-with-claude/prompt-caching
- OpenAI Agents SDK tracing: https://openai.github.io/openai-agents-python/tracing/
- CrewAI event listener: https://docs.crewai.com/en/concepts/event-listener
- AutoGen structured logging: https://microsoft.github.io/autogen/stable/user-guide/core-user-guide/framework/logging.html
- Langfuse data model: https://langfuse.com/docs/observability/data-model
- Arize Phoenix tracing: https://arize.com/docs/phoenix/tracing/llm-traces
- LangGraph low-level concepts: https://langchain-ai.github.io/langgraph/concepts/low_level/ (redirected, no content read)
