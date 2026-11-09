# Existing observability tools

Researched 2026-11-09. Purpose: avoid reinventing storage and UIs, and find the gap.

## Langfuse

**Verified** (https://langfuse.com/docs/observability/data-model): a trace groups observations that share a `trace_id`. Observations are the steps (LLM calls, tool calls, retrieval) and can nest. Generations and events are LLM-specific observation types and `span` is another type. `user_id`, `session_id`, `tags` and `metadata` are stored on every observation. Sessions group traces of one interaction. It is built on OpenTelemetry and batches traces in the background (short-lived apps must flush).

**Not on that page:** usage and cost details, and any loop or duplicate detection.

## Arize Phoenix

**Verified** (https://arize.com/docs/phoenix/tracing/llm-traces): tracing over OpenTelemetry, with a trace tree showing latency, token usage, exceptions, retrieved documents, LLM parameters and tool calls, plus projects, sessions, annotations, metrics and evaluators. Accepts traces over OTLP.

**Not on that page:** OpenInference, and any duplicate-execution or retry-loop detection.

## Reading the gap

The pages describe storing, viewing and evaluating traces. Neither described automatic detection of repeated execution with token and cost attribution. That is an observation about the pages read on one day, not a claim about the products' full feature sets, which were not surveyed.

## What this project does not try to be

A trace store or UI platform. It reads traces from files or from an OpenTelemetry exporter and writes findings. It reuses their vocabulary (traces, sessions, observations, spans) and their wire format (OTLP, OpenInference attributes), and it can analyze exports from any of them as long as the content is OTLP/JSON or canonical JSON.
