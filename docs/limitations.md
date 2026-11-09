# Capabilities and limitations

What is implemented and tested, what is partial, what is only planned. Nothing is claimed beyond this page.

## Detection capabilities

| Capability | Status | Notes |
|---|---|---|
| Twelve rules AEI-001 to AEI-012 | Implemented, unit-tested, benchmarked | One synthetic positive scenario for most rules |
| Seven metrics (RAR, CGR, DTCR, ERR, TRR, PE, CA) | Implemented | Reported as unavailable, with a reason, when inputs are missing |
| Retry multiplication from observed spans | Implemented | Needs `operation_id`, `execution_attempt` or sibling HTTP spans. Does not infer retries from similarity |
| Delegation repetition and ping-pong | Implemented | Needs a task fingerprint to be confirmed; progress telemetry raises confidence |
| Repeated retrieval qualified by corpus, freshness and results | Implemented | Needs result fingerprints; `corpus_fingerprint` and `freshness_windows` are optional |
| Context replay | Implemented | Needs prompt segment fingerprints with kinds and token counts |
| Provisional vs confirmed findings | Implemented | Same rule offline and live |
| Insufficient-evidence results and rule coverage | Implemented | |
| Pricing catalog, history, cached and cache-write rates | Implemented | Illustrative rates only ship with the project |
| Semantic or content-aware similarity | **Not implemented** | Optional in the brief; deliberately out of the MVP |
| Cross-trace duplicate detection (the same work repeated in different runs) | **Not implemented** | Analysis is per trace |
| Detection of waste that needs knowledge of external side effects | **Not possible** from telemetry | See each rule's false-positive notes |

## Known detection gaps

- **Exact duplicates only for processing.** AEI-011 matches identical consumed source sets with identical instructions. Overlapping but different sets are not flagged.
- **Conservative savings.** AEI-004 counts only duplicates inside one prompt as avoidable. Replay across calls is an estimate. Real waste is probably larger.
- **Needs fingerprints.** With no prompt segments, no task fingerprints and no result hashes, most rules can only say "insufficient evidence". That is intended, and it is also a real adoption cost.
- **Thresholds are defaults, not truths.** They were chosen for the synthetic suite and common sense, not tuned on production data.
- **Progress is defined narrowly.** Only state changes, completion, novel tool results and validation count. A workflow that makes real progress purely through LLM text, with no state or tool signal, will look stalled when state telemetry exists and unobservable when it does not.
- **One retry layer per attempt chain.** Attempts must be siblings or share an operation id. A retry implemented as a child of the previous attempt (a chain) is counted as nesting, not as a retry layer.
- **Timestamps.** Ordering uses timestamps with event order as a tie-break. Clock skew across machines can reorder events.

## Input support

| Format | Status | Verified against |
|---|---|---|
| Canonical JSON / JSONL | Implemented | tests |
| OTLP/JSON with OpenTelemetry GenAI conventions | Implemented | a fixture modeled on the published conventions, not a live exporter |
| OpenInference attributes over OTLP/JSON | Implemented | a fixture modeled on the published conventions |
| OpenAI Agents SDK trace export | Implemented | a fixture modeled on the documented span and trace shapes. The inner field names (`span_data.usage`, `from_agent`, `to_agent`, `input`, `output`) come from the SDK's public classes and were not confirmed against a live run |
| Python SDK emitter | Implemented | tests |
| JavaScript emitter | Implemented | tests that run Node and check fingerprint parity with Python for ASCII input |
| OTLP over protobuf | **Not supported** | requests get HTTP 415 with instructions |
| OTLP over gRPC | **Not supported** | |
| LangGraph | **Planned** | no adapter shipped; see `integrations/langgraph/` |
| CrewAI | **Planned** | no adapter shipped |
| AutoGen | **Planned** | no adapter shipped |
| TypeScript typings for the emitter | Not provided | the emitter is plain JavaScript |

The GenAI semantic conventions are still marked *Development* upstream and attribute names have moved before. The adapter accepts several spellings (for example both `gen_ai.usage.cache_creation.input_tokens` and `gen_ai.usage.cache_write.input_tokens`), but a future change upstream may need an adapter update.

## Live monitoring

Implemented: incremental graphs, provisional alerts, finalization, idle timeout, retention and size limits, OTLP/JSON over HTTP on loopback.

Limits: in-memory only; one process; evaluation re-runs the rules over a whole trace every few events, which is fine for traces of thousands of events and not designed for hundreds of thousands in one trace; no authentication on the receiver (hence loopback by default); no persistence across restarts. Latency figures are in-process and exclude exporter and network time. A dashboard that updates live is not provided: the dashboard is a static file built from traces or reports.

## Platforms and versions

Developed on Windows. The full suite (284 tests) passes on Python 3.11, 3.13 and 3.14, and the JavaScript emitter was tested with Node 24. The package declares Python 3.10 and newer, but 3.10 and 3.12 were not available here and have not been run. Linux and macOS have not been run. No continuous-integration run has happened yet; the workflow in `.github/workflows/ci.yml` (Python 3.10 to 3.12 on Ubuntu and Windows) is written but unproven. Ruff and strict mypy were run locally and are clean.

## Research limits

The standards were read from their official pages on 2026-11-09, but not every page was reachable, and some facts are unverified. See [research](research/README.md) for exactly which.

## Not measured

Memory use, behaviour at scale (millions of spans), accuracy on real traces, cross-framework interoperability beyond the fixtures above.
