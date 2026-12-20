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
- **Only AEI-003 is tested.** The runs have one agent and no retries, subagents or planning spans, so this says nothing about the other twelve rules.
- The authors drafted the first labels with a heuristic before people refined them. Exact repeats are easy for a heuristic, which may favor this tool.
- **Another tool scores about the same.** [Clew](https://github.com/JEONSEWON/Clew-by-Custos/blob/main/docs/REDUNDANCY_BENCH.md) reports precision 0.826, recall 0.157 and F1 0.264 on the same 196 runs of the first release, against 0.844, 0.165 and 0.275 here. It fixed its settings before it saw the data; this project changed a default because of it. The difference is too small to call this tool more accurate.
- The counts are over all steps (micro average) and come from this repository's scorer, not the benchmark's `evaluate.py`. The paper averages over domains, so its numbers are not directly comparable.

## Claude Code sessions

The adapter was run on the 11 sanitized real sessions in [claude-code-sessions](https://github.com/frederick-douglas-pearce/claude-code-sessions) (commit `3650591`, Claude Code 2.1.150 to 2.1.301): 298 model calls and 352 tool calls. These sessions have no labels.

- **Findings:** one. A single model call hid five failed API requests (AEI-012).
- **False alarms:** none. The 13 groups of calls that were repeated with the same arguments were reviewed by their status, their results and what happened in between. All but two have a clear reason: a file had changed, or the first try was declined, failed or has no recorded result.
- **Missed waste:** possibly the other two. One task was marked as completed twice, and one edit was applied twice with other changes in between. Neither is reported. The sessions are mostly short and clean, so this is weak evidence.
- **Tokens:** a transcript repeats the usage of a reply on every line it takes up. Adding up the lines gives between 1.0 and 2.5 times the input tokens that the adapter counts. In `hook-trace-denial-and-stop-ladder` that sum (993,889) is larger than what Claude Code itself recorded for the session.
- **Not in the transcript:** in all seven sessions that end with Claude Code's own totals, these are higher than the adapter's. The transcript seems to leave out some requests, for example for titles. Treat the token count of a session as a lower bound.

### More public sessions

On 2026-12-20 the tool was run on 4,427 sessions with at least five tool calls from four openly licensed repositories: 68,234 model calls and 105,165 tool calls. They have no labels, so the findings were checked against the raw logs.

| Sessions | Number | Repeated calls (AEI-003) | Cache rebuilds (AEI-013) | Rebuild share of input cost |
|---|---|---|---|---|
| [rlibc-x](https://github.com/winksaville/rlibc-x) (`9f23538`), everyday work | 46 | 0 | 210 | about 25% |
| [erdos-ai](https://github.com/ryantuck/erdos-ai) (`8c15e5b`), mostly scripted | 4,127 | 151 | 23 | under 1% |
| [ssc-2026-ai-llm-demo](https://github.com/joshspeagle/ssc-2026-ai-llm-demo) (`cee1a71`) | 1 | 0 | 3 | about 16% |
| [coding-agents-myths](https://github.com/irinanazarova/coding-agents-myths) (`53dcc9f`), benchmark runs | 253 | 0 | 0 | 0% |

- **Repeated calls:** a script confirmed all 151 as exact repeats with an unchanged result, and about 20 were read in context. 106 of them are a second look just before an edit or a write, which many people would call normal. All come from one author's project.
- **Cache rebuilds:** for 234 of the 237 first flagged, the raw usage shows that the cached tokens had dropped. The other three could not be matched to a log file, and one that belonged to Claude Code itself is no longer reported.
- **False alarms fixed:** six "agent ping-pong" findings were about helpers that Claude Code starts for itself.
- **Cost shares** are estimates at Anthropic's list prices of 2026-12-20, for input only. A reply copied into a resumed session counts once.

### The maintainer's own sessions

Measured on 2026-12-20 on every session then on the maintainer's laptop. Only rounded totals are published. The logs are private, so nobody else can check these numbers.

| Measure | Value |
|---|---|
| Sessions | 91 |
| Model calls | 14,700 |
| Input tokens | 4,080,000,000 |
| Read from the cache | 98.4% |
| Sessions with a finding | 18 |
| Avoidable tokens | 196,000 |
| Cache rebuilds | 15, 10 of them after the cache had expired |
| Tokens cached again | 4,110,000 |
| Share of input cost due to rebuilds (estimate) | 2.7% |
| Share of input cost due to cached reads (estimate) | 60% |
| Sessions that ended on a usage limit | 4 |

| Rule | Findings | Sessions | Avoidable tokens |
|---|---|---|---|
| AEI-003 | 5 | 5 | 196,000 |
| AEI-012 | 1 | 1 | 0 |
| AEI-013 | 14 | 13 | 0 |

Repeated calls by tool: Bash 1, Edit 2, Read 2.

Rules that never had anything to check: AEI-001, AEI-004, AEI-005, AEI-008, AEI-009, AEI-010, AEI-011.

What the findings were worth, judged from facts about each one (time, size, what happened in between), not from the content:

- **Repeated calls (AEI-003):** two repeated reads were real but small waste. Two identical edits, each pair sent in one reply, cost no extra model call and were not worth reporting. One repeated command could not be judged.
- **Hidden retries (AEI-012):** Claude Code retried a failed API request nine times. True, but nothing the user could change.
- **Cache rebuilds (AEI-013):** ten of fifteen followed a break of more than an hour. The cause of the other five is unknown. Compared with the 25% above, 2.7% shows how much this depends on the way a person works.
- **A bug this exposed:** an earlier run reported 86 million avoidable tokens. Almost all came from two false "agent ping-pong" findings about agents that a workflow had started. That was fixed, with a test, before the table above was made.

**Read this with care.** These are one person's sessions, judged by the project itself. They show that the tool runs on real logs, and how little it found. They do not measure precision or recall, and they do not show that the rest was free of waste.

## Framework exports

`tests/fixtures/captured` holds exports of the OpenAI Agents SDK and of LangGraph, with a local scripted model that asks for the same thing three times. They exposed two problems that the hand-written fixtures had hidden: the loop in LangGraph was missed, and the Responses API spans carry no model name.
