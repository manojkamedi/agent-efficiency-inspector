# OpenAI Agents SDK

The adapter reads the span and trace objects the SDK exports, as a JSON array, JSONL, or a `{"data": [...]}` envelope.

```bash
agent-efficiency-inspector analyze example_trace.json
```

[`example_trace.json`](example_trace.json) is a Triage agent that hands off to a Billing agent, which calls `lookup_invoice` three times with identical arguments and results. The inspector reports AEI-003 and prices the run from the `usage` objects.

## Status

Implemented. Tested on two kinds of export from openai-agents 0.28.0, and on the hand-built trace above:

- **Live**, with a Claude model through LiteLLM ([`tests/fixtures/openai_agents_live`](../../tests/fixtures/openai_agents_live/)): `generation` spans, handoffs, and the `error` object of failed tools.
- **With a scripted local model** ([`tests/fixtures/captured`](../../tests/fixtures/captured/)): `generation` spans from the Chat Completions API and `response` spans from the Responses API. The SDK and its tracing are real, the model's answers are not.

No run against OpenAI's own API has been captured. If you have one, please contribute the export as a fixture.

## Getting spans out

The SDK lets you add a trace processor next to the default one (`add_trace_processor`) or replace it (`set_trace_processors`). A processor that writes each finished span's export to JSONL produces files this adapter reads. Both kinds of capture were written this way:

```python
import json
from agents import add_trace_processor
from agents.tracing import TracingProcessor

class JsonlProcessor(TracingProcessor):
    def __init__(self, path): self.path = path
    def on_trace_start(self, trace): self._write(trace.export())
    def on_trace_end(self, trace): pass
    def on_span_start(self, span): pass
    def on_span_end(self, span):
        item = span.export()
        response = getattr(span.span_data, "response", None)
        if response is not None:  # the export leaves the model name out, and cost needs it
            item["span_data"]["model"] = response.model
        self._write(item)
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
