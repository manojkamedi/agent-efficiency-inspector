"""AEI-003 tool-call cycling and AEI-011 tool-result amplification."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ..schema.findings import AvoidableSpan, Evidence, Finding, Remediation
from ..schema.models import CanonicalEvent
from ..scoring.confidence import ConfidenceBuilder
from .base import COVERAGE_INSUFFICIENT, COVERAGE_NOT_APPLICABLE, Rule, RuleResult, has_purposes
from .context import DetectionContext
from .helpers import seconds_between, short


def _outcome(event: CanonicalEvent) -> tuple[str, str | None]:
    if event.is_failure:
        return ("error", event.error_signature or event.error_type)
    if event.tool_result_fingerprint:
        return ("result", event.tool_result_fingerprint)
    return ("unknown", None)


class ToolCallCycling(Rule):
    rule_id = "AEI-003"
    name = "Tool-call cycling"
    severity = "medium"
    description = (
        "The same tool is called again and again with equivalent arguments and gets the same outcome. "
        "A repeated search over a corpus that changed is not waste; a repeated search over unchanged "
        "content is."
    )
    detection_logic = (
        "Group tool and retrieval calls by (tool name, argument fingerprint). Walk each group in time order "
        "and count a call as a duplicate when its outcome (result fingerprint or error signature, together "
        "with the corpus fingerprint) was already seen. Calls farther apart than a configured freshness window "
        "start a new baseline. Flag the group when duplicates reach min_repeats - 1; repeated failures count only "
        "from min_failed_repeats identical failures, because one more try after an error is ordinary, and calls with no recorded outcome only from three. Calls that are retries of "
        "one operation (shared operation_id) belong to AEI-001 and are excluded."
    )
    required_telemetry = (
        "tool_name and tool_arguments_fingerprint",
        "tool_result_fingerprint or error_signature (without it, confidence drops)",
        "corpus_fingerprint (optional: proves the searched content did not change)",
    )
    defaults: dict[str, Any] = {
        "min_repeats": 2,
        "min_failed_repeats": 3,
        "ignore_tools": [],
        "freshness_windows": {},
        "attribute_llm_calls": True,
    }
    confidence_model = (
        "Base 0.50. Plus 0.25 when every duplicate returned an identical outcome, 0.10 when the corpus "
        "fingerprint is known and unchanged, 0.10 when every duplicate failed identically, 0.10 when no state "
        "transition occurred between first and last call, up to 0.15 for repeats beyond the minimum. Minus 0.10 "
        "when duplicate outcomes are unknown, 0.10 when state did change."
    )
    false_positive_notes = (
        "Polling a tool (job status, queue depth) legitimately repeats identical arguments. Add the tool to "
        "ignore_tools or set a freshness window.",
        "If results differ from call to call (changing corpus, live data), the group is recorded as legitimate, not flagged.",
        "Cached tool results that the framework replays will look like duplicates if instrumentation still emits a span.",
    )
    remediation_summary = "Memoize tool results per (tool, canonical arguments) within a task and tell the planner when a result is unchanged."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        ignored = set(cfg["ignore_tools"])
        retried = {
            e.span_id
            for tree in ctx.retries.trees
            for group in tree.groups
            if group.layer != "transport"
            for e in group.events
        }
        tools = [e for e in ctx.tool_calls if e.tool_name not in ignored and e.span_id not in retried]
        if not tools:
            result.coverage = COVERAGE_NOT_APPLICABLE
            result.note = "no tool or retrieval calls"
            return result
        grouped: dict[tuple[str | None, str], list[CanonicalEvent]] = defaultdict(list)
        without_fp: Counter[str | None] = Counter()
        for event in tools:
            if event.tool_arguments_fingerprint:
                grouped[(event.tool_name, event.tool_arguments_fingerprint)].append(event)
            else:
                without_fp[event.tool_name] += 1
        for tool_name, count in without_fp.items():
            if count >= max(3, cfg["min_repeats"]) and not any(k[0] == tool_name for k in grouped):
                members = [e for e in tools if e.tool_name == tool_name]
                result.findings.append(
                    self.insufficient(
                        ctx,
                        summary=f"'{tool_name}' was called {count} times but argument fingerprints are unavailable",
                        missing=["tool_arguments_fingerprint"],
                        span_ids=[e.span_id for e in members],
                        key=f"nofp:{tool_name}",
                        responsible=ctx.agent_of(members[0]),
                        attempt_count=count,
                    )
                )
        if not grouped:
            result.coverage = COVERAGE_INSUFFICIENT if result.findings else COVERAGE_NOT_APPLICABLE
            result.missing_telemetry = ["tool_arguments_fingerprint"]
            return result
        flagged: list[tuple[str | None, str, list[CanonicalEvent], list[tuple[CanonicalEvent, CanonicalEvent]]]] = []
        for (tool_name, args_fp), events in grouped.items():
            if len(events) < cfg["min_repeats"]:
                continue
            events = sorted(events, key=lambda e: (e.timestamp, e.seq))
            dups = self._duplicates(cfg, tool_name, events, result)
            if dups:
                flagged.append((tool_name, args_fp, events, dups))
        # One model call can repeat several earlier calls, so it is judged against all duplicates.
        duplicate_ids = {d.span_id for *_, dups in flagged for d, _ in dups}
        charged: set[str] = set()
        for tool_name, args_fp, events, dups in flagged:
            result.findings.append(self._evaluate(ctx, cfg, tool_name, args_fp, events, dups, duplicate_ids, charged))
        return result

    def _duplicates(
        self, cfg: dict[str, Any], tool_name: str | None, events: list[CanonicalEvent], result: RuleResult
    ) -> list[tuple[CanonicalEvent, CanonicalEvent]]:
        """Each duplicate with the occurrence before it, or nothing when the group is not flagged."""
        windows = cfg["freshness_windows"]
        seen: set[tuple[tuple[str, str | None], str | None]] = set()
        all_outcomes: set[tuple[tuple[str, str | None], str | None]] = set()
        kept: list[CanonicalEvent] = []
        dups: list[tuple[CanonicalEvent, CanonicalEvent]] = []  # (duplicate, previous occurrence)
        previous: CanonicalEvent | None = None
        for event in events:
            window = windows.get(tool_name or "")
            if window is not None and kept and seconds_between(kept[-1], event) > float(window):
                seen.clear()
            key = (_outcome(event), event.corpus_fingerprint)
            all_outcomes.add(key)
            if key in seen:
                dups.append((event, previous or kept[-1]))
            else:
                seen.add(key)
                kept.append(event)
            previous = event
        failures = sum(1 for d, _ in dups if d.is_failure)
        if failures < cfg["min_failed_repeats"] - 1:
            # One more try after a failure is ordinary, even when it fails the same way.
            dups = [(d, p) for d, p in dups if not d.is_failure]
        if sum(1 for d, _ in dups if _outcome(d)[0] == "unknown") < max(3, cfg["min_repeats"]) - 1:
            # A single repeat is only an exact repeat when both outcomes were recorded.
            dups = [(d, p) for d, p in dups if _outcome(d)[0] != "unknown"]
        if not dups or len(dups) < cfg["min_repeats"] - 1:
            if len(all_outcomes) == len(events):
                result.legitimate.append(
                    {
                        "rule_id": self.rule_id,
                        "span_ids": [e.span_id for e in events],
                        "operation": tool_name,
                        "attempts": len(events),
                        "reason": "same arguments but the result or corpus changed on every call",
                    }
                )
            return []
        return dups

    def _evaluate(
        self,
        ctx: DetectionContext,
        cfg: dict[str, Any],
        tool_name: str | None,
        args_fp: str,
        events: list[CanonicalEvent],
        dups: list[tuple[CanonicalEvent, CanonicalEvent]],
        duplicate_ids: set[str],
        charged: set[str],
    ) -> Finding:
        windows = cfg["freshness_windows"]
        duplicates = [d for d, _ in dups]
        unknown = [d for d in duplicates if _outcome(d)[0] == "unknown"]
        failed = [d for d in duplicates if d.is_failure]
        all_failed = len(failed) == len(duplicates)
        # Duplicates can alternate between outcomes already seen: timeout, bad argument, timeout, ...
        distinct_errors = len({_outcome(d) for d in failed})
        varied_errors = all_failed and distinct_errors > 1
        # They can also mix failures and results, or alternate between results.
        distinct_outcomes = len({_outcome(d) for d in duplicates})
        corpus_known = all(e.corpus_fingerprint for e in events)
        transitions = ctx.progress.count_between(events[0].end_or_start, events[-1].end_or_start)
        conf = ConfidenceBuilder(0.50)
        conf.add_if(not unknown, "identical_outcome", 0.25, "every duplicate repeated an outcome already seen" if distinct_outcomes > 1 else "every duplicate returned an identical outcome")
        conf.add_if(bool(unknown), "outcome_unknown", -0.10, "some duplicate outcomes carry no result fingerprint")
        conf.add_if(corpus_known, "corpus_unchanged", 0.10, "corpus fingerprint present and unchanged")
        conf.add_if(all_failed, "repeated_failure", 0.10, "every duplicate failed with an error already seen" if varied_errors else "every duplicate failed with the same signature")
        conf.add_if(ctx.progress.has_telemetry and transitions == 0, "no_progress", 0.10, "no state transition between first and last call")
        conf.add_if(ctx.progress.has_telemetry and transitions > 0, "progress_observed", -0.10, "state changed between calls")
        conf.add("repeats", min(0.15, 0.05 * (len(duplicates) - (cfg["min_repeats"] - 1))), "duplicates beyond the minimum")

        avoidable = [AvoidableSpan(d.span_id, 1.0, "all", "duplicate tool call with an already-seen outcome") for d in duplicates]
        if cfg["attribute_llm_calls"]:
            for dup, prev in dups:
                issuer = ctx.last_llm_call_between(ctx.agent_of(dup), prev.end_or_start, dup.timestamp)
                if issuer is None or issuer.span_id in charged:
                    continue
                # A model call that also asked for something new would have happened anyway. One
                # that repeated several calls is charged once, to the first finding that names it.
                if ctx.tool_calls_issued_by(issuer) <= duplicate_ids:
                    charged.add(issuer.span_id)
                    avoidable.append(AvoidableSpan(issuer.span_id, 1.0, "all", "LLM call that re-issued a duplicate tool call"))
        outcome_kind, outcome_fp = _outcome(duplicates[0])
        if varied_errors:
            outcome_text = f"{distinct_errors} different errors, each seen before"
        elif distinct_outcomes > 1:
            outcome_text = f"{distinct_outcomes} different outcomes, each seen before"
        elif outcome_kind == "error":
            outcome_text = f"same error: {duplicates[0].error_type or short(outcome_fp, 12)}"
        elif outcome_kind == "result":
            outcome_text = f"same result fingerprint {short(outcome_fp)}"
        else:
            outcome_text = "outcome fingerprint unavailable"
        evidence = [
            Evidence("repeats", f"'{tool_name}' called {len(events)} times with identical argument fingerprint {short(args_fp)}", [e.span_id for e in events]),
            Evidence(
                "outcome",
                f"{len(duplicates)} duplicate call(s) repeated an outcome already seen ({outcome_text})",
                [d.span_id for d in duplicates],
            ),
        ]
        if corpus_known:
            evidence.append(Evidence("corpus", "corpus fingerprint unchanged between each duplicate and the call it repeats"))
        if ctx.progress.has_telemetry:
            evidence.append(Evidence("progress", f"{transitions} meaningful state transition(s) between the first and last call"))
        sizes = [e.tool_result_tokens for e in events if e.tool_result_tokens]
        agent = ctx.agent_of(events[0])
        if all_failed:
            how = f"failed every time with one of {distinct_errors} errors already seen" if varied_errors else "failed the same way each time"
            summary = f"'{tool_name}' retried {len(duplicates)} time(s) with identical arguments and {how}"
            root_cause = (
                f"{agent or 'The caller'} keeps re-issuing '{tool_name}' with the same arguments after it fails, and "
                "nothing bounds the retries or tells the model the failure will not clear, so each attempt pays for "
                f"another model call and gets {'an error it has already seen' if varied_errors else 'the same error'}."
            )
        else:
            if distinct_outcomes > 1:
                how = "only outcomes already seen"
            elif outcome_kind == "unknown":
                how = "no recorded outcome to compare"
            else:
                how = "an unchanged outcome"
            summary = f"'{tool_name}' repeated {len(duplicates)} time(s) with identical arguments and {how}"
            root_cause = (
                f"{agent or 'The caller'} keeps invoking '{tool_name}' with the same arguments and nothing in the task state "
                "tells it the answer it already has is final, so each call re-does work whose result it already holds."
            )
        # One repeat is worth showing, but not worth failing a build that stops on high severity.
        severity_cfg = {"severity": "low", **cfg} if len(duplicates) == 1 else cfg
        return self.finding(
            ctx,
            severity_cfg,
            summary=summary,
            confidence=conf,
            span_ids=[e.span_id for e in events],
            attempt_count=len(events),
            evidence=evidence,
            root_cause=root_cause,
            responsible=f"{agent or 'unknown agent'}: calls to {tool_name}",
            avoidable=avoidable,
            metrics={
                "tool": tool_name,
                "occurrences": len(events),
                "duplicate_calls": len(duplicates),
                "repeated_outcome": "error" if all_failed else "mixed" if failed else "result",
                "duplicate_tool_call_ratio": round(len(duplicates) / len(events), 3),
                "result_tokens_per_call": sizes[0] if sizes else None,
                "freshness_window_seconds": windows.get(tool_name or ""),
            },
            baseline="Baseline: the first call with each distinct outcome runs once; duplicates and the LLM calls that re-issued them are avoidable.",
            key=f"{tool_name}:{args_fp}",
        )

    def remediate(self, finding: Finding) -> list[Remediation]:
        tool = finding.metrics.get("tool", "the tool")
        dups = finding.metrics.get("duplicate_calls", 0)
        if finding.metrics.get("repeated_outcome") == "error":
            return [
                Remediation(
                    title=f"Bound retries of '{tool}' and fail fast",
                    description=(
                        "Do not cache the failure: it may clear later. Retry inside the tool, with backoff and a small "
                        "limit, so a retry costs no model call. When the limit is reached, return a result that says "
                        "the lookup is unavailable and should not be tried again in this task, so the model moves on."
                    ),
                    example_code=(
                        "import time\n\n"
                        "def with_retries(fn, *, attempts=2, backoff_s=1.0):\n"
                        "    def run(**args):\n"
                        "        for attempt in range(attempts):\n"
                        "            try:\n"
                        "                return fn(**args)\n"
                        "            except TimeoutError as error:\n"
                        "                last = error\n"
                        "                time.sleep(backoff_s * 2**attempt)\n"
                        '        return {"error": str(last), "note": "Unavailable after retries. Do not call again in this task; tell the user."}\n'
                        "    return run\n"
                    ),
                    expected_impact=f"Removes {dups} repeated failing call(s) and the model calls that re-issued them.",
                    validation_steps=[
                        "Replay the task with the dependency down and confirm the model calls the tool once.",
                        "Confirm a transient failure still succeeds through the in-tool retry.",
                    ],
                )
            ]
        return [
            Remediation(
                title=f"Memoize '{tool}' results within a task",
                description=(
                    "Key a per-task cache on the tool name and canonical arguments. When the same call arrives again, "
                    "return the stored result and tell the model explicitly that nothing changed, so it stops looping."
                ),
                example_code=(
                    "import json\n\n"
                    "class ToolCache:\n"
                    "    def __init__(self):\n"
                    "        self._results = {}\n\n"
                    "    def run(self, name, args, fn):\n"
                    "        key = (name, json.dumps(args, sort_keys=True))\n"
                    "        if key in self._results:\n"
                    '            return {"result": self._results[key], "note": "Unchanged since your last identical call. Use it or change the query."}\n'
                    "        self._results[key] = fn(**args)\n"
                    '        return {"result": self._results[key]}\n'
                ),
                expected_impact=f"Removes {dups} duplicate call(s) and the model calls that re-issued them.",
                validation_steps=[
                    "Replay the task and confirm the tool runs once per distinct argument set.",
                    "If the data can legitimately change, add a TTL and set freshness_windows for this tool in the config.",
                ],
            )
        ]


class ToolResultAmplification(Rule):
    rule_id = "AEI-011"
    name = "Tool-result amplification"
    severity = "medium"
    description = (
        "The same unchanged tool output or document set is fed to an LLM again for the same processing "
        "(summarizing, extracting, classifying), paying to transform content that was already transformed."
    )
    detection_logic = (
        "Take LLM calls whose purpose is a processing step. Compute the set of source fingerprints each call "
        "consumed (consumed_fingerprints, plus document and tool_result prompt segments) and an instruction "
        "signature (system, instruction and user segments). Flag groups of calls with the same purpose, the same "
        "source set and the same instruction signature, once the source is at least min_source_tokens."
    )
    required_telemetry = (
        "purpose on LLM calls",
        "consumed_fingerprints, or prompt_segments of kind document / tool_result",
        "prompt_segments (optional: separates identical from merely similar instructions)",
    )
    defaults: dict[str, Any] = {
        "min_repeats": 2,
        "min_source_tokens": 200,
        "processing_purposes": ["summarize", "extract", "analyze", "classify", "transform", "rerank", "synthesize"],
        "source_kinds": ["document", "tool_result", "retrieved_context"],
    }
    confidence_model = (
        "Base 0.55. Plus 0.20 for an identical source set, 0.10 for an identical instruction signature, 0.10 when "
        "outputs are identical, 0.10 when no state transition occurred, up to 0.15 for repeats beyond the minimum. "
        "Minus 0.10 when the instruction signature is unknown."
    )
    false_positive_notes = (
        "The same source processed with different instructions (summarize for two audiences) is legitimate; the "
        "instruction signature separates these when prompt segments are available.",
        "Only exact source-set duplicates are detected. Overlapping but different sets are not flagged.",
    )
    remediation_summary = "Cache processed results by source fingerprint and instruction hash; reprocess only when the source changes."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        purposes = set(cfg["processing_purposes"])
        source_kinds = set(cfg["source_kinds"])
        calls = [c for c in ctx.llm_calls if c.purpose in purposes]
        if not calls:
            unseen = bool(ctx.llm_calls) and not has_purposes(ctx)
            return result.nothing_to_judge(
                "no LLM calls with a processing purpose (summarize, extract, ...)",
                missing="purpose on LLM calls" if unseen else None,
            )

        def consumed(call: CanonicalEvent) -> frozenset[str]:
            items = set(call.consumed_fingerprints or [])
            items.update(s.fingerprint for s in call.prompt_segments or [] if s.kind in source_kinds)
            return frozenset(items)

        def instructions(call: CanonicalEvent) -> tuple[str, ...] | None:
            if call.prompt_segments:
                sig = tuple(s.fingerprint for s in call.prompt_segments if s.kind in ("system", "instructions", "user"))
                return sig or None
            return (call.task_fingerprint,) if call.task_fingerprint else None

        def source_tokens(call: CanonicalEvent) -> int | None:
            segs = [s for s in call.prompt_segments or [] if s.kind in source_kinds]
            if segs and all(s.tokens is not None for s in segs):
                return sum(s.tokens or 0 for s in segs)
            return call.input_tokens

        with_sources = [c for c in calls if consumed(c)]
        if len(calls) >= cfg["min_repeats"] and not with_sources:
            result.coverage = COVERAGE_INSUFFICIENT
            result.missing_telemetry = ["consumed_fingerprints or prompt_segments of kind document/tool_result"]
            result.findings.append(
                self.insufficient(
                    ctx,
                    summary=f"{len(calls)} processing LLM calls found, but their source content is not fingerprinted",
                    missing=result.missing_telemetry,
                    span_ids=[c.span_id for c in calls],
                    key="no-sources",
                    attempt_count=len(calls),
                )
            )
            return result

        groups: dict[tuple[str, frozenset[str], tuple[str, ...] | None], list[CanonicalEvent]] = defaultdict(list)
        for call in with_sources:
            groups[(call.purpose or "", consumed(call), instructions(call))].append(call)
        for (purpose, sources, sig), members in groups.items():
            if len(members) < cfg["min_repeats"]:
                continue
            members.sort(key=lambda e: (e.timestamp, e.seq))
            size = source_tokens(members[0])
            if size is not None and size < cfg["min_source_tokens"]:
                continue
            repeats = members[1:]
            outputs = {m.output_fingerprint for m in members if m.output_fingerprint}
            transitions = ctx.progress.count_between(members[0].end_or_start, members[-1].end_or_start)
            conf = ConfidenceBuilder(0.55)
            conf.add("identical_sources", 0.20, f"all calls consumed the same {len(sources)} source fingerprint(s)")
            conf.add_if(sig is not None, "identical_instructions", 0.10, "instruction signature identical")
            conf.add_if(sig is None, "instructions_unknown", -0.10, "no instruction signature to compare")
            conf.add_if(len(outputs) == 1 and all(m.output_fingerprint for m in members), "identical_outputs", 0.10, "outputs identical")
            conf.add_if(ctx.progress.has_telemetry and transitions == 0, "no_progress", 0.10, "no state transition between runs")
            conf.add("repeats", min(0.15, 0.05 * (len(repeats) - (cfg["min_repeats"] - 1))), "runs beyond the minimum")
            repeated_input = sum(m.input_tokens or 0 for m in repeats) if all(m.input_tokens is not None for m in repeats) else None
            agent = ctx.agent_of(members[0])
            result.findings.append(
                self.finding(
                    ctx,
                    cfg,
                    summary=f"'{purpose}' ran {len(members)} times over the same {len(sources)} unchanged source(s)",
                    confidence=conf,
                    span_ids=[m.span_id for m in members],
                    attempt_count=len(members),
                    evidence=[
                        Evidence("repeated_processing", f"{len(members)} '{purpose}' calls consumed an identical source set ({len(sources)} fingerprints)", [m.span_id for m in members]),
                        Evidence("source_size", f"source material is about {size} tokens per call" if size is not None else "source size unknown"),
                        Evidence("instructions", "instruction signature identical across calls" if sig else "instruction signature unavailable"),
                    ],
                    root_cause=(
                        f"{agent or 'The processing agent'} re-runs '{purpose}' on source material that has not changed, "
                        "because its caller re-delegates without checking whether the processed result already exists."
                    ),
                    responsible=f"{agent or 'unknown agent'}: {purpose} step",
                    avoidable=[AvoidableSpan(m.span_id, 1.0, "all", "reprocessing of an unchanged source set") for m in repeats],
                    metrics={
                        "purpose": purpose,
                        "processing_calls": len(members),
                        "repeated_calls": len(repeats),
                        "source_fingerprints": len(sources),
                        "source_tokens": size,
                    },
                    baseline="Baseline: each distinct (source set, instructions) pair is processed once; later identical runs are avoidable.",
                    key=f"{purpose}:{','.join(sorted(sources))[:60]}:{sig}",
                    repeated_input_tokens=repeated_input,
                )
            )
        return result

    def remediate(self, finding: Finding) -> list[Remediation]:
        purpose = finding.metrics.get("purpose", "processing")
        repeated = finding.metrics.get("repeated_calls", 0)
        return [
            Remediation(
                title=f"Cache '{purpose}' output by source fingerprint",
                description=(
                    "Hash the source documents and the instructions together. If the hash was processed before in this "
                    "task, reuse the stored output instead of calling the model again."
                ),
                example_code=(
                    "import hashlib, json\n\n"
                    "_processed = {}\n\n"
                    "def process_once(kind, documents, instructions, llm):\n"
                    "    key = hashlib.sha256(json.dumps([kind, sorted(documents), instructions]).encode()).hexdigest()\n"
                    "    if key not in _processed:\n"
                    "        _processed[key] = llm(kind, documents, instructions)\n"
                    "    return _processed[key]\n"
                ),
                expected_impact=f"Removes {repeated} repeated '{purpose}' call(s) over unchanged content.",
                validation_steps=[
                    "Replay the workload and confirm each distinct source set is processed once.",
                    "Confirm a changed document still triggers reprocessing.",
                ],
            )
        ]
