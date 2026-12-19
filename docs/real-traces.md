# Accuracy on real traces

Measured on 2026-12-19. The [synthetic benchmark](benchmarks.md) shows that the code does what its author meant. This page is about agents and labels that the author did not write.

## Runs that people labeled

[RedundancyBench](https://arxiv.org/abs/2605.29893) (MIT) holds real customer-service agent runs in which people marked each redundant step. A prediction here is a tool call that a finding lists as avoidable, together with its result.

```bash
git clone https://github.com/hu-my/RedundancyBench              # first release
git clone https://github.com/LiangZhu419/RedundancyBench revised  # revised labels
python -m benchmarks.labeled RedundancyBench
python -m benchmarks.labeled revised
```

| Labels | Setting of AEI-003 | Precision | Recall | F1 | Right / wrong / missed |
|---|---|---|---|---|---|
| First release (commit `2cfe733`), 196 runs | `min_repeats: 2`, the default | 0.844 | 0.165 | 0.275 | 228 / 42 / 1,158 |
| | `min_repeats: 3` | 0.862 | 0.036 | 0.069 | 50 / 8 / 1,336 |
| Revised (commit `1a6e97f`), 189 runs | `min_repeats: 2`, the default | 1.000 | 0.192 | 0.322 | 252 / 0 / 1,062 |
| | `min_repeats: 3` | 1.000 | 0.038 | 0.073 | 50 / 0 / 1,264 |

What it finds, by kind of redundancy in the revised labels:

| Kind | Found |
|---|---|
| Duplicated | 252 of 406 |
| Abnormal | 0 of 176 |
| Exploratory | 0 of 504 |
| Incorrect | 0 of 228 |

### Read this with care

- **The default was changed because of this data.** It used to be `min_repeats: 3`. To check the choice on other runs, it was also scored on the 1,731 runs of the revised release that models labeled: 106 right and 6 wrong with 2, against 24 right and none wrong with 3. Those labels are a consensus of models, not of people.
- **The two label sets mostly cover the same runs**, so they are not two independent tests.
- **Only AEI-003 is tested.** The runs have one agent and no retries, subagents or planning spans, so this says nothing about the other eleven rules.
- The authors drafted the first labels with a heuristic before people refined them. Exact repeats are easy for a heuristic, which may favor this tool.
- The counts are over all steps (micro average) and come from this repository's scorer, not the benchmark's `evaluate.py`. The paper averages over domains, so its numbers are not directly comparable.

## Claude Code sessions

The adapter was run on the 11 sanitized real sessions in [claude-code-sessions](https://github.com/frederick-douglas-pearce/claude-code-sessions) (commit `3650591`, Claude Code 2.1.150 to 2.1.301): 298 model calls and 352 tool calls. These sessions have no labels.

- **Findings:** one. A single model call hid five failed API requests (AEI-012).
- **False alarms:** none. The 13 groups of calls that were repeated with the same arguments were reviewed by their status, their results and what happened in between. All but two have a clear reason: a file had changed, or the first try was declined, failed or has no recorded result.
- **Missed waste:** possibly the other two. One task was marked as completed twice, and one edit was applied twice with other changes in between. Neither is reported. The sessions are mostly short and clean, so this is weak evidence.
- **Tokens:** a transcript repeats the usage of a reply on every line it takes up. Adding up the lines gives between 1.0 and 2.5 times the input tokens that the adapter counts. In `hook-trace-denial-and-stop-ladder` that sum (993,889) is larger than what Claude Code itself recorded for the session.
- **Not in the transcript:** in all seven sessions that end with Claude Code's own totals, these are higher than the adapter's. The transcript seems to leave out some requests, for example for titles. Treat the token count of a session as a lower bound.

## Framework exports

`tests/fixtures/captured` holds exports of the OpenAI Agents SDK and of LangGraph, with a local scripted model that asks for the same thing three times. They exposed two problems that the hand-written fixtures had hidden: the loop in LangGraph was missed, and the Responses API spans carry no model name.
