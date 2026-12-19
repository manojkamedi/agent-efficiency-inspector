# Example session

What a good run of this skill looks like. The numbers come from the repository's synthetic primary scenario and illustrative prices.

**User:** My research workflow got expensive. The trace is at `traces/run-0412.json`. What's going on?

**Agent runs** (it does not open the trace):

```bash
agent-efficiency-inspector --version
agent-efficiency-inspector validate traces/run-0412.json
agent-efficiency-inspector analyze traces/run-0412.json --pricing rates.yaml
```

`validate` reports `canonical, 41 event(s), 0 invalid`, so the format is fine.

**Agent reports**, quoting the tool:

> The analyzer found five inefficiencies in trace `trace-research-loop-001`, none of them low confidence.
>
> - **AEI-006, high, confidence 0.90.** The orchestrator delegated the same task to the research agent four times, and the same task to the summarizer four times. Three of three repeats in each case produced no meaningful state transition. Responsible component: the orchestrator's delegation loop.
> - **AEI-003, medium, confidence 0.99.** `search_docs` was called four times with identical arguments and returned the same result and the same corpus fingerprint each time. This is a repeat, not a refresh: the corpus fingerprint did not change.
> - **AEI-011, medium.** The same five documents were summarized four times with identical instructions.
> - **AEI-004, medium.** The orchestrator's prompts carry the same documents more than once: 78,300 of 92,000 input tokens (85%) are replayed content, and input grew 31.9x from the first to the last call.
>
> Observed: 16 LLM requests, 113,200 input tokens (4,200 cached), 3,800 output tokens, USD 0.192756 at your rates.
> Estimated avoidable: 58,440 tokens (50% of observed), USD 0.083236. That is **an estimate against a modeled baseline** (one cycle, cycles 2 to 4 removed, plus duplicate documents inside orchestrator prompts). It is not a measured saving.

**User:** Why does the orchestrator keep going?

**Agent** looks at the finding's root cause (it does not guess): the orchestration layer judges each result incomplete and delegates again with the same task and no new requirement, and nothing records what each child already returned. It then reads the user's orchestrator code and proposes the tool's remediation adapted to it: record each `(agent, task hash)` and its result, refuse an identical re-delegation unless the requirement changed, and reuse the stored result.

**Agent finishes** by telling the user how to confirm: run the workflow again, save the trace, and run

```bash
agent-efficiency-inspector compare traces/run-0412.json traces/run-0413.json --pricing rates.yaml
```

so the improvement is measured rather than estimated.

## Counter-example (what not to do)

> "I read the trace and it looks like the orchestrator retried about 5 times, probably wasting around 60% of tokens."

That is a guess from reading the file. The tool exists so the answer is exact, repeatable and labelled as observed or estimated.
