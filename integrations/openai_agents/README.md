# OpenAI Agents SDK

The adapter reads the span and trace objects the SDK exports, as a JSON array, JSONL, or a `{"data": [...]}` envelope.

```bash
agent-efficiency-inspector analyze example_trace.json
```

[`example_trace.json`](example_trace.json) is a Triage agent that hands off to a Billing agent, which calls `lookup_invoice` three times with identical arguments and results. The inspector reports AEI-003 and prices the run from the `usage` objects.

## Status

Implemented. Tested on three **live** captures (openai-agents 0.28.0 driving a Claude model through LiteLLM, kept in [`tests/fixtures/openai_agents_live`](../../tests/fixtures/openai_agents_live/)) and on a hand-built trace. The live runs confirmed the span `id`, the `span_data` fields the adapter reads (`usage`, `model`, `from_agent`, `to_agent`, `input`, `output`) and the `error` object.

Those runs emit `generation` spans. `response` spans, which the SDK emits when it calls OpenAI's Responses API, have **not** been captured live. If you run on an OpenAI model, please contribute the export as a fixture.

## Getting spans out

The SDK lets you add a trace processor next to the default one (`add_trace_processor`) or replace it (`set_trace_processors`). A processor that writes each finished span's export to JSONL produces files this adapter reads. The live captures were written this way:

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
