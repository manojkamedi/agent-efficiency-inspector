# Implementation plan and status

Status as of 2026-11-09 for version 0.1.0 (release candidate). Each phase lists what was built and how it was checked.

| Phase | Scope | Status |
|---|---|---|
| 1. Research and architecture | Standards review, canonical schema, rule definitions, synthetic traces | Done. Research was partly limited (see [research](research/README.md)) |
| 2. Offline MVP | Ingestion, normalization, graph, initial rules, token accounting, CLI reports | Done |
| 3. Detection and cost analysis | All twelve rules, confidence scoring, pricing catalog, baseline comparison, remediation | Done |
| 4. Live monitoring | OTLP/JSON ingestion, incremental graphs, provisional findings, alerts | Done for OTLP/JSON over HTTP. Protobuf and gRPC are not supported |
| 5. Developer experience | CLI, dashboard, JSON, Markdown and HTML exports, SKILL.md, CI workflow | Done. CI workflow written, never run |
| 6. Validation and release | Tests, benchmarks, interoperability checks, limitations, docs | Done within the limits stated in [limitations](limitations.md). Framework interoperability is verified on fixtures only |

## Decisions made without asking

- **Dependencies:** `jsonschema` and `PyYAML` only. The spec asks for JSON Schema validation and a YAML pricing format; both justify a small dependency. Everything else is standard library, including the HTTP receiver.
- **Dataclasses, not pydantic.** Fewer dependencies, enough validation given the JSON Schema.
- **OTLP/JSON only.** Protobuf needs the OpenTelemetry proto package. Not worth a dependency for the MVP, and exporters can be switched to `http/json` by environment variable.
- **Conservative avoidable estimates** over larger, less defensible ones.
- **Frameworks without an adapter are labelled planned**, not "supported via OpenTelemetry", because nothing here was verified against them.
- **A fast structural pre-check in front of JSON Schema validation**, after profiling showed schema validation was about 85% of ingestion time. A fuzz test proves the pre-check never accepts what the schema rejects.

## Bugs the checks caught (kept as regression tests)

- Replay and growth were grouped by agent name, so a summarizer re-invoked by a delegation looked like a growing context. Now scoped to the agent run.
- Growth was measured against the agent's first call even when that call was a small routing call. Now measured over the calls that carry segment data.
- A call starting at the same instant as the completion signal was excluded from AEI-010. Ties now resolve by event order.
- The fast validator raised on a list or object in an enum field instead of rejecting it (found by the fuzz test).
- The JavaScript emitter had an invalid escape sequence (found by running Node in the tests).
- The dashboard printed "null" under the detail header and truncated two model names to the same text (found by rendering it).

## Remaining work

Ordered by value:

1. Run the adapters against output from live frameworks (OpenAI Agents SDK, an OpenTelemetry-instrumented LangChain or LangGraph app) and fix mismatches.
2. LangGraph, CrewAI and AutoGen adapters, each with a captured real trace as a fixture.
3. A second author writes benchmark scenarios, and the suite gains labelled real traces.
4. OTLP/protobuf and gRPC ingestion behind an optional extra.
5. Cross-trace analysis (the same work repeated across runs) and optional local semantic similarity.
6. A live-updating dashboard served by the monitor.
7. Run the CI matrix on Python 3.10, 3.11 and 3.12 and fix what it finds.
