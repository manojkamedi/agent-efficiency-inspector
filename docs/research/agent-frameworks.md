# Agent frameworks

Researched 2026-11-09, status updated 2026-12-20. Of these four, only the OpenAI Agents SDK has an adapter. LangGraph works through OpenInference. The others are listed with what was learned and what is still unknown.

## OpenAI Agents SDK (adapter implemented)

**Verified** (https://openai.github.io/openai-agents-python/tracing/): a trace is one end-to-end workflow, with `workflow_name`, `trace_id` (format `trace_<32 alphanumeric>`), `group_id` (links traces of one conversation), `disabled` and `metadata`. Span types: agent, generation, function, handoff, guardrail and custom, plus default task, turn, transcription, speech and speech-group spans. Spans have `started_at`, `ended_at`, `trace_id`, `parent_id` and `span_data`. Custom processors attach with `add_trace_processor()` (alongside the default exporter) or `set_trace_processors()` (replacing it). The page warns that a redaction processor ahead of an exporter does not guarantee the exporter sees only redacted data.

Mapping in `adapters/openai_agents.py`: `agent` to `agent_run`, `generation` and `response` to `llm_call`, `function` to `tool_call`, `handoff` to `delegation` (from-agent to to-agent), `group_id` to `session_id`, `workflow_name` to `workflow_id`.

**Not verified by the documentation:** the contents of `span_data` (a `usage` object for generations, `from_agent` and `to_agent` for handoffs, `input` and `output` for functions) and the span's own `id`. The adapter uses these field names from prior knowledge of the SDK's public classes. They have since been checked against exports captured from openai-agents 0.28.0, see [the integration page](../../integrations/openai_agents/README.md). No run against OpenAI's own API has been captured.

**Gap:** a handoff span carries no task text, so a repeated handoff has no task fingerprint. AEI-006 reports insufficient evidence for repeated handoffs unless you add a task fingerprint (for example from the child agent's input) in a processor.

## LangGraph (through OpenInference)

Since this research, an export captured from LangGraph 1.3.5 has been tested through [OpenInference](../../integrations/langgraph/README.md). There is no adapter of its own. The notes below are from 2026-11-09.

The documentation page fetched returned only a redirect. The GenAI conventions page does say `invoke_workflow` fits an application-defined graph such as a LangGraph `StateGraph`. From prior knowledge, unverified here: callbacks (shared with LangChain), `astream_events`, stream modes, `recursion_limit` raising `GraphRecursionError`, and per-node `RetryPolicy`. A node retry policy is relevant to AEI-001 and AEI-007.

## CrewAI (planned)

**Verified** (https://docs.crewai.com/en/concepts/event-listener): an event bus emits agent execution (started, completed, error), task (started, completed, failed, evaluation), tool usage (started, finished, error and validation or selection errors) and LLM call (started, completed, failed, stream chunk, thinking chunk) events. A custom listener subclasses `BaseEventListener` and registers handlers with `@crewai_event_bus.on(EventClass)`, each receiving `(source, event)`. All events carry `timestamp` and `type`, and an `agent` is reachable. **Not documented on that page:** tool argument fields and token fields. They would have to be read from the event classes.

## AutoGen (planned)

**Verified** (https://microsoft.github.io/autogen/stable/user-guide/core-user-guide/framework/logging.html): structured events go through a logger named by `EVENT_LOGGER_NAME`. A handler subclasses `logging.Handler`, checks `record.msg`, and is attached to that logger. **Not on that page:** the built-in event classes and their fields (they live in the `autogen_core.logging` reference).

## What this means for the design

The four frameworks expose different shapes, which is why detection works on a canonical model and adapters stay thin. Each planned adapter needs a captured real trace as its fixture before it can be called supported. A starting point for any of them today is the Python SDK (`sdk.py`), which lets a callback or listener emit canonical events directly.
