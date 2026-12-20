"""Command line interface: ``agent-efficiency-inspector``."""

from __future__ import annotations

import argparse
import json
import logging
import re
import signal
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import __version__
from ..analysis import TraceAnalysis, analyze_path
from ..config import (
    ConfigError,
    Settings,
    default_config_text,
    example_pricing_text,
    validate_config,
)
from ..config.settings import load_mapping
from ..detectors import RULES
from ..ingestion import IngestError, ingest_path
from ..ingestion.claude_code_logs import find_sessions, log_folders
from ..ingestion.loader import UNFINISHED_LINE
from ..logging_utils import configure_logging
from ..monitoring import JsonlSink, LiveMonitor, OtlpReceiver, StdoutSink, parse_endpoint, replay
from ..reporting import (
    build_batch_report,
    build_report,
    compare_runs,
    json_text,
    neutralize_ci_commands,
    render_batch_markdown,
    render_batch_text,
    render_compare_markdown,
    render_compare_text,
    render_dashboard,
    render_github_annotations,
    render_html,
    render_markdown,
    render_sarif,
    render_text,
)
from ..reporting.claude_code import Summary, render_claude_code
from ..schema import SEVERITIES, SchemaValidator, load_schema
from ..schema.validation import SCHEMA_FILES

FORMATS = ("text", "json", "markdown", "html", "sarif", "github")
EXIT_OK, EXIT_FINDINGS, EXIT_ERROR = 0, 1, 2


class CliError(Exception):
    pass


def _settings(args: argparse.Namespace) -> Settings:
    try:
        return Settings.load(getattr(args, "config", None), pricing_path=getattr(args, "pricing", None))
    except ConfigError as exc:
        raise CliError("configuration problem:\n  - " + "\n  - ".join(exc.errors)) from exc


def _emit(text: str, output: str | None) -> None:
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {path}", file=sys.stderr)
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _timestamp(args: argparse.Namespace) -> datetime | None:
    value = getattr(args, "generated_at", None)
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError as exc:
        raise CliError(f"--generated-at must be an ISO 8601 timestamp, got {value!r}") from exc


def _collect(paths: list[str], settings: Settings, args: argparse.Namespace) -> tuple[list[TraceAnalysis], list[str]]:
    analyses: list[TraceAnalysis] = []
    skipped: list[str] = []
    for path in paths:
        try:
            batch = analyze_path(path, settings, adapter=getattr(args, "adapter", None), validate=not getattr(args, "no_validate", False))
        except IngestError as exc:
            raise CliError(str(exc)) from exc
        except KeyError as exc:
            raise CliError(str(exc.args[0])) from exc
        analyses.extend(batch.analyses)
        skipped.extend(batch.skipped)
    if not analyses:
        raise CliError("no traces found in the input" + (": " + "; ".join(skipped) if skipped else ""))
    return analyses, skipped


def _filter_severity(report: dict[str, Any], minimum: str) -> dict[str, Any]:
    floor = SEVERITIES.index(minimum)
    kept = [f for f in report["findings"] if f["status"] == "insufficient_evidence" or SEVERITIES.index(f["severity"]) >= floor]
    return {**report, "findings": kept}


# ---- commands -------------------------------------------------------------------------------
def cmd_analyze(args: argparse.Namespace) -> int:
    settings = _settings(args)
    analyses, skipped = _collect(args.paths, settings, args)
    when = _timestamp(args)
    reports = [build_report(a, settings, generated_at=when) for a in analyses]
    if args.min_severity:
        reports = [_filter_severity(r, args.min_severity) for r in reports]
    for note in skipped:
        print(f"skipped {note}", file=sys.stderr)

    envelope: dict[str, Any] = reports[0] if len(reports) == 1 else build_batch_report(reports, generated_at=when)
    fmt = args.format
    if fmt == "json":
        text = json_text(envelope)
    elif fmt == "text":
        text = render_text(reports[0], verbose=args.verbose) if len(reports) == 1 else render_batch_text(envelope, verbose=args.verbose)
    elif fmt == "markdown":
        text = render_markdown(reports[0]) if len(reports) == 1 else render_batch_markdown(envelope)
    elif fmt == "html":
        text = render_html(reports[0]) if len(reports) == 1 else render_dashboard(reports)
    elif fmt == "sarif":
        text = json_text(render_sarif(reports, __version__))
    else:
        text = render_github_annotations(reports)

    if args.output_dir:
        _write_per_trace(reports, Path(args.output_dir), fmt, settings, args)
    if args.output or not args.output_dir:
        _emit(text, args.output)

    if args.fail_on:
        floor = SEVERITIES.index(args.fail_on)
        for report in reports:
            for f in report["findings"]:
                if f["status"] != "insufficient_evidence" and SEVERITIES.index(f["severity"]) >= floor:
                    return EXIT_FINDINGS
    return EXIT_OK


# Most file systems allow 255 bytes per name, but Windows limits the whole path to about 260
# characters by default, so leave room for the directory.
_MAX_NAME_BYTES = 100

# Windows treats these as devices, even with an extension, so "nul.json" could discard the report.
_WINDOWS_DEVICE = re.compile(r"^(con|prn|aux|nul|(?:com|lpt)[1-9\u00b9\u00b2\u00b3])(?=\.|$)", re.IGNORECASE)


def _same_file_key(name: str) -> str:
    """Equal for names that a file system may treat as one file.

    Windows and macOS ignore case. macOS also ignores how a character is composed, such as a Korean
    syllable written as one code point or as its parts.
    """
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _file_stems(reports: list[dict[str, Any]]) -> list[str]:
    """One distinct file name per report, without extension, in report order.

    Different trace ids can clean up to the same name ("a/b" and "a:b"), differ only in case or
    Unicode composition, or be repeated across input files. Later ones get "-2", "-3" and so on, so
    no report in a run overwrites another. A later run into the same directory does replace files
    of the same name. The full trace id is always inside the report.
    """
    used: set[str] = set()
    last_number: dict[str, int] = {}  # where to resume, so many equal names do not take quadratic time
    stems: list[str] = []
    for report in reports:
        clean = "".join(c if c.isalnum() or c in "-_." else "_" for c in report["execution_overview"]["trace_id"])
        clean = _WINDOWS_DEVICE.sub(r"\1_", clean)
        # Cut by bytes, not characters: "ignore" drops a character that the cut splits.
        base = stem = clean.encode("utf-8")[:_MAX_NAME_BYTES].decode("utf-8", "ignore")
        base_key = _same_file_key(base)
        number = last_number.get(base_key, 1)
        while _same_file_key(stem) in used:  # also skips a suffix that is another trace's real name
            number += 1
            stem = f"{base}-{number}"
        last_number[base_key] = number
        used.add(_same_file_key(stem))
        stems.append(stem)
    return stems


def _write_per_trace(reports: list[dict[str, Any]], directory: Path, fmt: str, settings: Settings, args: argparse.Namespace) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    suffix = {"text": "txt", "json": "json", "markdown": "md", "html": "html", "sarif": "sarif", "github": "txt"}[fmt]
    for report, name in zip(reports, _file_stems(reports), strict=True):
        if fmt == "json":
            body = json_text(report)
        elif fmt == "markdown":
            body = render_markdown(report)
        elif fmt == "html":
            body = render_html(report)
        elif fmt == "sarif":
            body = json_text(render_sarif([report], __version__))
        elif fmt == "github":
            body = render_github_annotations([report])
        else:
            body = render_text(report, verbose=args.verbose)
        (directory / f"{name}.{suffix}").write_text(body + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(reports)} report(s) to {directory}", file=sys.stderr)


# A log that changed this recently may belong to a session that is still running.
_RUNNING_SECONDS = 300
_MAX_SESSION_BYTES = 1_000_000_000


def cmd_claude_code(args: argparse.Namespace) -> int:
    settings = _settings(args)
    places = [(Path(args.logs).expanduser(), "the folder given with --logs")] if args.logs else log_folders()
    files, unreadable = find_sessions([path for path, _ in places], args.project)
    looked = " and ".join(dict.fromkeys(label for _, label in places))
    if not files:
        if unreadable:
            raise CliError(f"could not read the Claude Code logs in {looked}. Check the folder's permissions.")
        if args.project is not None and find_sessions([path for path, _ in places])[0]:
            raise CliError(f"no Claude Code logs for that project in {looked}. Give the folder that Claude Code was started in.")
        raise CliError(
            f"no Claude Code logs found. Looked in {looked}. If they are elsewhere, use --logs FOLDER or set "
            "CLAUDE_CONFIG_DIR. Sessions on the web leave no logs on this computer."
        )
    summary = Summary()
    summary.skipped["could not be read"] = unreadable
    loader_log = logging.getLogger("agent_efficiency_inspector.ingestion.loader")
    level = loader_log.level
    loader_log.setLevel(logging.CRITICAL)  # its records hold paths, and folder names reveal projects
    try:
        for file in files:
            if summary.sessions >= args.last:
                break
            if file.size > _MAX_SESSION_BYTES:
                summary.skipped["larger than 1 GB (analyze them one at a time)"] += 1
                continue
            try:
                batch = analyze_path(file.path, settings, adapter="claude-code")
            except (IngestError, OSError, MemoryError):
                summary.skipped["could not be read"] += 1
                continue
            running = time.time() - file.modified < _RUNNING_SECONDS or UNFINISHED_LINE in batch.quality.notes
            for analysis in batch.analyses:
                if not analysis.ctx.llm_calls:
                    continue
                end = build_report(analysis, settings)["execution_overview"]["errors"]["ended_on_error"]
                summary.add(analysis, ended_on_error=end["error_type"] if end and end["kind"] == "http_request" else None, running=running)
    finally:
        loader_log.setLevel(level)
    if not summary.sessions:
        left_out = "; ".join(f"{n} {why}" for why, n in summary.skipped.items() if n)
        raise CliError(f"found {len(files)} Claude Code log(s), but none with a model call" + (f" ({left_out})" if left_out else ""))
    _emit(render_claude_code(summary), args.output)
    return EXIT_OK


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def cmd_compare(args: argparse.Namespace) -> int:
    settings = _settings(args)
    baseline, _ = _collect([args.baseline], settings, args)
    optimized, _ = _collect([args.optimized], settings, args)
    result = compare_runs(baseline, optimized)
    if args.format == "json":
        text = json_text(result)
    elif args.format == "markdown":
        text = render_compare_markdown(result)
    else:
        text = render_compare_text(result)
    _emit(text, args.output)
    return EXIT_OK


def cmd_rules(args: argparse.Namespace) -> int:
    if args.rules_command == "show":
        rule = RULES.get(args.rule_id.upper())
        if rule is None:
            raise CliError(f"unknown rule '{args.rule_id}'. Known: {', '.join(RULES)}")
        print(json.dumps(rule.describe(), indent=2))
        return EXIT_OK
    if args.format == "json":
        print(json.dumps([r.describe() for r in RULES.values()], indent=2))
        return EXIT_OK
    print(f"{'ID':8} {'Severity':9} Name / required telemetry")
    for rule in RULES.values():
        print(f"{rule.rule_id:8} {rule.severity:9} {rule.name}")
        print(f"{'':18}{rule.description}")
        print(f"{'':18}needs: {'; '.join(rule.required_telemetry)}")
        print(f"{'':18}thresholds: {', '.join(f'{k}={v}' for k, v in rule.defaults.items())}")
    return EXIT_OK


def cmd_config(args: argparse.Namespace) -> int:
    if args.config_command == "default":
        sys.stdout.write(default_config_text())
        return EXIT_OK
    if args.config_command == "pricing-example":
        sys.stdout.write(example_pricing_text())
        return EXIT_OK
    # validate
    paths = [Path(p) for p in args.files] if args.files else []
    if not paths:
        from ..config.settings import discover_config

        found = discover_config()
        if found is None:
            print("no configuration file given or found; the built-in defaults are valid.")
            return EXIT_OK
        paths = [found]
    failed = False
    for path in paths:
        try:
            data = load_mapping(path)
        except ConfigError as exc:
            print(f"{path}: INVALID\n  - " + "\n  - ".join(exc.errors))
            failed = True
            continue
        errors = validate_config(data)
        if errors:
            failed = True
            print(f"{path}: INVALID\n  - " + "\n  - ".join(errors))
        else:
            models = len(data.get("pricing") or {})
            print(f"{path}: OK ({len(data.get('rules') or {})} rule override(s), {models} pricing provider(s))")
    return EXIT_ERROR if failed else EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    """Check trace files against the event schema without running the detectors."""
    from ..adapters import detect_adapter, get_adapter
    from ..ingestion.loader import iter_trace_files, read_documents
    from ..normalization import DataQuality

    validator = SchemaValidator("event")
    bad = total = 0
    for root in args.paths:
        for file_path in iter_trace_files(Path(root)):
            quality = DataQuality()
            try:
                doc = read_documents(file_path, quality)
                adapter = get_adapter(args.adapter) if args.adapter else detect_adapter(doc)
            except (IngestError, KeyError) as exc:
                print(f"{file_path}: cannot read ({exc})")
                bad += 1
                continue
            if adapter is None:
                print(f"{file_path}: unrecognized format")
                bad += 1
                continue
            count = invalid = 0
            for raw in adapter.to_raw_events(doc):
                count += 1
                errors = validator.errors(raw)
                if errors:
                    invalid += 1
                    if invalid <= 3:
                        print(neutralize_ci_commands(f"{file_path}: span {raw.get('span_id', '?')!r}: {errors[0]}"))
            total += count
            bad += invalid
            print(f"{file_path}: {adapter.name}, {count} event(s), {invalid} invalid")
    print(f"checked {total} event(s), {bad} problem(s)")
    return EXIT_ERROR if bad else EXIT_OK


def cmd_dashboard(args: argparse.Namespace) -> int:
    settings = _settings(args)
    analyses, _ = _collect(args.paths, settings, args)
    when = _timestamp(args)
    reports = [build_report(a, settings, generated_at=when) for a in analyses]
    _emit(render_dashboard(reports), args.output)
    return EXIT_OK


def cmd_schema(args: argparse.Namespace) -> int:
    target = Path(args.out)
    target.mkdir(parents=True, exist_ok=True)
    for name, filename in SCHEMA_FILES.items():
        (target / filename).write_text(json.dumps(load_schema(name), indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(SCHEMA_FILES)} schema(s) to {target}")
    return EXIT_OK


def cmd_monitor(args: argparse.Namespace) -> int:
    settings = _settings(args)
    sinks: list[Any] = [StdoutSink()]
    if args.alerts_jsonl:
        sinks.append(JsonlSink(args.alerts_jsonl))
    monitor = LiveMonitor(settings, sinks=sinks)
    report_dir = Path(args.report_dir) if args.report_dir else None

    if args.replay:
        results = ingest_path(args.replay, monitor.pipeline, args.adapter)
        raw_events = [e.to_dict() for r in results for b in r.traces for e in b.events]
        print(f"replaying {len(raw_events)} event(s) from {args.replay} through the live monitor", file=sys.stderr)
        replay(monitor, raw_events, batch_size=args.batch_size)
        _finish_monitor(monitor, settings, report_dir)
        return EXIT_OK

    host, port = parse_endpoint(args.endpoint)
    try:
        receiver = OtlpReceiver(monitor, host, port, allow_remote=args.allow_remote)
    except (ValueError, OSError) as exc:
        raise CliError(str(exc)) from exc
    receiver.start()
    shown_host, shown_port = receiver.address
    print(f"listening for OTLP/JSON on http://{shown_host}:{shown_port}/v1/traces (Ctrl+C to stop)", file=sys.stderr)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    deadline = time.monotonic() + args.duration if args.duration else None
    try:
        while not stop.wait(1.0):
            monitor.sweep()
            if deadline is not None and time.monotonic() >= deadline:
                break
    finally:
        receiver.stop()
    _finish_monitor(monitor, settings, report_dir)
    return EXIT_OK


def _finish_monitor(monitor: LiveMonitor, settings: Settings, report_dir: Path | None) -> None:
    analyses = monitor.finalize_all()
    reports = [build_report(a, settings) for a in analyses]
    confirmed = sum(1 for r in reports for f in r["findings"] if f["status"] == "confirmed")
    provisional = sum(1 for r in reports for f in r["findings"] if f["status"] == "provisional")
    print(f"finalized {len(reports)} trace(s): {confirmed} confirmed, {provisional} provisional finding(s), {monitor.alerts_emitted} alert(s) sent", file=sys.stderr)
    if report_dir is not None:
        report_dir.mkdir(parents=True, exist_ok=True)
        for report, name in zip(reports, _file_stems(reports), strict=True):
            (report_dir / f"{name}.json").write_text(json_text(report) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {len(reports)} report(s) to {report_dir}", file=sys.stderr)


# ---- parser ---------------------------------------------------------------------------------
def _common(parser: argparse.ArgumentParser, *, adapter: bool = True) -> None:
    parser.add_argument("--config", help="configuration file (default: ./agent-efficiency-inspector.yaml if present)")
    parser.add_argument("--pricing", help="pricing catalog (YAML or JSON); without one, tokens are reported and no cost is calculated")
    if adapter:
        parser.add_argument("--adapter", help="force a source adapter instead of auto-detecting (canonical, otlp-json, openai-agents, claude-code)")
        parser.add_argument("--no-validate", action="store_true", help="skip per-event JSON Schema validation (faster on huge traces)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-efficiency-inspector",
        description="Deterministic analysis of wasted tokens, retries and loops in AI agent traces. No LLM is used.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--log-level", choices=("debug", "info", "warning", "error"), default="warning", help="diagnostic logging to stderr (default warning)")
    parser.add_argument("--log-format", choices=("text", "json"), default="text", help="log line format; json is one object per line")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("claude-code", help="check your newest Claude Code sessions; needs no path")
    p.add_argument("--last", type=_positive, default=20, metavar="N", help="how many of the newest sessions to check (default 20)")
    p.add_argument("--project", metavar="FOLDER", help="only sessions started in this folder, for example --project .")
    p.add_argument("--logs", metavar="FOLDER", help="where the logs are, if not in ~/.claude/projects")
    p.add_argument("-o", "--output", help="write the report to a file instead of stdout")
    p.add_argument("--config", help="configuration file (default: ./agent-efficiency-inspector.yaml if present)")
    p.set_defaults(func=cmd_claude_code)

    p = sub.add_parser("analyze", help="analyze one or more trace files or directories")
    p.add_argument("paths", nargs="+", help="trace file(s) (.json, .jsonl) or directories")
    p.add_argument("--format", choices=FORMATS, default="text")
    p.add_argument("-o", "--output", help="write the report to a file instead of stdout")
    p.add_argument("--output-dir", help="write one report file per trace into this directory")
    p.add_argument("--min-severity", choices=SEVERITIES, help="hide findings below this severity")
    p.add_argument("--fail-on", choices=SEVERITIES, help="exit with status 1 if a finding at or above this severity exists (for CI)")
    p.add_argument("--verbose", action="store_true", help="include confidence factors and baselines in text output")
    p.add_argument("--generated-at", help="fixed ISO timestamp for reproducible reports")
    _common(p)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("compare", help="compare a baseline trace with an optimized trace")
    p.add_argument("baseline")
    p.add_argument("optimized")
    p.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    p.add_argument("-o", "--output")
    _common(p)
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("rules", help="list or describe detection rules")
    rsub = p.add_subparsers(dest="rules_command", required=True)
    rl = rsub.add_parser("list", help="list every rule with thresholds and required telemetry")
    rl.add_argument("--format", choices=("text", "json"), default="text")
    rs = rsub.add_parser("show", help="show one rule in full")
    rs.add_argument("rule_id")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("config", help="validate or print configuration")
    csub = p.add_subparsers(dest="config_command", required=True)
    cv = csub.add_parser("validate", help="validate configuration files (default: ./agent-efficiency-inspector.yaml)")
    cv.add_argument("files", nargs="*")
    csub.add_parser("default", help="print the annotated default configuration")
    csub.add_parser("pricing-example", help="print an example pricing catalog (illustrative prices)")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("validate", help="check trace files against the event schema (no analysis)")
    p.add_argument("paths", nargs="+")
    p.add_argument("--adapter")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("dashboard", help="build a self-contained HTML dashboard from traces")
    p.add_argument("paths", nargs="+")
    p.add_argument("-o", "--output", default="dashboard.html")
    p.add_argument("--generated-at")
    _common(p)
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("monitor", help="live monitoring: receive OTLP/JSON, detect loops, raise alerts")
    p.add_argument("--endpoint", default="localhost:4318", help="host:port to listen on (default localhost:4318)")
    p.add_argument("--allow-remote", action="store_true", help="allow binding to a non-loopback address")
    p.add_argument("--replay", help="instead of listening, replay a trace file through the live engine")
    p.add_argument("--batch-size", type=int, default=1, help="events per ingest call when replaying")
    p.add_argument("--alerts-jsonl", help="also append alerts to this JSONL file")
    p.add_argument("--report-dir", help="write final JSON reports here on shutdown")
    p.add_argument("--duration", type=float, help="stop after this many seconds (useful in tests and CI)")
    _common(p)
    p.set_defaults(func=cmd_monitor)

    p = sub.add_parser("schema", help="export the bundled JSON Schemas")
    p.add_argument("--out", default="schemas")
    p.set_defaults(func=cmd_schema)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level, args.log_format)
    try:
        return int(args.func(args))
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except IngestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except BrokenPipeError:
        return EXIT_OK


__all__ = ["build_parser", "main"]
