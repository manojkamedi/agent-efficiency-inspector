# Changelog

## 0.1.0

First release. Everything below is implemented and tested; see [docs/limitations.md](docs/limitations.md) for what is not.

- Canonical event model with JSON Schemas (event, finding, report, config), validation, schema versioning, duplicate and timestamp handling, and a fast validation path proven sound by a fuzz test.
- Adapters: canonical JSON and JSONL, OTLP/JSON (OpenTelemetry GenAI and OpenInference attributes), OpenAI Agents SDK export. Python SDK and JavaScript emitter for custom agents.
- The OpenAI Agents SDK adapter is tested on three live captures (a Claude model through LiteLLM). Reports list failed spans and say when a run ended on an error. A tool that is retried and fails the same way gets retry-limit advice, not caching advice.
- Claude Code session transcripts, including subagents and the API retries they record.
- Accuracy measured on RedundancyBench, real agent runs with labels from people (`docs/real-traces.md`). AEI-003 now reports one exact repeat instead of two, because that found over four times as much at nearly the same precision. A single repeat is never of high severity, and failures still need three. Set `min_repeats: 3` for the old behavior.
- Fixed: a LangGraph tool loop was missed, because the exported result holds an id that changes with every call.
- Fixed: a model call was counted as avoidable although it had also asked for something new.
- Fixed: JSONL records that contain certain Unicode line separators were split and dropped.
- Twelve deterministic rules AEI-001 to AEI-012 with configurable thresholds, readable confidence factors, insufficient-evidence results, provisional and confirmed status, and code-level remediation.
- Seven metrics (RAR, CGR, DTCR, ERR, TRR, PE, CA) that report "unavailable" instead of guessing.
- Provider-aware token accounting (cached tokens as subsets, no double counting, unknown is never zero), a dated pricing catalog, avoidable tokens and cost as a union across findings.
- CLI: `analyze`, `compare`, `rules`, `config`, `validate`, `dashboard`, `monitor`, `schema`.
- Reports: text, JSON, Markdown, self-contained HTML, SARIF 2.1.0, GitHub annotations, multi-trace dashboard. Within a run, per-trace files never overwrite each other.
- Live monitoring: incremental graphs, provisional alerts, finalization, idle timeout, retention limits, loopback OTLP/HTTP receiver that refuses browser requests and bounds decompressed size and gzip members.
- Names and ids from a trace cannot drive the terminal or forge GitHub Actions commands in reports, live alerts, logs or `validate` output.
- Secrets are redacted from error types as well as error messages, in more formats: quoted and prefixed assignments, basic credentials and passwords in connection strings. Custom `redact_patterns` apply too.
- Reusable `skill/SKILL.md` for coding agents.
- 23-scenario synthetic benchmark with ground truth and an independent token and cost calculation; about 400 tests.
