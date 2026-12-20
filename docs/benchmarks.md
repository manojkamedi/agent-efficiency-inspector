# Benchmarks

Read this page before quoting any number from it.

> The 25 scenarios were written **together with the rules** by the same author, to exercise them. Perfect scores here show that the code does what its author intended and that nothing has regressed. They are **not** evidence of accuracy on real production traces, which are messier, larger and instrumented unevenly. Treat the targets below as goals, not achievements. Nothing here is a claim about real-world savings. For a measurement on real, labeled runs, see [real traces](real-traces.md).

## Reproduce

```bash
python -m benchmarks.generate_traces      # traces + ground truth (deterministic, byte-identical on rerun)
python -m benchmarks.run_benchmarks       # writes benchmarks/results/benchmark_results.{json,md}
python -m benchmarks.run_benchmarks --check   # exit 1 if a stated target is missed
```

Tests assert that the committed traces, ground truth and results are exactly what the generators produce, so they cannot go stale silently.

## Scenarios

Each has a trace in `benchmarks/synthetic_traces/` and ground truth in `benchmarks/ground_truth/`. Ground truth lists the exact expected findings (rule and span ids), exact token totals, and exact cost.

| # | Scenario | Expected |
|---|---|---|
| 1 | normal_success | nothing |
| 2 | legit_transient_retry | nothing (one timeout, then success) |
| 3 | identical_tool_failure | AEI-003 |
| 4 | recursive_agent | AEI-002 |
| 5 | multi_agent_delegation_loop | AEI-006 (ping-pong) |
| 6 | repeated_document_retrieval | AEI-003 |
| 7 | repeated_summarization | AEI-011 |
| 8 | context_inflation | AEI-004 (cross-call replay) |
| 9 | retry_multiplication | AEI-007 (3 x 3 x 3 = 27 attempts) |
| 10 | structured_output_retry | AEI-008 |
| 11 | missing_termination | AEI-010, AEI-003 (its one repeated search) |
| 12 | long_running_progress | nothing (growing context, but real progress each step) |
| 13 | **multi_agent_research_loop** | AEI-006 x2, AEI-003, AEI-004, AEI-011 (the primary scenario) |
| 14 | multi_agent_research_optimized | nothing (the fixed workflow, completes) |
| 15 | repeated_search_corpus_changed | nothing (identical queries, corpus re-indexed) |
| 16 | blind_retry | AEI-001 |
| 17 | self_correction_cycling | AEI-005 |
| 18 | unproductive_planning | AEI-009 |
| 19 | hidden_sdk_retries | AEI-012 |
| 20 | incomplete_trace_loop | AEI-003, must be **provisional** |
| 21 | missing_usage_loop | AEI-003 with unknown tokens and cost |
| 22 | context_inflation_no_segments | AEI-004 **insufficient evidence** |
| 23 | repeated_document_retrieval_optimized | nothing (pair with #6) |
| 24 | cache_rebuild_after_pause | AEI-013 |
| 25 | cache_kept_across_short_pauses | nothing |

Every rule has at least one positive scenario. AEI-001, 002, 005, 007, 008, 009, 010 and 012 have exactly one. A single scenario per rule is thin; the unit tests add positive, negative, insufficient-evidence and threshold cases for each rule, but they are small hand-built traces too.

## How scoring works

- **Detection.** Each expected finding is matched to a reported finding of the same rule whose spans overlap at least half of the expected spans. Matched is a true positive, an unmatched expectation a false negative, an unmatched reported finding a false positive (unless the scenario tolerates that rule). Precision, recall and F1 are over findings. Insufficient-evidence results are scored separately, not as detections.
- **False-positive rate.** Over (scenario, rule) pairs where the rule was not expected: the share in which the rule fired anyway.
- **Span level.** For matched findings, precision and recall of the reported span set against the ground-truth span set.
- **Token and cost accuracy.** Analyzer totals compared with ground truth computed in `benchmarks/common.py` by plain arithmetic, independent of the analyzer. Accuracy is one minus the mean absolute relative error over input, output, cached and request counts.
- **Avoidable estimate.** Compared with a ground truth derived from the primary scenario's structure. It encodes the same modeled baseline the analyzer documents, so agreement shows the arithmetic is right, not that the baseline is right.
- **Live latency.** Every scenario is replayed through `LiveMonitor` in timestamp order. Latency is the time from ingesting the newest evidence span to emitting the alert, in-process. Exporter and network delay are not included. The monitor re-evaluates every 5 events by default; "event lag" shows how many events passed between the last evidence span and the alert.
- **Overhead.** Wall time to ingest (validate, normalize) and analyze synthetic single traces of 500, 2,000 and 5,000 events, one thread.
- **Cost per successful task.** `compare` reports cost divided by successful tasks. A run with no success has no cost-per-success, and says so.

## Results (this repository, Python 3.11, one machine)

The authoritative numbers are in `benchmarks/results/benchmark_results.json`. At the time of writing:

| Measure | Target | Measured |
|---|---|---|
| Precision | 0.95 | 1.00 (20 true positives, 0 false positives) |
| Recall | 0.90 | 1.00 (0 false negatives) |
| False-positive rate | n/a | 0 of 257 negative (scenario, rule) pairs |
| Token accounting accuracy | 0.99 | 1.00 (92 of 92 values exact) |
| Cost | n/a | exact in 21 of 21 scenarios with known usage |
| Live alert latency p95 | under 2 s | about 0.5 ms in-process |
| Incomplete trace stays provisional | n/a | 1 of 1 |

Overhead, ingestion plus analysis: about 23,000 events per second on the development machine for traces up to 5,000 events. Analysis alone scaled roughly linearly in profiling up to 16,000 events. These are single-machine, single-run timings and will differ elsewhere.

### Primary scenario

Four delegation cycles, 16 LLM requests, 113,200 input tokens (4,200 cached), 3,800 output tokens. The analyzer reports 3 repeated delegation cycles to each child agent, 3 duplicated retrievals, 3 repeated summarizations, 78,300 replayed input tokens, and an estimated 58,440 avoidable tokens (50% of observed). Against the illustrative rate card that is USD 0.192756 actual and USD 0.083236 avoidable. The baseline is "one cycle, cycles 2 to 4 removed, plus duplicate documents inside orchestrator prompts".

### Optimized versus unoptimized

| Pair | Requests | Tokens | Cost | Successful tasks |
|---|---|---|---|---|
| research loop vs optimized | 16 to 4 | 117,000 to 13,050 | 0.192756 to 0.017364 | 0 of 1 to 1 of 1 |
| repeated retrieval vs optimized | 5 to 2 | 6,300 to 2,670 | 0.001548 to 0.000696 | 1 of 1 to 1 of 1 |

The first baseline never completed the task, so it has no cost per successful task. These are synthetic workloads. They demonstrate the comparison, not a saving anyone should expect.

## What a stronger evaluation needs

Human-labelled real traces for the other eleven rules (only AEI-003 has been measured on some, see [real traces](real-traces.md)), from several frameworks; scenarios written by someone other than the rule author; many more positives per rule and many more legitimate-looking negatives; measurement of exporter-to-alert latency on a real OTLP pipeline; memory measurements. These are listed in [limitations](limitations.md).
