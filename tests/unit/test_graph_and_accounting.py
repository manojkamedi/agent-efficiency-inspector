from __future__ import annotations

from decimal import Decimal

import pytest

from manoj_agent_efficiency_inspector.accounting import (
    CostCalculator,
    PricingCatalog,
    PricingError,
    build_ledger,
    summarize_avoidable,
)
from manoj_agent_efficiency_inspector.graph import (
    ExecutionGraph,
    extract_delegations,
    reconstruct_retries,
)
from manoj_agent_efficiency_inspector.normalization import Normalizer
from manoj_agent_efficiency_inspector.schema import AvoidableSpan
from manoj_agent_efficiency_inspector.scoring import ProgressTracker
from manoj_agent_efficiency_inspector.scoring import metrics as m
from manoj_agent_efficiency_inspector.testing import TraceBuilder, seg
from tests.helpers import analyze


def graph_of(builder: TraceBuilder) -> ExecutionGraph:
    normalizer = Normalizer()
    return ExecutionGraph.from_events("t", [normalizer.normalize(e, seq=i).event for i, e in enumerate(builder.events)])


# ---- graph -------------------------------------------------------------------------------------
def test_hierarchy_depth_ancestors_and_agent_inheritance():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        with b.agent_run("worker"):
            llm = b.llm("worker", input_tokens=1, output_tokens=1)
            tool = b.tool("worker", "x", {"a": 1}, result=1)
    g = graph_of(b)
    assert g.depth(llm) == 2 and [a.agent_name for a in g.ancestors(llm)] == ["worker", "boss"]
    assert g.agent_of(g.get(tool)) == "worker"
    assert len(g.descendants("run001")) == 3


def test_children_may_arrive_before_parents():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=1, output_tokens=1)
    events = list(reversed(b.events))
    g = ExecutionGraph.from_events("t", [Normalizer().normalize(e, seq=i).event for i, e in enumerate(events)])
    assert len(g.roots()) == 1 and not g.orphans() and g.completeness().complete


def test_orphans_missing_root_and_open_root_are_reported():
    b = TraceBuilder("t")
    b.llm("a", input_tokens=1, output_tokens=1, parent="gone")
    c = graph_of(b).completeness()
    assert not c.complete and c.orphan_count == 1 and not c.has_root
    open_root = TraceBuilder("t")
    open_root._add("agent_run", "run", {"agent_name": "a"}, duration=None)  # no end timestamp, no status
    assert not graph_of(open_root).completeness().terminated


def test_cycles_do_not_hang_traversals():
    events = [
        {"trace_id": "t", "span_id": "a", "parent_span_id": "b", "event_type": "other", "timestamp": "2026-01-15T10:00:00Z"},
        {"trace_id": "t", "span_id": "b", "parent_span_id": "a", "event_type": "other", "timestamp": "2026-01-15T10:00:01Z"},
    ]
    g = ExecutionGraph.from_events("t", [Normalizer().normalize(e, seq=i).event for i, e in enumerate(events)])
    assert len(g.ancestors("a")) <= 2 and len(g.descendants("a")) <= 2


def test_run_scope_separates_invocations_of_one_agent():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        with b.agent_run("worker"):
            first = b.llm("worker", input_tokens=1, output_tokens=1)
        with b.agent_run("worker"):
            second = b.llm("worker", input_tokens=1, output_tokens=1)
    g = graph_of(b)
    assert g.run_scope(g.get(first)) != g.run_scope(g.get(second))


def test_explicit_and_implicit_delegations():
    b = TraceBuilder("t")
    with b.agent_run("boss"):
        with b.delegation("boss", "w1", "task:x"):
            with b.agent_run("w1"):
                b.llm("w1", input_tokens=1, output_tokens=1)
        with b.agent_run("w2", task="task:y"):
            b.llm("w2", input_tokens=1, output_tokens=1)
    found = extract_delegations(graph_of(b))
    assert [(d.parent_agent, d.child_agent, d.explicit) for d in found] == [("boss", "w1", True), ("boss", "w2", False)]
    assert found[0].task_fingerprint and found[1].task_fingerprint
    assert len(found[0].subtree_span_ids) == 3


# ---- retries ---------------------------------------------------------------------------------------
def test_plain_trace_has_retry_amplification_one():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for k in range(5):
            b.llm("a", input_tokens=10, output_tokens=1)
            b.tool("a", "x", {"k": k}, result=k)
    r = reconstruct_retries(graph_of(b))
    assert r.amplification_ratio == 1.0 and r.trees == []


def test_sibling_calls_without_operation_ids_are_separate_operations_not_retries():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for _ in range(4):
            b.llm("a", input_tokens=10, output_tokens=1, prompt_fingerprint="same")
    r = reconstruct_retries(graph_of(b))
    assert r.logical_operations == 4 and r.trees == []


def test_transport_siblings_with_one_request_fingerprint_are_attempts():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        with b.container("llm_call", "llm", agent_name="a"):
            for k in range(1, 4):
                b.http(status=503, attempt=k)
    r = reconstruct_retries(graph_of(b))
    assert r.total_attempts == 3 and r.logical_operations == 1 and r.trees[0].retrying_layers == ["transport"]


def test_distinct_http_requests_under_one_call_are_not_counted_as_retries_of_each_other():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        with b.container("llm_call", "llm", agent_name="a"):
            b.http(request="GET /models")
            b.http(request="POST /chat")
    r = reconstruct_retries(graph_of(b))
    assert all(len(t.retrying_layers) == 0 for t in r.trees)


# ---- progress -----------------------------------------------------------------------------------------
def test_meaningful_state_transitions_are_defined_precisely():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.state("a", "s0")  # first observation: not a transition
        b.state("a", "s0")  # unchanged: not a transition
        b.state("a", "s1")  # change: transition
        b.tool("a", "x", {"q": 1}, result="r1")  # novel result: transition
        b.tool("a", "x", {"q": 1}, result="r1")  # same result again: not a transition
        b.tool("a", "y", {"q": 2}, error=("E", "boom"))  # failure: not a transition
        b.llm("a", input_tokens=1, output_tokens=1, output="different text each time")  # LLM output alone: no
        b.complete("a")  # completion: transition
    kinds = [t.kind for t in ProgressTracker(graph_of(b)).transitions]
    assert kinds == ["state_change", "novel_result", "completion"]


# ---- pricing ---------------------------------------------------------------------------------------------
CATALOG = {
    "pricing_version": "v1",
    "pricing_source": "test",
    "pricing": {
        "prov": {
            "big": {"input_per_million": 2, "output_per_million": 8, "cached_input_per_million": 0.5, "cache_write_per_million": 2.5, "currency": "USD"},
            "hist": [
                {"input_per_million": 5, "output_per_million": 15, "effective_from": "2025-01-01", "effective_to": "2025-12-31"},
                {"input_per_million": 3, "output_per_million": 9, "effective_from": "2026-01-01"},
            ],
        },
        "other": {"big": {"input_per_million": 1, "output_per_million": 1}},
    },
    "pricing_aliases": {"nickname": "big"},
}


def test_lookup_exact_prefix_alias_and_provider_inference():
    cat = PricingCatalog.from_mapping(CATALOG)
    assert cat.lookup("prov", "big").entry.input_per_million == 2
    assert cat.lookup("prov", "big-2026-01-01").entry is not None
    assert cat.lookup("prov", "nickname").entry is not None
    assert cat.lookup("prov", "hist").entry.input_per_million == 3
    assert cat.lookup(None, "hist").entry is not None  # unique across providers
    ambiguous = cat.lookup(None, "big")
    assert ambiguous.entry is None and "several providers" in ambiguous.note


def test_historical_pricing_by_effective_date():
    from datetime import date

    cat = PricingCatalog.from_mapping(CATALOG)
    assert cat.lookup("prov", "hist", date(2025, 6, 1)).entry.input_per_million == 5
    assert cat.lookup("prov", "hist", date(2026, 3, 1)).entry.input_per_million == 3
    assert cat.lookup("prov", "hist", date(2024, 1, 1)).entry is None


def test_missing_price_is_reported_not_invented():
    cat = PricingCatalog.from_mapping(CATALOG)
    result = cat.lookup("prov", "unknown-model")
    assert result.entry is None and "no pricing configured" in result.note


def test_cached_tokens_are_a_subset_so_nothing_is_billed_twice():
    cat = PricingCatalog.from_mapping(CATALOG)
    entry = cat.lookup("prov", "big").entry
    cost = cat.price(entry, input_tokens=1_000_000, output_tokens=0, cached_tokens=400_000, cache_write_tokens=100_000)
    # 500k uncached at 2.00 + 400k cached at 0.50 + 100k written at 2.50 = 1.00 + 0.20 + 0.25
    assert cost.total == Decimal("1.45")
    assert cost.complete is True  # output usage of 0 is a known value, not a missing one


def test_cost_completeness_follows_known_usage():
    cat = PricingCatalog.from_mapping(CATALOG)
    entry = cat.lookup("prov", "big").entry
    assert cat.price(entry, 1000, 100).complete is True
    partial = cat.price(entry, 1000, None)
    assert partial.complete is False and any("partially unknown" in a for a in partial.assumptions)
    assert cat.price(entry, None, None) is None


def test_missing_cached_rate_falls_back_to_input_rate_and_says_so():
    cat = PricingCatalog.from_mapping({"pricing": {"p": {"m": {"input_per_million": 2, "output_per_million": 4}}}})
    entry = cat.lookup("p", "m").entry
    cost = cat.price(entry, 1_000_000, 0, cached_tokens=500_000)
    assert cost.total == Decimal("2.0") and any("cached_input_per_million not configured" in a for a in cost.assumptions)


@pytest.mark.parametrize(
    "bad",
    [
        {"pricing": {"p": {"m": {"input_per_million": -1, "output_per_million": 1}}}},
        {"pricing": {"p": {"m": {"input_per_million": 1}}}},
        {"pricing": {"p": {"m": {"input_per_million": "cheap", "output_per_million": 1}}}},
        {"pricing": {"p": {"m": {"input_per_million": 1, "output_per_million": 1, "effective_from": "soon"}}}},
        {"pricing": {"p": {"m": {"input_per_million": 1, "output_per_million": 1, "bogus": 2}}}},
        {"pricing": []},
    ],
)
def test_malformed_catalogs_are_rejected(bad):
    with pytest.raises(PricingError):
        PricingCatalog.from_mapping(bad)


# ---- token accounting -------------------------------------------------------------------------------------
def test_aggregate_usage_on_parents_is_not_double_counted():
    b = TraceBuilder("t")
    with b.agent_run("a", input_tokens=300, output_tokens=30):  # aggregate of the two calls below
        b.llm("a", input_tokens=100, output_tokens=10)
        b.llm("a", input_tokens=200, output_tokens=20)
    ledger = build_ledger(graph_of(b))
    totals = ledger.totals()
    assert (totals.input_tokens, totals.output_tokens) == (300, 30) and len(ledger.ignored_aggregate_usage) == 1


def test_retry_wrapper_usage_is_counted_once():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        with b.container("llm_call", "llm", agent_name="a", input_tokens=500, output_tokens=50):  # wrapper repeats the usage
            b.llm("a", input_tokens=500, output_tokens=50)
    totals = build_ledger(graph_of(b)).totals()
    assert (totals.input_tokens, totals.output_tokens, totals.llm_requests) == (500, 50, 1)


def test_unknown_usage_is_never_counted_as_zero():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=100, output_tokens=10)
        b.llm("a", input_tokens=None, output_tokens=None)
        b.llm("a", input_tokens=0, output_tokens=0)
    totals = build_ledger(graph_of(b)).totals()
    assert totals.input_tokens == 100 and totals.calls_missing_input == 1 and totals.complete is False
    assert totals.llm_requests == 3


def test_avoidable_union_takes_the_max_per_span_so_overlapping_findings_do_not_double_count(settings):
    b = TraceBuilder("t")
    with b.agent_run("a"):
        span = b.llm("a", "example-large", input_tokens=1000, output_tokens=100)
    analysis = analyze(b, settings)
    calc = CostCalculator(settings.pricing)
    twice = summarize_avoidable([AvoidableSpan(span, 0.5, "input"), AvoidableSpan(span, 1.0, "all"), AvoidableSpan(span, 0.25, "input")], analysis.ledger, calc)
    assert (twice.input_tokens, twice.output_tokens) == (1000, 100)
    partial = summarize_avoidable({span: (0.4, 0.0)}, analysis.ledger, calc)
    assert (partial.input_tokens, partial.output_tokens) == (400, 0)


def test_avoidable_on_a_container_applies_to_the_usage_beneath_it(settings):
    b = TraceBuilder("t")
    with b.agent_run("a") as root:
        b.llm("a", "example-large", input_tokens=1000, output_tokens=100)
        b.llm("a", "example-large", input_tokens=2000, output_tokens=200)
    analysis = analyze(b, settings)
    summary = summarize_avoidable([AvoidableSpan(root, 1.0)], analysis.ledger, CostCalculator(settings.pricing))
    assert (summary.input_tokens, summary.output_tokens) == (3000, 300)


# ---- metrics ----------------------------------------------------------------------------------------------------
def test_metrics_definitions_and_availability():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for tokens in (1000, 2000, 4000):
            segs = [seg("system", "s", 500), seg("tool_result", "r", tokens - 500)]
            b.llm("a", input_tokens=tokens, output_tokens=10, segments=segs, task_state="same")
        b.tool("a", "x", {"q": 1}, result=1)
        b.tool("a", "x", {"q": 1}, result=1)
        b.tool("a", "y", {"q": 2}, error=("E", "boom 1"))
        b.tool("a", "y", {"q": 3}, error=("E", "boom 2"))
    a = analyze(b)
    metrics = a.metrics
    assert metrics["CGR"].value == 4.0
    assert metrics["DTCR"].value == pytest.approx(1 / 4)
    assert metrics["ERR"].value == pytest.approx(1 / 2)
    assert metrics["RAR"].value == 1.0
    assert metrics["TRR"].available and metrics["TRR"].inputs["llm_calls_with_segments"] == 3
    assert metrics["PE"].value == pytest.approx(1 / 3)  # one novel result over three LLM calls


def test_metrics_report_unavailable_instead_of_guessing():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", input_tokens=None, output_tokens=None)
    metrics = analyze(b).metrics
    for name in ("CGR", "DTCR", "ERR", "TRR", "PE"):
        assert metrics[name].available is False and metrics[name].reason
    assert metrics["CA"].available is False


def test_cost_amplification_needs_a_baseline(settings):
    b = TraceBuilder("t")
    with b.agent_run("a"):
        b.llm("a", "example-large", input_tokens=1000, output_tokens=100)
    assert analyze(b, settings).metrics["CA"].value == 1.0  # nothing avoidable: baseline equals actual
    assert m.cost_amplification(Decimal(10), Decimal(4), "x").value == 2.5
    assert m.cost_amplification(Decimal(10), None, "x").available is False
    assert m.cost_amplification(Decimal(10), Decimal(0), "x").available is False
