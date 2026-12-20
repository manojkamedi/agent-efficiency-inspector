from __future__ import annotations

import json
import re

import pytest
import yaml

from agent_efficiency_inspector.analysis import analyze_raw_events
from agent_efficiency_inspector.config import (
    ConfigError,
    Settings,
    default_config_text,
    example_pricing_text,
    validate_config,
)
from agent_efficiency_inspector.config.settings import discover_config
from agent_efficiency_inspector.reporting import (
    build_batch_report,
    build_report,
    compare_runs,
    render_compare_markdown,
    render_compare_text,
    render_dashboard,
    render_github_annotations,
    render_html,
    render_markdown,
    render_sarif,
    render_text,
)
from agent_efficiency_inspector.reporting.formatting import join_lines, json_text
from agent_efficiency_inspector.schema import SchemaValidator
from agent_efficiency_inspector.testing import TraceBuilder
from benchmarks.scenarios import all_scenarios, research
from tests.helpers import analyze

SPEC_SECTIONS = ["Execution overview", "Detected inefficiencies", "Token consumption", "Financial impact", "Remediation", "Data quality"]


@pytest.fixture(scope="module")
def primary_report():
    from pathlib import Path

    from agent_efficiency_inspector.accounting import PricingCatalog

    settings = Settings()
    settings.pricing = PricingCatalog.from_file(Path(__file__).resolve().parents[2] / "benchmarks" / "pricing.yaml")
    analysis = analyze(research.primary_scenario().builder, settings)
    return build_report(analysis, settings), analysis, settings


def test_every_scenario_report_validates_against_the_schema(settings):
    validator = SchemaValidator("report")
    reports = []
    for scenario in all_scenarios():
        report = build_report(analyze(scenario.builder, settings), settings)
        assert validator.errors(report) == [], scenario.name
        reports.append(report)
    assert validator.errors(build_batch_report(reports)) == []


def test_report_declares_it_is_deterministic_and_content_free(primary_report):
    report, *_ = primary_report
    assert report["tool"]["deterministic"] is True and report["tool"]["llm_used"] is False
    assert report["privacy"]["raw_content_included"] is False


def test_markdown_has_every_section_the_spec_requires(primary_report):
    report, *_ = primary_report
    md = render_markdown(report)
    for heading in SPEC_SECTIONS:
        assert f"## {heading}" in md, heading
    for needle in ("Relevant span ids", "Confidence factors", "Baseline assumption", "Root cause", "Expected impact", "Validation:", "Rule coverage"):
        assert needle in md
    assert "```python" in md and chr(0x2014) not in md  # no em dash in generated prose


def test_text_report_states_observed_estimated_and_pricing_clearly(primary_report):
    report, *_ = primary_report
    text = render_text(report, verbose=True)
    for needle in ("DETECTED INEFFICIENCIES", "TOKEN CONSUMPTION", "FINANCIAL IMPACT", "METRICS", "REMEDIATION", "DATA QUALITY", "modeled baseline", "confidence factors"):
        assert needle in text


def test_a_report_without_findings_says_what_it_could_not_check():
    b = TraceBuilder("t")
    with b.agent_run("a"):
        for _ in range(2):
            b.llm("a", input_tokens=10, output_tokens=None)
    report = build_report(analyze(b))
    for rendered in (render_text(report), render_markdown(report)):
        flat = " ".join(rendered.split())
        assert "None detected" not in flat
        assert "rules had something to check. This does not show that nothing was wasted." in flat
        assert "AEI-004 Context replay (needs prompt_segments on LLM calls)" in flat
        assert "output unknown" in flat or "| Output (observed) | unknown |" in flat  # never 0


def test_no_pricing_means_tokens_are_reported_and_no_money_is_invented():
    analysis = analyze(research.primary_scenario().builder)
    report = build_report(analysis, Settings())
    fin = report["financial_impact"]
    assert fin["actual_cost"] is None and fin["estimated_avoidable_cost"] is None and fin["pricing"]["available"] is False
    assert "No pricing catalog" in fin["note"]
    assert report["token_consumption"]["input_tokens"] == 113200
    assert report["metrics"]["CA"]["available"] is False
    assert "No pricing catalog configured" in render_text(report)


def test_reports_never_contain_raw_content():
    secret = "SECRET-CUSTOMER-RECORD-8841"
    events = [
        {"trace_id": "t", "span_id": "root", "event_type": "agent_run", "agent_name": "a", "timestamp": "2026-01-15T10:00:00Z", "end_timestamp": "2026-01-15T10:01:00Z"},
    ]
    for k in range(4):
        events.append({"trace_id": "t", "span_id": f"c{k}", "parent_span_id": "root", "event_type": "tool_call", "tool_name": "lookup", "agent_name": "a",
                       "timestamp": f"2026-01-15T10:00:{k + 1:02d}Z", "tool_arguments": {"q": secret}, "tool_result": {"r": secret},
                       "error": {"type": "ToolError", "message": f"locked {secret} sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ"}})
    analysis = analyze_raw_events(events)[0]
    settings = Settings()
    report = build_report(analysis, settings)
    blobs = [json.dumps(report), render_markdown(report), render_text(report, verbose=True), render_html(report), json.dumps(render_sarif([report], "x")), render_github_annotations([report])]
    for blob in blobs:
        assert secret not in blob and "sk-ABCDEF" not in blob


def test_hiding_fingerprints_masks_hashes_in_text_fields(settings):
    settings.reporting.show_fingerprints = False
    report = build_report(analyze(research.primary_scenario().builder, settings), settings)
    for f in report["findings"]:
        assert not re.search(r"(?<![0-9A-Za-z])[0-9a-f]{8,16}(?![0-9A-Za-z])", f["summary"] + " ".join(e["detail"] for e in f["evidence"]))
    assert all("fingerprint" not in key for f in report["findings"] for key in f["metrics"])


def test_span_lists_are_capped_but_the_total_is_kept(settings):
    settings.reporting.max_span_ids_per_finding = 3
    report = build_report(analyze(research.primary_scenario().builder, settings), settings)
    f = next(x for x in report["findings"] if x["rule_id"] == "AEI-006")
    assert len(f["span_ids"]) == 3 and f["span_ids_total"] == 8


def test_html_embeds_valid_json_and_cannot_be_broken_out_of(settings):
    b = TraceBuilder("t")
    with b.agent_run("</script><script>alert(1)</script>"):
        b.llm("</script><script>alert(1)</script>", input_tokens=1, output_tokens=1)
    report = build_report(analyze(b, settings), settings)
    html = render_html(report)
    assert html.count("<script") == 2 and html.count("</script>") == 2  # only the template's two blocks
    embedded = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    assert json.loads(embedded)["reports"][0]["execution_overview"]["trace_id"] == "t"
    assert "src=\"http" not in html and "href=\"http" not in html  # self-contained, no network assets


def test_dashboard_includes_every_report(settings):
    reports = [build_report(analyze(s.builder, settings), settings) for s in all_scenarios()[:4]]
    html = render_dashboard(reports)
    embedded = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    assert len(json.loads(embedded)["reports"]) == 4


def test_sarif_structure_and_levels(primary_report):
    report, *_ = primary_report
    sarif = render_sarif([report], "0.1.0")
    run = sarif["runs"][0]
    assert sarif["version"] == "2.1.0" and len(run["tool"]["driver"]["rules"]) == 12
    levels = {r["ruleId"]: r["level"] for r in run["results"]}
    assert levels["AEI-006"] == "error" and levels["AEI-003"] == "warning"
    assert all(r["partialFingerprints"]["findingId"] and r["locations"] for r in run["results"])


def test_github_annotations_format(primary_report):
    report, *_ = primary_report
    lines = render_github_annotations([report]).splitlines()
    assert len(lines) == 5 and all(re.match(r"^::(error|warning|notice) title=AEI-\d{3} ", line) for line in lines)


def test_compare_runs_reports_savings_and_resolved_findings(settings):
    base = analyze(research.primary_scenario().builder, settings)
    opt = analyze(research.optimized_scenario().builder, settings)
    result = compare_runs([base], [opt])
    assert result["baseline"]["successful_tasks"] == 0 and result["optimized"]["successful_tasks"] == 1
    assert result["baseline"]["cost_per_successful_task"] is None and result["optimized"]["cost_per_successful_task"] == pytest.approx(0.017364)
    assert result["cost_amplification"]["value"] == pytest.approx(0.192756 / 0.017364, rel=1e-3)
    assert result["findings"]["resolved"] == ["AEI-003", "AEI-004", "AEI-006", "AEI-011"]
    assert "baseline" in render_compare_text(result) and "| Measure |" in render_compare_markdown(result)


# ---- configuration ----------------------------------------------------------------------------------
def test_shipped_default_config_and_example_pricing_are_valid():
    assert validate_config(yaml.safe_load(default_config_text())) == []
    assert validate_config(yaml.safe_load(example_pricing_text())) == []
    Settings.from_mapping(yaml.safe_load(default_config_text()))


@pytest.mark.parametrize(
    "bad, expected",
    [
        ({"rules": {"AEI-999": {}}}, "unknown rule id"),
        ({"rules": {"AEI-003": {"min_repeet": 3}}}, "unknown threshold"),
        ({"rules": {"AEI-003": {"min_repeats": "three"}}}, "expected int"),
        ({"rules": {"AEI-003": {"severity": "catastrophic"}}}, "severity"),
        ({"pricing": {"p": {"m": {"input_per_million": -2, "output_per_million": 1}}}}, "non-negative"),
        ({"monitor": {"max_traces": 0}}, "max_traces"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_invalid_configuration_is_reported_with_the_reason(bad, expected):
    errors = validate_config(bad)
    assert errors and any(expected in e for e in errors), errors
    with pytest.raises(ConfigError):
        Settings.from_mapping(bad)


def test_config_overrides_reach_the_rules_and_pricing_file_wins(tmp_path, pricing_path):
    cfg = tmp_path / "agent-efficiency-inspector.yaml"
    cfg.write_text("rules:\n  AEI-003:\n    min_repeats: 9\nnormalization:\n  fingerprint_salt: pepper\n", encoding="utf-8")
    settings = Settings.load(cfg, pricing_path=pricing_path)
    assert settings.rule_config("AEI-003") == {"min_repeats": 9}
    assert settings.normalizer.salt == "pepper" and settings.pricing is not None
    assert discover_config(tmp_path) == cfg


def test_missing_or_broken_config_files_raise_config_errors(tmp_path):
    with pytest.raises(ConfigError):
        Settings.load(tmp_path / "nope.yaml")
    broken = tmp_path / "broken.yaml"
    broken.write_text("rules: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError):
        Settings.load(broken)


def test_a_fingerprint_salt_changes_every_fingerprint(tmp_path):
    # Give retrievals raw arguments (and no explicit fingerprint, which would win) so the normalizer hashes them.
    def with_raw_arguments():
        out = []
        for e in research.primary_scenario().builder.events:
            if e["event_type"] == "retrieval":
                e = {k: v for k, v in e.items() if k != "tool_arguments_fingerprint"} | {"tool_arguments": {"q": "x"}}
            out.append(e)
        return out

    plain = analyze_raw_events(with_raw_arguments())[0]
    salted_settings = Settings.from_mapping({"normalization": {"fingerprint_salt": "pepper"}})
    salted = analyze_raw_events(with_raw_arguments(), salted_settings)[0]
    fp = lambda a: next(e.tool_arguments_fingerprint for e in a.graph.sorted_events() if e.event_type.value == "retrieval")  # noqa: E731
    assert fp(plain) != fp(salted)


def test_join_lines_breaks_ci_commands_but_keeps_other_text():
    joined = join_lines(["::error::a", "   ::add-mask::b", "x ##[error]c", "std::vector and # [d]"])
    assert joined == ": :error::a\n   : :add-mask::b\nx ## [error]c\nstd::vector and # [d]"


@pytest.mark.parametrize("space", ["\u00a0", "\u1680", "\u2003", "\u202f", "\u3000", " \u00a0\t"])
def test_join_lines_breaks_ci_commands_after_any_unicode_space(space):
    # The runner calls TrimStart(), which removes every Unicode space, before it looks for "::".
    assert join_lines(["a", f"{space}::error::b"]) == f"a\n{space}: :error::b"


def test_json_text_breaks_ci_commands_without_changing_the_data():
    data = {"##[error]k": ["##[error]v", "\\##[x]", "::error::"]}
    assert "##[" not in json_text(data) and json.loads(json_text(data)) == data


def test_github_annotation_escapes_the_file_path():
    report = {
        "source": {"path": "C:\\a,b\n::error::x%.json"},
        "findings": [{"status": "confirmed", "severity": "high", "rule_id": "AEI-003", "name": "n", "summary": "s", "confidence": 1.0, "span_ids": ["a"]}],
    }
    line = render_github_annotations([report])
    assert line.startswith("::error title=AEI-003 n (high),file=C%3A\\a%2Cb%0A%3A%3Aerror%3A%3Ax%25.json::s ")
    assert "\n" not in line
