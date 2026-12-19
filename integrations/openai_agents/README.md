# OpenAI Agents SDK

The adapter reads the span and trace objects the SDK exports, as a JSON array, JSONL, or a `{"data": [...]}` envelope.

```bash
agent-efficiency-inspector analyze example_trace.json
```

[`example_trace.json`](example_trace.json) is a Triage agent that hands off to a Billing agent, which calls `lookup_invoice` three times with identical arguments and results. The inspector reports AEI-003 and prices the run from the `usage` objects.

## Status

Implemented, and tested on a **hand-built** trace shaped like the documented exports. The tracing documentation confirms the span types and the `started_at`, `ended_at`, `trace_id`, `parent_id` and `span_data` fields. The inner `span_data` field names the adapter relies on (`usage`, `model`, `from_agent`, `to_agent`, `input`, `output`) and the span `id` were **not** confirmed against a live run. Run it on a real export before relying on it, and please contribute that export as a fixture.

## Getting spans out

The SDK lets you add a trace processor next to the default one (`add_trace_processor`) or replace it (`set_trace_processors`). A processor that writes each finished span's export to JSONL produces files this adapter reads. This sketch has not been run:

```python
import json
from agents import add_trace_processor
from agents.tracing import TracingProcessor

class JsonlProcessor(TracingProcessor):
    def __init__(self, path): self.path = path
    def on_trace_start(self, trace): self._write(trace.export())
    def on_trace_end(self, trace): pass
    def on_span_start(self, span): pass
    def on_span_end(self, span): self._write(span.export())
    def shutdown(self): pass
    def force_flush(self): pass
    def _write(self, item):
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(item) + "\n")

add_trace_processor(JsonlProcessor("traces/run.jsonl"))
```

The SDK documentation warns that a redaction processor placed before an exporter does not guarantee the exporter sees redacted data. The export includes generation inputs and outputs and function arguments, so treat the file as sensitive, or set `trace_include_sensitive_data` to false in the SDK. The inspector fingerprints content on ingestion and keeps none of it.

## Known gap

A handoff span carries no task text, so repeated handoffs have no task fingerprint and AEI-006 reports insufficient evidence for them. Add a task fingerprint in your processor (for example, a hash of the input given to the receiving agent) to get a firm verdict.
