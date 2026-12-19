# OpenTelemetry

Two ways in: analyze exported files, or stream spans to the live monitor.

## Files

Save spans as OTLP/JSON (one export request per file, or one per line as JSONL) and analyze them:

```bash
agent-efficiency-inspector analyze example_genai_trace.otlp.json
```

[`example_genai_trace.otlp.json`](example_genai_trace.otlp.json) is a trace modeled on the OpenTelemetry GenAI conventions: an `invoke_agent` span, three `chat` spans with usage (including `gen_ai.usage.cache_read.input_tokens`) and three `execute_tool` spans with identical arguments. The agent span also carries aggregate usage, as many instrumentations do, and the analyzer counts it only once. [`example_hidden_retries.otlp.json`](example_hidden_retries.otlp.json) has HTTP client attempts (`http.request.resend_count`) beneath one `chat` span.

An OpenTelemetry Collector's `file` exporter writes OTLP JSON, which this reads. That is from prior knowledge and was not run here.

## Live

```bash
agent-efficiency-inspector monitor --endpoint localhost:4318
```

```bash
export OTEL_EXPORTER_OTLP_PROTOCOL=http/json
export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
```

OTLP over protobuf and gRPC are not supported (the receiver answers 415 with the fix). The receiver binds to loopback only unless you pass `--allow-remote`, and has no authentication. It also refuses requests addressed to another host name, such as `host.docker.internal` from a container, unless you pass that flag, and always refuses requests from web pages.

## Attributes that are read

Standard names first (`gen_ai.*`, then OpenInference), mapped as described in [docs/research/opentelemetry.md](../../docs/research/opentelemetry.md). Content attributes (`gen_ai.input.messages`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`, `input.value`, `output.value`) are fingerprinted on ingestion and never kept. The **file you saved still contains them**, so disable content capture in your instrumentation if the files will be shared.

## Extra attributes for what the standard lacks

Add these to your spans where they apply. They are the difference between "insufficient evidence" and a confirmed finding for delegation, planning and context rules. Full table in [docs/trace-format.md](../../docs/trace-format.md).

```python
from opentelemetry import trace

span = trace.get_current_span()
span.set_attribute("aei.purpose", "summarize")            # plan, summarize, self_correction, final_answer, ...
span.set_attribute("aei.task.fingerprint", task_hash)     # what a delegation or agent run was asked to do
span.set_attribute("aei.state.fingerprint", state_hash)   # task state after this step
span.set_attribute("aei.operation_id", "op-17")           # shared by retries of one logical operation
span.set_attribute("aei.execution.attempt", 2)
span.set_attribute("aei.retry.layer", "application")      # application, framework or transport
```

Hash values yourself (the Python SDK exposes `fingerprint` and `fingerprint_text` in `agent_efficiency_inspector.normalization`). Never put raw task text in these attributes.
