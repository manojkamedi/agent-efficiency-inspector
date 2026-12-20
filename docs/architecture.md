# Architecture

One canonical event model, one detection engine, two ways to feed it.

```text
  trace files (JSON, JSONL, OTLP/JSON, OpenAI Agents export,        live OTLP/HTTP (JSON) spans
               Claude Code sessions)                                            |
                     |                                                          |
                     v                                                          v
             adapters/  (format -> canonical-shaped dicts)  <-----------  monitoring/server.py
                     |                                                          |
                     v                                                          v
             ingestion/pipeline.py  validate (JSON Schema) -> normalize -> de-duplicate
                     |                                                          |
                     |  normalization/: fingerprints, usage, error signatures,  |
                     |  timestamps, redaction. Raw content is hashed and dropped |
                     v                                                          v
        graph/ExecutionGraph (incremental: parents may arrive after children)
                     |
                     v
        detectors/ (12 rules)  <--  scoring/ (progress, replay, confidence, metrics)
                     |                accounting/ (token ledger, pricing, cost, avoidable union)
                     v
        analysis/Analyzer  ->  TraceAnalysis  ->  reporting/ (JSON, text, Markdown, HTML, SARIF, CI, dashboard)
                                    ^
                                    |
        monitoring/LiveMonitor: same Analyzer, provisional vs confirmed, alerts, finalization
```

## Modules

| Module | Responsibility |
|---|---|
| `schema/` | `CanonicalEvent`, `Finding` and the bundled JSON Schemas. `EventValidator` validates with a fast structural check first and the full schema on anything it does not clearly accept |
| `adapters/` | One class per source format. They return raw canonical-shaped dicts and never fingerprint or validate |
| `ingestion/` | File readers (JSON, JSONL, directories) and `EventPipeline`: validation, normalization, duplicate merge, per-trace bundling. Offline and live use the same pipeline |
| `normalization/` | Timestamps to UTC, deterministic fingerprints, provider-aware usage, error signatures, secret redaction |
| `graph/` | Hierarchy, orphans, completeness, delegation extraction, nested-retry reconstruction |
| `detectors/` | `Rule` base class and rules AEI-001 to AEI-012, plus a shared lazily computed `DetectionContext` |
| `scoring/` | Meaningful-transition tracker, prompt-segment replay statistics, confidence builder, the seven metrics |
| `accounting/` | Token ledger (leaf-most usage only), pricing catalog, cost calculation, avoidable-spend union |
| `analysis/` | `Analyzer` ties it together: run rules, attach remediation, price findings, score metrics, assemble data quality |
| `reporting/` | Report dict builder and every renderer. No renderer re-derives anything |
| `monitoring/` | `LiveMonitor`, alert sinks, local OTLP/HTTP receiver |
| `cli/`, `config/` | Commands; settings loading and validation |
| `sdk.py`, `testing/` | Emitter for custom Python agents; deterministic `TraceBuilder` for tests and benchmarks |

## Design decisions

**Canonical model first.** Detection reads only `CanonicalEvent`. Adding a framework means writing an adapter; no rule changes. Frameworks are never imports of the core.

**Fingerprints, not content.** The rules compare hashes, so they work without raw prompts and the data they handle is low-sensitivity by construction. Equivalence (same arguments in a different key order, same JSON with different whitespace) is handled once in the normalizer.

**Missing is not zero.** Every token field is nullable. `None` flows through to the report as "unknown" and downgrades confidence or yields an insufficient-evidence result. This is enforced in the ledger, the cost calculator and the metrics.

**Attempts are identified from telemetry, never guessed.** Retries are recognized from a shared `operation_id`, sibling `execution_attempt`, or sibling HTTP spans with one request fingerprint. Two LLM calls that merely look alike are separate operations. This is deliberately conservative; it trades some recall for fewer false positives.

**Leaf-most usage.** Instrumentations often put aggregate usage on agent spans and retry wrappers. The ledger counts a span's usage only if no usage-bearing span sits beneath it, so nothing is counted twice.

**Avoidable spend is a union, not a sum.** Each finding marks spans with an avoidable fraction. The report takes the maximum per span across findings, so a span implicated by three rules is counted once.

**Scope replay to an agent run.** Context grows inside one run. Separate invocations of the same agent do not share a window, so replay and growth are measured per run. (A bug found while building the benchmark: grouping by agent name flagged a summarizer that was simply re-invoked.)

**One engine for live and offline.** `LiveMonitor` calls the same `Analyzer` on an incrementally built graph. The only difference is the `final` flag that decides whether findings may be confirmed.

**Confirmed needs a complete trace.** `confirmed` requires a final analysis and a complete trace. Anything else is `provisional`. This is applied in offline mode too: a truncated file cannot yield a confirmed finding.

**Confidence is arithmetic you can read.** Each finding lists its base and every signed factor. There is no hidden model.

**Standards reused, gaps filled.** See [research](research/README.md) for what is reused from OpenTelemetry and OpenInference and what had to be defined independently (delegation identity, replay segments, progress, retry layers).

## Extending

- **New rule**: subclass `Rule` in `detectors/`, declare metadata and `defaults`, implement `detect` and `remediate`, add it to `registry.py`. Run `python scripts/gen_rule_docs.py` and add benchmark scenarios and unit tests.
- **New adapter**: subclass `Adapter` (`can_handle`, `to_raw_events`), register it in `adapters/__init__.py` ahead of the permissive canonical adapter, and add a fixture and tests.
- **New output format**: add a renderer that consumes the report dict from `build_report`.
