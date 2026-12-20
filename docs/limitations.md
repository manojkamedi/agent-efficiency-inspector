# Capabilities and limitations

What is implemented and tested, what is partial, what is only planned. Nothing is claimed beyond this page.

## Detection capabilities

| Capability | Status | Notes |
|---|---|---|
| Thirteen rules AEI-001 to AEI-013 | Implemented, unit-tested, benchmarked | One synthetic positive scenario for most rules |
| Seven metrics (RAR, CGR, DTCR, ERR, TRR, PE, CA) | Implemented | Reported as unavailable, with a reason, when inputs are missing |
| Retry multiplication from observed spans | Implemented | Needs `operation_id`, `execution_attempt` or sibling HTTP spans. Does not infer retries from similarity |
| Delegation repetition and ping-pong | Implemented | Needs a task fingerprint to be confirmed; progress telemetry raises confidence |
| Repeated retrieval qualified by corpus, freshness and results | Implemented | Needs result fingerprints; `corpus_fingerprint` and `freshness_windows` are optional |
| Context replay | Implemented | Needs prompt segment fingerprints with kinds and token counts |
| Provisional vs confirmed findings | Implemented | Same rule offline and live |
| Insufficient-evidence results and rule coverage | Implemented | A rule is reported as "could not check" when the trace could not have shown the pattern, and as "did not come up" when it could have |
| Pricing catalog, history, cached and cache-write rates | Implemented | Illustrative rates only ship with the project |
| Semantic or content-aware similarity | **Not implemented** | Deliberately left out of the first release |
| Cross-trace duplicate detection (the same work repeated in different runs) | **Not implemented** | Analysis is per trace |
| Detection of waste that needs knowledge of external side effects | **Not possible** from telemetry | See each rule's false-positive notes |

## Known detection gaps

- **Exact duplicates only for processing.** AEI-011 matches identical consumed source sets with identical instructions. Overlapping but different sets are not flagged.
- **Conservative savings.** AEI-004 counts only duplicates inside one prompt as avoidable. Replay across calls is an estimate. Real waste is probably larger.
- **Needs fingerprints.** With no prompt segments, no task fingerprints and no result hashes, most rules can only say "insufficient evidence". That is intended, and it is also a real adoption cost.
- **Thresholds are defaults, not truths.** Only AEI-003 has been checked on labeled real runs ([real traces](real-traces.md)). The others were chosen for the synthetic suite and common sense.
- **`claude-code` shares are estimates.** They weigh input tokens by Anthropic's list prices of 2026-12-20, leave out output and discounts, and skip models that are not in the list. Sessions over 1 GB are left out, and so are the subagent files that very old versions kept beside a session. It has been run on one real Windows computer; `--project` was tested on Windows only with simulated paths.
- **Cache rebuilds are a cost, not proof of a mistake.** AEI-013 reports that a cached conversation was processed again. It adds nothing to avoidable tokens, since they would have been sent anyway at a lower price. The cause is named only when the gap is longer than a cache lifetime recorded in the trace.
- **Tools that change something and reply "ok".** The same call made twice in a row with nothing in between is reported. For a tool where repeating is the point (press a key, scroll), that is a false alarm: list it in `ignore_tools`. It did not happen in the public sessions checked so far.
- **Progress is defined narrowly.** Only state changes, completion, novel tool results and validation count. A workflow that makes real progress purely through LLM text, with no state or tool signal, will look stalled when state telemetry exists and unobservable when it does not.
- **One retry layer per attempt chain.** Attempts must be siblings or share an operation id. A retry implemented as a child of the previous attempt (a chain) is counted as nesting, not as a retry layer.
- **Timestamps.** Ordering uses timestamps with event order as a tie-break. Clock skew across machines can reorder events.

## Input support

| Format | Status | Verified against |
|---|---|---|
| Canonical JSON / JSONL | Implemented | tests |
| OTLP/JSON with OpenTelemetry GenAI conventions | Implemented | a fixture modeled on the published conventions, not a live exporter |
| OpenInference attributes over OTLP/JSON | Implemented | exports captured from LangGraph 1.3.5 and openai-agents 0.28.0 with a scripted local model |
| OpenAI Agents SDK trace export | Implemented | openai-agents 0.28.0. Live, with a Claude model through LiteLLM: `generation` spans, handoffs and errors (`tests/fixtures/openai_agents_live`). With a scripted local model: `generation` and `response` spans (`tests/fixtures/captured`). No run against OpenAI's own API has been captured. Response spans carry no model name, so they cannot be priced unless the trace processor adds it |
| Claude Code sessions | Implemented | 11 sanitized real sessions (versions 2.1.150 to 2.1.301), 4,427 other public sessions and 91 private ones. The format is not a documented interface. Requests that Claude Code leaves out of the transcript cannot be counted, see [real traces](real-traces.md). About versions 2.1.9 to 2.1.56 rarely recorded the final output count, so it is reported as unknown. Retried API requests appear only if the version logged them |
| Python SDK emitter | Implemented | tests |
| JavaScript emitter | Implemented | tests that run Node and check fingerprint parity with Python for ASCII input |
| OTLP over protobuf | **Not supported** | requests get HTTP 415 with instructions |
| OTLP over gRPC | **Not supported** | |
| LangGraph | Through OpenInference | no adapter of its own; see `integrations/langgraph/` |
| CrewAI | **Planned** | no adapter shipped |
| AutoGen | **Planned** | no adapter shipped |
| TypeScript typings for the emitter | Not provided | the emitter is plain JavaScript |

For the OpenAI Agents SDK, reports show a span's `error.message` as the error type when it is at most 80 characters. The SDK writes generic categories there, but a custom span can hold any text. See [privacy.md](privacy.md#when-raw-content-is-involved).

The GenAI semantic conventions are still marked *Development* upstream and attribute names have moved before. The adapter accepts several spellings (for example both `gen_ai.usage.cache_creation.input_tokens` and `gen_ai.usage.cache_write.input_tokens`), but a future change upstream may need an adapter update.

## Live monitoring

Implemented: incremental graphs, provisional alerts, finalization, idle timeout, retention and size limits, OTLP/JSON over HTTP on loopback.

Limits: in-memory only; one process; evaluation re-runs the rules over a whole trace every few events, which is fine for traces of thousands of events and not designed for hundreds of thousands in one trace; no authentication on the receiver (hence loopback by default); no persistence across restarts. Latency figures are in-process and exclude exporter and network time. A dashboard that updates live is not provided: the dashboard is a static file built from traces or reports.

## Platforms and versions

Developed on Windows. The full suite (about 470 tests), ruff and strict mypy pass in continuous integration (`.github/workflows/ci.yml`) on Ubuntu and Windows with Python 3.10 to 3.14 (3.13 and 3.14 are new there and have so far been run on Linux only). The JavaScript emitter was tested with Node 20 in continuous integration and Node 24 locally. macOS has not been run.

## Research limits

The standards were read from their official pages on 2026-11-09, but not every page was reachable, and some facts are unverified. See [research](research/README.md) for exactly which.

## Not measured

Memory use, behaviour at scale (millions of spans), accuracy of any rule except AEI-003 on labeled real traces (AEI-006, AEI-012 and AEI-013 were only [reviewed on unlabeled sessions](real-traces.md#claude-code-sessions)), cross-framework interoperability beyond the fixtures above.
