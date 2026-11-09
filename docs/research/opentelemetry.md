# OpenTelemetry: GenAI conventions and OTLP

Researched 2026-11-09.

## GenAI semantic conventions

**Verified.** The conventions now live in https://github.com/open-telemetry/semantic-conventions-genai. The old page under opentelemetry.io carries a notice that it moved. The pages read are marked **Development** (status banner), so names can still change.

Inference spans (`docs/gen-ai/client-inference.md`):

| Attribute | Requirement | Meaning |
|---|---|---|
| `gen_ai.provider.name` | Required | the provider |
| `gen_ai.request.model` | Conditionally required | model requested |
| `gen_ai.response.model` | Recommended | model that answered |
| `gen_ai.usage.input_tokens` | Recommended | "SHOULD include cached tokens and input tokens of all modalities" |
| `gen_ai.usage.output_tokens` | Recommended | output tokens |
| `gen_ai.usage.cache_read.input_tokens` | Recommended when available and non-zero | input tokens served from a provider cache |
| `gen_ai.usage.cache_write.input_tokens` | defined on the page | tokens written to a provider cache |
| `gen_ai.usage.reasoning.output_tokens` | Recommended when available and non-zero | output tokens used for reasoning |

Agent spans (`docs/gen-ai/gen-ai-agent-spans.md`): `gen_ai.operation.name` is `invoke_agent` when an LLM drives control flow, `invoke_workflow` when the application defines it (a LangGraph `StateGraph` is the example given), `create_agent` for creation. Span name is `{operation} {agent name}`. `gen_ai.agent.name`, `gen_ai.conversation.id` and `error.type` are conditionally required. `gen_ai.usage.input_tokens` and `output_tokens` are recommended on `invoke_agent` spans as well, which is why the ledger must not add an agent span's usage to its children's.

The OpenTelemetry blog on GenAI observability shows span names `invoke_agent`, `chat` and `execute_tool` in a trace tree.

**Not verified:** the `execute_tool` page (a guessed URL returned 404). Secondary sources say `gen_ai.tool.name` is required. The `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result` names are used from those sources.

## What is reused and what is not

Reused: every attribute above, mapped into canonical fields (`adapters/otel.py`). Not covered by the standard, so defined here as `manoj.*` extension attributes: delegation target and task identity, state fingerprints, retry layer and operation id, replay segments, corpus fingerprint, completion status. See [trace format](../trace-format.md).

## OTLP

**Verified** from https://opentelemetry.io/docs/specs/otlp/:

- OTLP/HTTP defaults to port 4318 and `POST /v1/traces`.
- Bodies are `application/x-protobuf` or `application/json`; the server must answer in the type it received. Gzip is optional.
- JSON encoding: `traceId` and `spanId` are hex strings (not base64); enums are integers; 64-bit integers are decimal strings (decoders must accept numbers too); field names are lowerCamelCase; unknown fields are ignored.
- 200 is full or partial success (clients must not retry partial success); 400 is permanent; 413 for too-large bodies (64 MiB recommended); 429, 502, 503 and 504 are retryable.

The receiver in `monitoring/server.py` follows these rules: JSON only, gzip accepted, hex ids, int64 strings accepted, partial-success response for spans that fail validation, 413 above 64 MiB, and 415 with an explanation for protobuf.
