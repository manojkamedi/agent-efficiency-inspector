# Anti-pattern catalog

13 deterministic rules. Each page lists what the rule needs, how it decides, how confident it is, when it can be wrong, and how to fix it.

| Rule | Anti-pattern | Detection approach | Severity |
|---|---|---|---|
| [AEI-001](AEI-001.md) | Blind retries | Repeated attempts with unchanged inputs and outcomes | medium |
| [AEI-002](AEI-002.md) | Recursive agent execution | Repeated parent-child execution patterns | high |
| [AEI-003](AEI-003.md) | Tool-call cycling | Repeated tool argument fingerprints | medium |
| [AEI-004](AEI-004.md) | Context replay | Repeated prompt segments across calls | medium |
| [AEI-005](AEI-005.md) | Self-correction cycling | Repeated correction attempts without improvement | medium |
| [AEI-006](AEI-006.md) | Multi-agent ping-pong | Repeated delegation between agents | high |
| [AEI-007](AEI-007.md) | Retry multiplication | Nested retry layers and underlying request counts | high |
| [AEI-008](AEI-008.md) | Structured-output retry loops | Repeated schema failures without meaningful correction | medium |
| [AEI-009](AEI-009.md) | Unproductive planning | Repeated planning without observable progress | medium |
| [AEI-010](AEI-010.md) | Missing termination | Execution continuing after completion signals | high |
| [AEI-011](AEI-011.md) | Tool-result amplification | Reprocessing unchanged large tool outputs | medium |
| [AEI-012](AEI-012.md) | Hidden SDK retries | Repeated transport attempts beneath application-level instrumentation | low |
| [AEI-013](AEI-013.md) | Cache rebuilds | Cached conversations processed again after the cache was lost | low |

Run `agent-efficiency-inspector rules list` for the same information, including current thresholds, in your terminal.
