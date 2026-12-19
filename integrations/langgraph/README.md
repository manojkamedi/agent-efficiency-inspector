# LangGraph

There is no adapter of its own, but LangGraph works through [OpenInference](../openinference/). This was tested with an export captured from LangGraph 1.3.5: a tool loop is found, and the tokens are right.

```python
from openinference.instrumentation.langchain import LangChainInstrumentor

LangChainInstrumentor().instrument(tracer_provider=provider)  # your OpenTelemetry provider
```

Export the spans as OTLP/JSON. `scripts/capture_framework_traces.py` does it from start to end.

## Known gaps

- Every graph node arrives as an agent run of its own, so context growth and replay are measured per node and not over the whole graph.
- Node retries (`RetryPolicy`) and the graph state have not been tested.

## Without OpenInference

The Python SDK works inside any callback or listener. A node wrapper is enough to get useful rules:

```python
from agent_efficiency_inspector.sdk import Tracer

tracer = Tracer("traces/graph-run.jsonl", workflow_id="my-graph", framework_name="langgraph-manual")

def traced_node(name, fn):
    def run(state):
        with tracer.span("agent_run", agent_name=name) as span:
            result = fn(state)
            span.set_state(str(sorted(result.keys())))
            return result
    return run
```

This is an untested illustration of using the SDK, not an integration.
