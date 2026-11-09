# Canonical trace format

Schema version 1.0. The JSON Schema is [`schemas/event.schema.json`](../schemas/event.schema.json). Validate files with `manoj-inspector validate`.

A trace is a set of **events**. One event is one span-like unit of work: an agent run, an LLM call, a tool call, a delegation, a transport attempt. Events link by `span_id` and `parent_span_id`. File order does not matter; the analyzer sorts by time and rebuilds the hierarchy, so a child may appear before its parent (OpenTelemetry exporters send children first).

## File shapes

```json
{ "schema_version": "1.0", "trace_id": "t-1", "workflow_id": "research", "events": [ { "...": "..." } ] }
```

Also accepted: a JSON array of events, JSONL with one event per line, and `{"traces": [ ... ]}`. Top-level `trace_id`, `workflow_id`, `session_id`, `framework_name` and `model_provider` act as defaults for events that omit them.

## Required fields

`trace_id`, `span_id`, `event_type`, `timestamp`. Everything else is optional and nullable. The more you supply, the more rules can reach a firm conclusion; the report's `rule_coverage` section lists what each rule could not evaluate and why.

## Fields

| Field | Meaning |
|---|---|
| `trace_id`, `span_id`, `parent_span_id` | identity and hierarchy |
| `session_id`, `workflow_id`, `operation_id` | grouping. `operation_id` marks attempts of one logical operation |
| `event_type` | `agent_run`, `delegation`, `llm_call`, `tool_call`, `retrieval`, `planning`, `validation`, `http_request`, `state_transition`, `completion_signal`, `other` (aliases such as `llm`, `tool`, `handoff` are accepted) |
| `timestamp`, `end_timestamp` | ISO 8601, or epoch seconds, milliseconds, microseconds or nanoseconds. A timestamp with no zone is assumed UTC and noted |
| `agent_name`, `target_agent_name` | the acting agent; the child agent of a delegation |
| `framework_name`, `model_provider`, `model_name` | provenance. Needed to price a call |
| `execution_attempt`, `execution_depth`, `retry_layer` | attempt number from 1; nesting; `application`, `framework` or `transport` |
| `purpose` | what a call is for: `plan`, `summarize`, `self_correction`, `final_answer`, ... Rules use it to tell planning, processing and correction from ordinary calls |
| `tool_name`, `tool_arguments_fingerprint`, `tool_result_fingerprint`, `tool_result_tokens` | tool identity and content hashes |
| `task_fingerprint` | hash of the task a delegation or agent run was given |
| `prompt_fingerprint`, `output_fingerprint` | hashes of the prompt and the model output |
| `prompt_segments` | `[{fingerprint, kind, tokens}]`: the prompt split into hashed parts. Kinds: `system`, `instructions`, `tools_schema`, `user`, `assistant_output`, `tool_result`, `document`, `agent_response`, `retrieved_context`, `history`, `other` |
| `consumed_fingerprints` | source fingerprints an LLM call processed (when you cannot supply segments) |
| `document_ids`, `document_fingerprints`, `corpus_fingerprint` | retrieval results, and a hash of the searched corpus version. A changed corpus makes a repeated search legitimate |
| `state_fingerprint`, `task_state`, `task_completion_status` | task state after the event; `not_started`, `in_progress`, `completed`, `failed`, `cancelled`, `unknown` |
| `status`, `error_type`, `error_signature` | `ok`, `error`, `timeout`, `cancelled`, `unknown`. The signature is a hash of the normalized message |
| `input_tokens`, `output_tokens`, `cached_input_tokens`, `cache_write_input_tokens`, `reasoning_tokens` | provider usage |
| `attributes` | free-form scalar extras (redacted, truncated) |

## Token conventions

`input_tokens` is the **total** input and already includes cached and cache-write tokens. Both are subsets. Providers that report them separately (Anthropic style) must be summed before storing, or passed as a `usage` object and the normalizer will do it. **Omit a field you do not know. Do not write 0.** A missing value is "unknown" and is reported as unknown; a `0` is a real zero.

## Content never needs to be in the file

Write fingerprints. If you would rather hand over raw values, the normalizer accepts these input-only fields, hashes them, and discards them: `tool_arguments`, `tool_result`, `prompt_text`, `prompt_messages`, `output_text`, `task_text`, `documents`, `error_message`, `error`, `usage`. The Python SDK and the JavaScript emitter fingerprint at the source so raw content never reaches the file.

## Minimal example

```json
{
  "schema_version": "1.0",
  "trace_id": "t-1",
  "events": [
    {"span_id": "root", "event_type": "agent_run", "agent_name": "assistant", "timestamp": "2026-01-15T10:00:00Z", "end_timestamp": "2026-01-15T10:00:05Z"},
    {"span_id": "c1", "parent_span_id": "root", "event_type": "llm_call", "model_provider": "example_provider", "model_name": "example-large",
     "timestamp": "2026-01-15T10:00:01Z", "input_tokens": 900, "output_tokens": 120},
    {"span_id": "c2", "parent_span_id": "root", "event_type": "tool_call", "tool_name": "search",
     "timestamp": "2026-01-15T10:00:02Z", "tool_arguments_fingerprint": "9f2c4e1ab0d37c55", "tool_result_fingerprint": "41be7a90c2d86f13"}
  ]
}
```

## Extra OpenTelemetry attributes

Where the standard conventions have no field, set these on spans. They override the standard mapping.

| Attribute | Canonical field |
|---|---|
| `manoj.event_type` | `event_type` (for example `delegation`) |
| `manoj.target_agent`, `manoj.agent_name` | `target_agent_name`, `agent_name` |
| `manoj.task.fingerprint`, `manoj.task.state`, `manoj.state.fingerprint` | `task_fingerprint`, `task_state`, `state_fingerprint` |
| `manoj.operation_id`, `manoj.execution.attempt`, `manoj.retry.layer` | retry identity |
| `manoj.purpose`, `manoj.completion.status`, `manoj.corpus.fingerprint` | `purpose`, `task_completion_status`, `corpus_fingerprint` |
| `manoj.tool.arguments.fingerprint`, `manoj.tool.result.fingerprint`, `manoj.tool.result.tokens` | tool hashes and size |
| `manoj.document.ids`, `manoj.document.fingerprints`, `manoj.consumed.fingerprints`, `manoj.prompt.segments` | JSON arrays |
| `manoj.error.signature`, `manoj.session_id`, `manoj.workflow_id` | `error_signature`, `session_id`, `workflow_id` |
