# Benchmark results

Tool 0.1.0, Python 3.13.18, 25 synthetic scenarios.
These are synthetic, self-authored scenarios. They guard against regressions; they are not evidence of real-world accuracy.

## Targets (goals, not claims)

| Measure | Target | Measured | Met |
|---|---|---|---|
| precision | 0.95 | 1.0 | yes |
| recall | 0.9 | 1.0 | yes |
| token_accounting_accuracy | 0.99 | 1.0 | yes |
| live_latency_p95_seconds | 2.0 | 0.0006 | yes |

## Detection

- Expected findings: 22; true positives 22, false positives 0, false negatives 0
- Precision 1.0, recall 1.0, F1 1.0
- False-positive rate 0.0 (0 false-positive (scenario, rule) pairs out of 304 negative pairs)
- Span-level mean precision 1.0, mean recall 1.0
- Insufficient-evidence results: {'expected': 1, 'reported_as_expected': 1, 'unexpected_insufficient_findings': 0}
- Rules without a positive scenario: none

| Rule | TP | FP | FN |
|---|---|---|---|
| AEI-001 | 1 | 0 | 0 |
| AEI-002 | 1 | 0 | 0 |
| AEI-003 | 6 | 0 | 0 |
| AEI-004 | 2 | 0 | 0 |
| AEI-005 | 1 | 0 | 0 |
| AEI-006 | 3 | 0 | 0 |
| AEI-007 | 1 | 0 | 0 |
| AEI-008 | 1 | 0 | 0 |
| AEI-009 | 1 | 0 | 0 |
| AEI-010 | 1 | 0 | 0 |
| AEI-011 | 2 | 0 | 0 |
| AEI-012 | 1 | 0 | 0 |
| AEI-013 | 1 | 0 | 0 |

## Token and cost accounting

- Token accounting accuracy 1.0 (100/100 values exact)
- Cost exact in 23/23 scenarios, max absolute error 0.0
- Unknown-usage scenarios flagged correctly: 2/2
- Primary scenario avoidable estimate: reported {'input_tokens': 56400, 'output_tokens': 2040, 'cost': 0.08323626745008371} vs truth {'input_tokens': 56400, 'output_tokens': 2040, 'cost': 0.08323627} (tokens match: True)
  - Baseline: single cycle: cycles 2..4 of research and summarization removed, plus duplicate documents inside orchestrator prompts

## Live monitoring

- Alerts for 22 expected findings; latency ms p50 0.257, p95 0.59, max 0.661
- Event lag after the last evidence span: median 0.0, max 0 event(s)
- Incomplete traces kept provisional: 1/1
- Latency is processing time from ingesting the newest evidence span to emitting the alert, replayed in-process. Network and exporter delay are not included.

## Analyzer overhead

| Events | Analyze (s) | ms per 1k events | Events/s end to end |
|---|---|---|---|
| 501 | 0.0058 | 11.65 | 23854 |
| 2001 | 0.0306 | 15.28 | 20756 |
| 5001 | 0.0755 | 15.09 | 20826 |

## Optimized vs unoptimized

### multi_agent_research_loop vs multi_agent_research_optimized

- LLM requests 16 to 4; total tokens 117,000 to 13,050
- Cost 0.192756 to 0.017364 USD; cost amplification 11.101
- Successful tasks: baseline 0/1, optimized 1/1; cost per successful task: baseline None, optimized 0.017364
- Findings resolved: AEI-003, AEI-004, AEI-006, AEI-011

### repeated_document_retrieval vs repeated_document_retrieval_optimized

- LLM requests 5 to 2; total tokens 6,300 to 2,670
- Cost 0.001548 to 0.000696 USD; cost amplification 2.224
- Successful tasks: baseline 1/1, optimized 1/1; cost per successful task: baseline 0.001548, optimized 0.000696
- Findings resolved: AEI-003

## Limitations

- Scenarios were authored together with the rules; this measures regressions and consistency, not accuracy on real traces.
- Ground truth for avoidable spend encodes the documented modeled baseline, not a measured optimized run.
- Latency is in-process replay; it excludes exporter and network delay.
- Precision and recall are per expected finding over 25 small scenarios; confidence intervals would be wide.
