# LangGraph (planned, not supported yet)

There is **no LangGraph adapter in this release**, and nothing here has been tested against LangGraph. This page records the plan so the work is easy to pick up.

## What is known

The OpenTelemetry GenAI conventions say `invoke_workflow` fits an application-defined graph such as a LangGraph `StateGraph`, so an OpenTelemetry-instrumented LangGraph app that follows them may already produce spans the OTLP adapter understands. That has not been checked. The LangGraph documentation page could not be read when this was researched, so its callbacks, stream modes, `recursion_limit` and node `RetryPolicy` are unverified here. See [docs/research/agent-frameworks.md](../../docs/research/agent-frameworks.md).

## Plan

1. Capture a real trace from a small LangGraph app with a loop, a tool node and a retry policy, once through an OpenTelemetry instrumentation and once through callbacks.
2. If the OpenTelemetry route works with the OTLP adapter, document the required settings and add the capture as a fixture. If node boundaries, retries or state are missing, add the `manoj.*` attributes in a thin callback handler.
3. Otherwise write a callback handler that uses the Python SDK (`manoj_agent_efficiency_inspector.sdk.Tracer`) to emit canonical events, with graph nodes as spans, node retries as attempts with a shared `operation_id`, and a state fingerprint after each step.
4. Only then add LangGraph to the support table.

## Until then

The Python SDK works inside any callback or listener. A node wrapper is enough to get useful rules:

```python
from manoj_agent_efficiency_inspector.sdk import Tracer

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
