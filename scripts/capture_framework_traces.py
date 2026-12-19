"""Capture what real agent frameworks export, for tests/fixtures/captured.

    pip install openai-agents langgraph langchain-openai opentelemetry-sdk \
        opentelemetry-exporter-otlp-proto-common openinference-instrumentation-openai-agents \
        openinference-instrumentation-langchain
    python scripts/capture_framework_traces.py tests/fixtures/captured

The frameworks, their tracing and the exporters are real. The model is a local server with
scripted answers, so nothing leaves the machine and the waste is known: three identical
``lookup_invoice`` calls, then the answer. Ids and timestamps differ on every run.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from agents import (
    Agent,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    Runner,
    function_tool,
)
from agents.tracing import TracingProcessor, set_trace_processors
from google.protobuf.json_format import MessageToDict
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent
from openai import AsyncOpenAI
from openinference.instrumentation.langchain import LangChainInstrumentor
from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

MODEL = "scripted-model"
LOOKUPS = 3
QUESTION, ANSWER = "Is INV-7 paid?", "Invoice INV-7 is paid."


class ScriptedModel(BaseHTTPRequestHandler):
    """Asks for the same lookup until it has seen LOOKUPS results, then answers."""

    def log_message(self, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        chat = "messages" in body
        history = body["messages"] if chat else body["input"]
        seen = sum(1 for m in history if m.get("role") == "tool" or m.get("type") == "function_call_output")
        data = json.dumps(self.chat(seen) if chat else self.response(seen)).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def chat(seen: int) -> dict[str, Any]:
        tokens, done = 400 + 60 * seen, seen >= LOOKUPS
        call = {"name": "lookup_invoice", "arguments": json.dumps({"invoice_id": "INV-7"})}
        message: dict[str, Any] = {"role": "assistant", "content": ANSWER if done else None}
        if not done:
            message["tool_calls"] = [{"id": f"call_{seen}", "type": "function", "function": call}]
        return {
            "id": f"chatcmpl-{seen}", "object": "chat.completion", "created": 0, "model": MODEL,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop" if done else "tool_calls"}],
            "usage": {
                "prompt_tokens": tokens, "completion_tokens": 20, "total_tokens": tokens + 20,
                "prompt_tokens_details": {"cached_tokens": 100},
            },
        }

    @staticmethod
    def response(seen: int) -> dict[str, Any]:
        tokens = 400 + 60 * seen
        if seen >= LOOKUPS:
            content = [{"type": "output_text", "text": ANSWER, "annotations": []}]
            item = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": content}
        else:
            item = {
                "type": "function_call", "id": f"fc_{seen}", "call_id": f"call_{seen}", "status": "completed",
                "name": "lookup_invoice", "arguments": json.dumps({"invoice_id": "INV-7"}),
            }
        return {
            "id": f"resp_{seen}", "object": "response", "created_at": 0, "model": MODEL, "status": "completed",
            "output": [item], "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "error": None,
            "incomplete_details": None, "instructions": None, "metadata": {}, "temperature": 1, "top_p": 1,
            "usage": {
                "input_tokens": tokens, "output_tokens": 20, "total_tokens": tokens + 20,
                "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        }


class Keep(TracingProcessor):
    """The processor from integrations/openai_agents/README.md, writing to a list."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def on_trace_start(self, trace: Any) -> None:
        self.items.append(trace.export())

    def on_trace_end(self, trace: Any) -> None:
        pass

    def on_span_start(self, span: Any) -> None:
        pass

    def on_span_end(self, span: Any) -> None:
        item = span.export()
        response = getattr(span.span_data, "response", None)
        if response is not None:  # the SDK's export leaves the model name out
            item["span_data"]["model"] = response.model
        self.items.append(item)

    def shutdown(self) -> None:
        pass

    def force_flush(self) -> None:
        pass


def lookup_invoice(invoice_id: str) -> str:
    """Look up an invoice."""
    return f"{invoice_id}: paid"


def memory_provider() -> tuple[InMemorySpanExporter, TracerProvider]:
    memory, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    return memory, provider


def save_otlp(memory: InMemorySpanExporter, path: Path) -> None:
    document = MessageToDict(encode_spans(memory.get_finished_spans()))
    for resource in document["resourceSpans"]:
        for scope in resource["scopeSpans"]:
            for span in scope["spans"]:
                # OTLP/JSON has hex ids. Protobuf's own JSON mapping writes base64.
                for key in ("traceId", "spanId", "parentSpanId"):
                    if span.get(key):
                        span[key] = base64.b64decode(span[key]).hex()
    path.write_text(json.dumps(document) + "\n", encoding="utf-8")


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    client = AsyncOpenAI(base_url=url, api_key="local", max_retries=0)
    models = {
        "responses": OpenAIResponsesModel(MODEL, client),
        "chat": OpenAIChatCompletionsModel(MODEL, client),
    }

    def run_agents_sdk(model: Any) -> None:
        tools = [function_tool(lookup_invoice)]
        agent = Agent(name="Billing", instructions="Answer billing questions.", tools=tools, model=model)
        asyncio.run(Runner.run(agent, QUESTION))

    for label, model in models.items():
        keep = Keep()
        set_trace_processors([keep])
        run_agents_sdk(model)
        (out / f"openai_agents_{label}.json").write_text(json.dumps(keep.items, default=str) + "\n", encoding="utf-8")

    memory, provider = memory_provider()
    OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)
    run_agents_sdk(models["responses"])
    OpenAIAgentsInstrumentor().uninstrument()
    save_otlp(memory, out / "openinference_openai_agents.otlp.json")

    memory, provider = memory_provider()
    LangChainInstrumentor().instrument(tracer_provider=provider)
    graph = create_react_agent(ChatOpenAI(model=MODEL, base_url=url, api_key="local"), [lookup_invoice], name="billing")
    graph.invoke({"messages": [("user", QUESTION)]})
    LangChainInstrumentor().uninstrument()
    save_otlp(memory, out / "openinference_langgraph.otlp.json")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
