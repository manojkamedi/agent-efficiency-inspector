# OpenInference

OpenInference instrumentations emit OpenTelemetry spans with `openinference.span.kind` and `llm.*`, `tool.*`, `retrieval.*` attributes. The inspector reads them from OTLP/JSON exactly as it reads OpenTelemetry GenAI spans; no separate step is needed.

```bash
agent-efficiency-inspector analyze example_trace.otlp.json
```

[`example_trace.otlp.json`](example_trace.otlp.json) is an `AGENT` span over three `LLM` and three `RETRIEVER` spans, built from the attribute keys in the OpenInference specification (flattened `llm.input_messages.N.message.*`, `retrieval.documents.N.document.*`, `llm.token_count.*` including `prompt_details.cache_read`). The retriever repeats the same query and gets the same documents, so the inspector reports AEI-003.

This example is modeled on the specification. The adapter is also tested on exports captured from LangGraph and the OpenAI Agents SDK with a scripted model ([`tests/fixtures/captured`](../../tests/fixtures/captured/)).

Mapping and assumptions (notably that `llm.token_count.prompt` includes cache reads) are in [docs/research/openinference.md](../../docs/research/openinference.md).

OpenInference has no field for delegation identity or task state. If you want delegation and planning rules to reach a firm verdict, add the `aei.*` attributes described in [../opentelemetry/README.md](../opentelemetry/README.md).
