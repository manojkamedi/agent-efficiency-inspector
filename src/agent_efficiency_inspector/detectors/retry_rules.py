"""AEI-001 blind retries, AEI-007 retry multiplication, AEI-012 hidden SDK retries."""

from __future__ import annotations

from typing import Any

from ..graph.retries import RetryGroup, RetryTree, layer_of
from ..normalization.errors import is_transient_error
from ..schema.findings import AvoidableSpan, Evidence, Finding, Remediation
from ..schema.models import CanonicalEvent
from ..scoring.confidence import ConfidenceBuilder
from .base import COVERAGE_INSUFFICIENT, Rule, RuleResult
from .context import DetectionContext
from .helpers import backoff_growing, fmt_seconds, gaps, label, short


def _signature(event: CanonicalEvent) -> str | None:
    return event.error_signature or event.error_type


def _input_fp(event: CanonicalEvent) -> str | None:
    return event.tool_arguments_fingerprint or event.prompt_fingerprint


def _attempts_marked(ctx: DetectionContext) -> bool:
    """Whether the trace records attempts at all. Without that, retries cannot be told from new calls."""
    return any(
        e.operation_id or e.execution_attempt is not None or e.event_type.value == "http_request" for e in ctx.events
    )


class BlindRetries(Rule):
    rule_id = "AEI-001"
    name = "Blind retries"
    severity = "medium"
    description = (
        "An operation is attempted several times with unchanged input and keeps producing the "
        "same failure. Nothing the retry loop does between attempts can change the outcome."
    )
    detection_logic = (
        "Take each group of sibling attempts at the application or framework layer (shared "
        "operation_id, or execution_attempt on siblings). Flag the group when at least "
        "min_attempts attempts failed with one identical error signature, the input fingerprint "
        "did not change, and the error is not a transient type. Transient errors "
        "(timeouts, 429, 503) are flagged only past transient_max_attempts."
    )
    required_telemetry = (
        "operation_id or execution_attempt on retried spans",
        "error_signature or error_type on failed attempts",
        "tool_arguments_fingerprint or prompt_fingerprint (optional, raises confidence)",
    )
    defaults: dict[str, Any] = {
        "min_attempts": 3,
        "transient_max_attempts": 5,
        "backoff_growth": 1.5,
    }
    confidence_model = (
        "Base 0.55. Plus 0.15 for an unchanged input fingerprint, 0.10 for one identical error "
        "signature, up to 0.15 for attempts beyond the minimum, 0.10 when waits do not grow "
        "(no backoff), 0.05 when no state transition occurred. Minus 0.10 when the input "
        "fingerprint is unavailable, 0.20 when the error type is transient."
    )
    false_positive_notes = (
        "Transient failures (timeouts, rate limits) that clear on their own are legitimate retries "
        "and are reported under legitimate_retries, not as findings.",
        "A retry that changes state elsewhere (a refreshed credential, a restarted service) can "
        "succeed with an identical input; telemetry that shows only the input cannot see that.",
    )
    remediation_summary = "Classify errors, retry only transient ones, cap and back off, and pass permanent errors back to the planner once."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        multiplication_layers = int(ctx.override("AEI-007").get("min_layers", RetryMultiplication.defaults["min_layers"]))
        groups = [
            (tree, group)
            for tree in ctx.retries.trees
            if len(tree.retrying_layers) < multiplication_layers
            for group in tree.groups
            if group.layer != "transport"
        ]
        if not groups:
            unseen = any(e.is_failure for e in ctx.events) and not _attempts_marked(ctx)
            return result.nothing_to_judge(
                "no retried operations (shared operation_id or execution_attempt) found",
                missing="operation_id or execution_attempt on retried spans" if unseen else None,
            )
        for tree, group in groups:
            outcome = self._evaluate(ctx, cfg, tree, group, result)
            if outcome is not None:
                result.findings.append(outcome)
        if result.findings and all(f.status == "insufficient_evidence" for f in result.findings):
            result.coverage = COVERAGE_INSUFFICIENT
        return result

    def _evaluate(
        self,
        ctx: DetectionContext,
        cfg: dict[str, Any],
        tree: RetryTree,
        group: RetryGroup,
        result: RuleResult,
    ) -> Finding | None:
        events = group.events
        failing = [e for e in events if e.is_failure]
        first = events[0]
        span_ids = [e.span_id for e in events]
        name = label(first)
        if not failing:
            return None
        transient = all(is_transient_error(e.error_type, e.attributes) for e in failing)
        signatures = [_signature(e) for e in failing]
        known = [s for s in signatures if s]
        inputs = {fp for fp in (_input_fp(e) for e in events) if fp}
        same_input: bool | None = (len(inputs) == 1) if inputs else None
        final_ok = events[-1].status == "ok"

        if len(failing) < cfg["min_attempts"]:
            if final_ok and len(failing) >= 1 and transient:
                result.legitimate.append(
                    {
                        "rule_id": self.rule_id,
                        "span_ids": span_ids,
                        "operation": name,
                        "attempts": len(events),
                        "reason": "transient error cleared on retry",
                    }
                )
            return None
        if len(failing) >= cfg["min_attempts"] and not known:
            return self.insufficient(
                ctx,
                summary=f"{len(events)} attempts of '{name}' failed, but no error signature or type is recorded",
                missing=["error_signature or error_type on failed attempts"],
                span_ids=span_ids,
                key=f"{first.operation_id or first.span_id}",
                responsible=ctx.agent_of(first),
                attempt_count=len(events),
            )
        identical = len(set(known)) == 1 and len(known) == len(failing)
        if not identical:
            result.legitimate.append(
                {
                    "rule_id": self.rule_id,
                    "span_ids": span_ids,
                    "operation": name,
                    "attempts": len(events),
                    "reason": "error signature changed between attempts",
                }
            )
            return None
        if same_input is False:
            result.legitimate.append(
                {
                    "rule_id": self.rule_id,
                    "span_ids": span_ids,
                    "operation": name,
                    "attempts": len(events),
                    "reason": "input changed between attempts",
                }
            )
            return None
        if transient and len(failing) <= cfg["transient_max_attempts"]:
            result.legitimate.append(
                {
                    "rule_id": self.rule_id,
                    "span_ids": span_ids,
                    "operation": name,
                    "attempts": len(events),
                    "reason": "transient errors within the allowed attempt budget",
                }
            )
            return None

        backoff = backoff_growing(events, cfg["backoff_growth"])
        window_transitions = ctx.progress.count_between(first.timestamp, events[-1].end_or_start)
        conf = ConfidenceBuilder(0.55)
        conf.add_if(same_input is True, "unchanged_input", 0.15, "input fingerprint identical on every attempt")
        conf.add_if(same_input is None, "input_unknown", -0.10, "no input fingerprint to compare")
        conf.add("identical_error", 0.10, f"every failure has signature {short(known[0], 12)}")
        conf.add("extra_attempts", min(0.15, 0.05 * (len(failing) - cfg["min_attempts"])), "attempts beyond the minimum")
        conf.add_if(not backoff, "no_backoff", 0.10, "waits between attempts do not grow")
        conf.add_if(ctx.progress.has_telemetry and window_transitions == 0, "no_progress", 0.05, "no state transition during the retries")
        conf.add_if(transient, "transient_error_type", -0.20, "error type is usually transient, flagged only for exceeding the budget")

        cutoff = cfg["transient_max_attempts"] if transient else 1
        avoidable = [
            AvoidableSpan(e.span_id, 1.0, "all", "attempt repeated after an identical failure")
            for e in events[cutoff:]
        ]
        evidence = [
            Evidence("attempts", f"{len(events)} attempts of '{name}', {len(failing)} failed", span_ids),
            Evidence("error_signature", f"all failures share signature {short(known[0], 12)}", [e.span_id for e in failing]),
        ]
        if same_input is True:
            evidence.append(Evidence("input", f"input fingerprint {short(next(iter(inputs)))} unchanged across attempts"))
        waits = gaps(events)
        if waits:
            evidence.append(Evidence("timing", f"waits between attempts: {fmt_seconds(waits)}; backoff {'present' if backoff else 'absent'}"))
        agent = ctx.agent_of(first)
        return self.finding(
            ctx,
            cfg,
            summary=f"'{name}' was retried {len(events)} times with the same input and the same failure",
            confidence=conf,
            span_ids=span_ids,
            attempt_count=len(events),
            evidence=evidence,
            root_cause=(
                f"The retry loop around '{name}' repeats the call without changing its input or classifying the error, "
                f"so every attempt after the first hit the same {'transient-looking' if transient else 'permanent'} failure."
            ),
            responsible=f"{agent or 'unknown agent'}: retry wrapper around {name}",
            avoidable=avoidable,
            metrics={"operation": name, "failed_attempts": len(failing), "backoff_detected": backoff, "layer": group.layer},
            baseline=(
                f"Baseline: {'attempts up to the transient budget' if transient else 'one attempt, then surface the error'}; "
                "later attempts are counted as avoidable."
            ),
            key=f"{first.operation_id or first.span_id}",
        )

    def remediate(self, finding: Finding) -> list[Remediation]:
        attempts = finding.attempt_count or 0
        return [
            Remediation(
                title="Retry only transient errors, once per failure class",
                description=(
                    "Classify the error before retrying. Permanent errors (validation, 4xx, tool contract) "
                    "go back to the caller after one attempt. Transient errors get a small capped budget "
                    "with exponential backoff and jitter."
                ),
                example_code=(
                    "import random, time\n\n"
                    'TRANSIENT = {"timeout", "rate_limit", "overloaded"}\n\n'
                    "def call_with_retry(fn, *args, max_attempts=3, base_delay=0.5):\n"
                    "    for attempt in range(1, max_attempts + 1):\n"
                    "        try:\n"
                    "            return fn(*args)\n"
                    "        except ToolError as err:\n"
                    "            if err.kind not in TRANSIENT or attempt == max_attempts:\n"
                    "                raise  # permanent errors and spent budgets return to the caller once\n"
                    "            time.sleep(base_delay * 2 ** (attempt - 1) * random.uniform(0.5, 1.5))\n"
                ),
                expected_impact=f"Removes {max(attempts - 1, 0)} of {attempts} attempts for this operation.",
                validation_steps=[
                    "Replay the workload and confirm the operation runs once for a permanent error.",
                    "Re-run agent-efficiency-inspector analyze and confirm AEI-001 no longer appears for this operation.",
                ],
            )
        ]


class RetryMultiplication(Rule):
    rule_id = "AEI-007"
    name = "Retry multiplication"
    severity = "high"
    description = (
        "Several layers (application, framework, transport) each retry the same logical operation, so "
        "the real request count is the product of the layers, not the sum."
    )
    detection_logic = (
        "Rebuild nested attempts from the span hierarchy and count the requests that actually ran at "
        "the leaves. Flag a logical operation when at least min_layers layers each ran more than one "
        "attempt and the underlying attempts reach min_total_attempts. Configured retry limits are not "
        "used; only observed spans are."
    )
    required_telemetry = (
        "parent_span_id on every attempt span",
        "operation_id (or fingerprints) linking attempts to one logical operation",
        "retry_layer or event_type=http_request on transport attempts",
    )
    defaults: dict[str, Any] = {"min_layers": 2, "min_total_attempts": 6, "baseline_attempts": 3}
    confidence_model = (
        "Base 0.60. Plus 0.15 when three layers retry, 0.10 when every leaf attempt failed, 0.10 when "
        "underlying attempts reach twice the minimum. Minus 0.10 when the leaf attempts have no recorded status."
    )
    false_positive_notes = (
        "Layered retries around a genuinely flaky dependency can each be individually reasonable; the finding "
        "is about the product, which is rarely intended.",
        "Spans that look nested only because of instrumentation (a wrapper span with no retry logic) are not "
        "attempts unless they share an operation_id or fingerprint.",
    )
    remediation_summary = "Let exactly one layer own retries and switch the others off."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        trees = [t for t in ctx.retries.trees if len(t.retrying_layers) >= 2 or t.attempts > 1]
        if not trees:
            unseen = bool(ctx.llm_calls or ctx.tool_calls) and not _attempts_marked(ctx)
            return result.nothing_to_judge(
                "no operation was attempted more than once",
                missing="http_request spans, operation_id or execution_attempt" if unseen else None,
            )
        for tree in trees:
            layers = tree.retrying_layers
            if len(layers) < cfg["min_layers"] or tree.attempts < cfg["min_total_attempts"]:
                continue
            tree_ids = set(tree.span_ids)
            leaves = [
                n
                for n in tree.nodes
                if not any(c.span_id in tree_ids for c in ctx.graph.children(n.span_id))
            ]
            failed = [n for n in leaves if n.is_failure]
            statuses_known = any(n.status != "unknown" for n in leaves)
            head = tree.root_members[0]
            name = label(head)
            conf = ConfidenceBuilder(0.60)
            conf.add_if(len(layers) >= 3, "three_layers", 0.15, "application, framework and transport all retried")
            conf.add_if(bool(leaves) and len(failed) == len(leaves), "all_failed", 0.10, "every leaf attempt failed")
            conf.add_if(tree.attempts >= 2 * cfg["min_total_attempts"], "high_volume", 0.10, "attempts far above the minimum")
            conf.add_if(not statuses_known, "no_status", -0.10, "leaf attempts have no status")
            leaves_in_order = sorted(leaves, key=lambda n: (n.timestamp, n.seq))
            avoidable = [
                AvoidableSpan(n.span_id, 1.0, "all", f"attempt beyond a single layer's {cfg['baseline_attempts']}-attempt budget")
                for n in leaves_in_order[cfg["baseline_attempts"]:]
            ]
            per_layer = ", ".join(f"{layer}: {tree.layer_attempts[layer]}" for layer in sorted(tree.layer_attempts))
            evidence = [
                Evidence("underlying_attempts", f"{tree.attempts} underlying attempts for 1 logical operation '{name}'", [n.span_id for n in leaves_in_order][:20]),
                Evidence("layers", f"retrying layers: {', '.join(layers)} (max attempts per parent: {per_layer})"),
                Evidence("method", "counted from the span hierarchy, not from configured retry limits"),
            ]
            result.findings.append(
                self.finding(
                    ctx,
                    cfg,
                    summary=f"'{name}' ran {tree.attempts} underlying attempts across {len(layers)} retrying layers",
                    confidence=conf,
                    span_ids=tree.span_ids,
                    attempt_count=tree.attempts,
                    evidence=evidence,
                    root_cause=(
                        f"{len(layers)} layers ({', '.join(layers)}) each retry the same operation, so attempts multiply "
                        f"instead of add. {tree.attempts} requests were made for one logical call."
                    ),
                    responsible=f"retry configuration across layers: {', '.join(layers)}",
                    avoidable=avoidable,
                    metrics={"layer_attempts": tree.layer_attempts, "underlying_attempts": tree.attempts, "retry_amplification_ratio": float(tree.attempts)},
                    baseline=f"Baseline: one layer owns retries with at most {cfg['baseline_attempts']} attempts; attempts beyond that are avoidable.",
                    key=f"{head.operation_id or head.span_id}",
                )
            )
        return result

    def remediate(self, finding: Finding) -> list[Remediation]:
        layers = finding.metrics.get("layer_attempts", {})
        return [
            Remediation(
                title="Give exactly one layer ownership of retries",
                description=(
                    "Pick the layer that has the most context about the failure (usually the application) and "
                    "disable retries in the others. Every other layer should fail fast and surface the error."
                ),
                example_code=(
                    "# Illustrative: parameter names differ per SDK and framework.\n"
                    "client = ProviderClient(max_retries=0)          # transport layer: off\n"
                    "runner = AgentRunner(retry_policy=None)         # framework layer: off\n"
                    "result = call_with_retry(client.generate, max_attempts=3)  # application: single owner\n"
                ),
                expected_impact=(
                    f"Cuts underlying attempts from {finding.attempt_count} to at most 3 for this operation "
                    f"(layers seen: {', '.join(f'{k}={v}' for k, v in sorted(layers.items()))})."
                ),
                validation_steps=[
                    "Force a failure in staging and count the requests that reach the provider.",
                    "Re-run agent-efficiency-inspector analyze and confirm retry_amplification stays at or below your budget.",
                ],
            )
        ]


class HiddenSdkRetries(Rule):
    rule_id = "AEI-012"
    name = "Hidden SDK retries"
    severity = "low"
    description = (
        "Transport attempts run beneath a single application-level call. Application instrumentation records "
        "one request while the SDK quietly sent several."
    )
    detection_logic = (
        "Find logical operations whose only retrying layer is transport: one application-level span with two "
        "or more http_request attempts beneath it. Aggregate per trace. Operations with retries at another "
        "layer are left to AEI-001 and AEI-007."
    )
    required_telemetry = (
        "http_request spans (or http.request.resend_count) as children of the LLM or tool span",
    )
    defaults: dict[str, Any] = {"min_hidden_attempts": 2}
    confidence_model = (
        "Base 0.65 (transport spans are direct evidence). Plus 0.10 when attempts record a retryable HTTP error, "
        "0.10 when three or more calls are affected. Minus 0.10 when attempt spans carry no status."
    )
    false_positive_notes = (
        "Instrumentation that emits one HTTP span per redirect or per streaming chunk can look like retries; "
        "attempts are matched on identical request fingerprints to limit this.",
        "Billing impact of a failed transport attempt depends on the provider and is not estimated.",
    )
    remediation_summary = "Make SDK retries explicit: set max_retries deliberately, or disable them and retry once at the application layer."

    def detect(self, ctx: DetectionContext, cfg: dict[str, Any]) -> RuleResult:
        result = RuleResult()
        transport_only = [t for t in ctx.retries.trees if t.retrying_layers == ["transport"]]
        if not any(e.event_type.value == "http_request" for e in ctx.events):
            return result.nothing_to_judge(
                "no http_request (transport) spans in the trace",
                missing="http_request spans" if ctx.llm_calls or ctx.tool_calls else None,
            )
        affected = [t for t in transport_only if t.attempts - len(t.root_members) >= cfg["min_hidden_attempts"]]
        if not affected:
            return result
        hidden_total = sum(t.attempts - len(t.root_members) for t in affected)
        http_nodes = [n for t in affected for n in t.nodes if layer_of(n) == "transport"]
        failures = [n for n in http_nodes if n.is_failure]
        retryable = [n for n in failures if is_transient_error(n.error_type, n.attributes)]
        conf = ConfidenceBuilder(0.65)
        conf.add_if(bool(retryable), "retryable_errors", 0.10, "attempts recorded retryable HTTP errors")
        conf.add_if(len(affected) >= 3, "multiple_calls", 0.10, "three or more calls affected")
        conf.add_if(all(n.status == "unknown" for n in http_nodes), "no_status", -0.10, "transport spans carry no status")
        failed_with_usage = [
            AvoidableSpan(n.span_id, 1.0, "all", "failed transport attempt that reported usage")
            for n in failures
            if n.has_usage
        ]
        top = max(affected, key=lambda t: t.attempts)
        name = label(top.root_members[0])
        severity_override = {"severity": "medium"} if hidden_total >= 10 and "severity" not in cfg else {}
        evidence = [
            Evidence("hidden_attempts", f"{hidden_total} extra transport attempts across {len(affected)} application-level call(s)", [t.root_members[0].span_id for t in affected][:20]),
            Evidence("visibility", "application-level instrumentation recorded one attempt per call"),
            Evidence("worst_case", f"'{name}' made {top.attempts} transport attempts for one logical call", top.span_ids[:20]),
        ]
        if failures:
            evidence.append(Evidence("errors", f"{len(failures)} failed attempt(s), {len(retryable)} with a retryable error type"))
        finding = self.finding(
            ctx,
            {**cfg, **severity_override},
            summary=f"{hidden_total} hidden transport retries beneath {len(affected)} call(s)",
            confidence=conf,
            span_ids=[sid for t in affected for sid in t.span_ids],
            attempt_count=sum(t.attempts for t in affected),
            evidence=evidence,
            root_cause=(
                "The provider SDK or HTTP client retries on its own below the layer that your instrumentation and "
                "retry policy can see, so the true request count is higher than the application believes."
            ),
            responsible=f"{ctx.agent_of(top.root_members[0]) or 'unknown agent'}: HTTP client / provider SDK retry setting",
            avoidable=failed_with_usage,
            metrics={
                "calls_affected": len(affected),
                "hidden_attempts": hidden_total,
                "retry_amplification_ratio": round(
                    sum(t.attempts for t in affected) / len(affected), 3
                ),
            },
            baseline="No token estimate: failed transport attempts are usually not billed, and only attempts that reported usage are counted.",
            key="hidden-sdk-retries",
        )
        result.findings.append(finding)
        return result

    def remediate(self, finding: Finding) -> list[Remediation]:
        return [
            Remediation(
                title="Make SDK retries explicit and observable",
                description=(
                    "Set the SDK's retry count on purpose instead of inheriting its default, and record each attempt "
                    "(a hook, a transport event or a log line) so retries show up next to the call that caused them."
                ),
                example_code=(
                    "# Illustrative: most provider SDKs expose a max_retries option on the client.\n"
                    "client = ProviderClient(max_retries=0)   # own retries in one place\n"
                    "# or keep SDK retries and cap them, then do not add an application-level loop on top\n"
                    "client = ProviderClient(max_retries=2, timeout=30)\n"
                ),
                expected_impact=f"Removes {finding.metrics.get('hidden_attempts', 0)} unseen requests from this trace.",
                validation_steps=[
                    "Inject a 429 or 503 in staging and confirm the number of provider requests matches your intended budget.",
                    "Confirm transport spans now appear under the application span in your traces.",
                ],
            )
        ]
