# Contributing

Thanks for helping. This project's value is that its findings can be trusted, so the bar for changes is evidence: a test, a trace, or a measurement.

## Set up

```bash
git clone <your fork>
cd manoj-agent-efficiency-inspector
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest
```

Node 18 or newer is optional; the JavaScript emitter tests are skipped without it.

## Before you open a pull request

```bash
python -m pytest                                  # all tests
python -m benchmarks.run_benchmarks --check       # regression floors on the synthetic suite
python scripts/gen_rule_docs.py --check           # rule docs match the rule metadata
ruff check . && mypy                              # style and types
```

If you change a rule, a scenario or the report, regenerate and commit what changed:

```bash
python scripts/gen_rule_docs.py
python -m benchmarks.generate_traces && python -m benchmarks.run_benchmarks
python -m manoj_agent_efficiency_inspector schema --out schemas
```

Tests fail if the committed traces, ground truth, benchmark results, schemas or rule docs are stale.

## Adding a detection rule

1. Subclass `Rule` in `src/manoj_agent_efficiency_inspector/detectors/`. Fill in every metadata field: description, detection logic, required telemetry, severity, `defaults` (every threshold), confidence model, false-positive notes, remediation summary.
2. Implement `detect` and `remediate`. Use `ConfidenceBuilder` so the factors are visible. Emit an insufficient-evidence finding when a suspicious signal exists but telemetry is missing; do not guess.
3. Mark avoidable spans conservatively and state the baseline.
4. Register it in `detectors/registry.py`.
5. Tests: a positive case, a negative case that looks similar but is legitimate, an insufficient-evidence case if applicable, and a threshold override (see `tests/unit/test_rules.py`).
6. Add a benchmark scenario with ground truth, and a regression test if the rule has a known legitimate look-alike.

A rule that cannot say why it fired, or that fires on legitimate retries, will not be merged.

## Adding an adapter

Subclass `Adapter`, register it before the canonical adapter, and add a fixture. Do not claim support for a framework in the docs unless the adapter is merged and tested. Prefer a trace captured from a real run as the fixture, and say in the adapter docstring how the fixture was made. Adapters must never put raw prompt or tool content into attributes.

## Style

- Python 3.10 compatible, type annotated, standard library first. A new dependency needs a justification in the pull request.
- Keep modules small and rules independent.
- Prose: plain and direct, no filler. Describe what is verified separately from what is assumed.
- Never silently convert unknown to zero.

## Reporting a wrong finding

Open an issue with a trace excerpt reduced to fingerprints (the tool does not need content), the rule id, and what you expected. False positives on legitimate behaviour are the most valuable reports; they become regression tests.

## Conduct and security

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) and [SECURITY.md](SECURITY.md).
