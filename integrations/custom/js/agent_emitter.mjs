// Minimal canonical-event emitter for custom JavaScript / TypeScript agents.
//
//   import { Tracer } from "./agent_emitter.mjs";
//   const tracer = new Tracer({ file: "traces/run.jsonl", workflowId: "research" });
//   await tracer.span("agent_run", { agent_name: "orchestrator" }, async (agent) => {
//     await tracer.span("tool_call", { tool_name: "search" }, async (call) => {
//       call.setArguments({ query: "retries" });
//       call.setResult(["doc-1", "doc-2"]);
//     });
//   });
//
// Values you pass are fingerprinted here; the original content is never written. The
// canonicalization (sorted keys, collapsed whitespace, JSON-in-strings parsed) and the
// fingerprint (first 16 hex chars of SHA-256) follow the Python implementation, so ASCII
// inputs produce identical fingerprints in both languages. Non-ASCII text can differ because
// Python escapes it in its JSON canonical form; see docs/privacy.md.

import { createHash, randomBytes } from "node:crypto";
import { appendFileSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { AsyncLocalStorage } from "node:async_hooks";

const VOLATILE = new Set(["timestamp", "request_id", "requestid", "req_id", "x-request-id", "trace_id", "span_id", "nonce", "idempotency_key", "created_at", "updated_at"]);

function normText(text) {
  return text.normalize("NFKC").split(/\s+/).filter(Boolean).join(" ");
}

export function canonicalize(value) {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value !== null && typeof value === "object") {
    const out = {};
    for (const key of Object.keys(value).sort()) {
      if (!VOLATILE.has(key.toLowerCase())) out[key] = canonicalize(value[key]);
    }
    return out;
  }
  if (typeof value === "string") {
    const t = value.trim();
    if ((t.startsWith("{") && t.endsWith("}")) || (t.startsWith("[") && t.endsWith("]"))) {
      try { return canonicalize(JSON.parse(t)); } catch { /* not JSON */ }
    }
    return normText(value);
  }
  if (typeof value === "number") return Number.isInteger(value) ? value : Math.round(value * 1e9) / 1e9;
  return value;
}

// Python's json.dumps(sort_keys=True, separators=(",", ":")) with ensure_ascii=True.
function dumps(value) {
  if (value === null) return "null";
  if (Array.isArray(value)) return "[" + value.map(dumps).join(",") + "]";
  if (typeof value === "object") return "{" + Object.keys(value).sort().map((k) => dumps(k) + ":" + dumps(value[k])).join(",") + "}";
  if (typeof value === "string") {
    return JSON.stringify(value).replace(/[\u007f-\uffff]/g, (c) => String.fromCharCode(92) + "u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  }
  return JSON.stringify(value);
}

export function fingerprint(value, salt = "") {
  return createHash("sha256").update(salt + dumps(canonicalize(value))).digest("hex").slice(0, 16);
}

export function fingerprintText(text, salt = "") {
  return createHash("sha256").update(salt + normText(text)).digest("hex").slice(0, 16);
}

const now = () => new Date().toISOString();

export class Span {
  constructor(tracer, event) { this.tracer = tracer; this.event = event; }
  set(fields) { for (const [k, v] of Object.entries(fields)) if (v !== undefined && v !== null) this.event[k] = v; return this; }
  setUsage({ inputTokens, outputTokens, cachedInputTokens, cacheWriteInputTokens, reasoningTokens }) {
    return this.set({ input_tokens: inputTokens, output_tokens: outputTokens, cached_input_tokens: cachedInputTokens, cache_write_input_tokens: cacheWriteInputTokens, reasoning_tokens: reasoningTokens });
  }
  setArguments(value) { return this.set({ tool_arguments_fingerprint: fingerprint(value, this.tracer.salt) }); }
  setResult(value, tokens) {
    const text = typeof value === "string" ? value : JSON.stringify(value);
    return this.set({ tool_result_fingerprint: fingerprint(value, this.tracer.salt), tool_result_tokens: tokens ?? Math.max(1, Math.ceil(text.length / 4)) });
  }
  setOutput(text) { return this.set({ output_fingerprint: fingerprintText(text, this.tracer.salt) }); }
  setTask(text) { return this.set({ task_fingerprint: fingerprintText(text, this.tracer.salt) }); }
  setState(label, completion) { return this.set({ task_state: label, state_fingerprint: fingerprintText(label, this.tracer.salt), task_completion_status: completion }); }
  fail(errorType) { return this.set({ status: "error", error_type: errorType }); }
}

export class Tracer {
  constructor({ file = null, traceId = null, workflowId = null, frameworkName = "custom-javascript", salt = "", onEvent = null } = {}) {
    this.file = file; this.traceId = traceId ?? randomBytes(16).toString("hex");
    this.workflowId = workflowId; this.frameworkName = frameworkName; this.salt = salt;
    this.onEvent = onEvent; this.events = []; this.als = new AsyncLocalStorage();
    if (file) mkdirSync(dirname(file), { recursive: true });
  }

  async span(eventType, fields, fn) {
    const spanId = randomBytes(8).toString("hex");
    const event = { schema_version: "1.0", trace_id: this.traceId, span_id: spanId, event_type: eventType, timestamp: now(), framework_name: this.frameworkName };
    const parent = this.als.getStore();
    if (parent) event.parent_span_id = parent;
    if (this.workflowId) event.workflow_id = this.workflowId;
    Object.assign(event, fields);
    const handle = new Span(this, event);
    try {
      return await this.als.run(spanId, () => fn(handle));
    } catch (error) {
      handle.fail(error?.name ?? "Error");
      throw error;
    } finally {
      event.end_timestamp = now();
      if (!event.status) event.status = "ok";
      this.events.push(event);
      if (this.file) appendFileSync(this.file, JSON.stringify(event) + "\n");
      if (this.onEvent) this.onEvent(event);
    }
  }
}
