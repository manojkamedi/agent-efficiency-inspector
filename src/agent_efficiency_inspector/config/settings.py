"""Configuration loading and validation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..accounting.pricing import PricingCatalog, PricingError
from ..normalization.normalizer import NormalizerConfig
from ..schema.validation import SchemaValidator
from ..scoring.replay import DEFAULT_REPLAY_KINDS

CONFIG_FILENAMES = ("agent-efficiency-inspector.yaml", "agent-efficiency-inspector.yml", "agent-efficiency-inspector.json")


class ConfigError(ValueError):
    """The configuration is invalid. ``errors`` lists every problem found."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class ReportingSettings:
    max_span_ids_per_finding: int = 60
    show_fingerprints: bool = True


@dataclass
class MonitorSettings:
    eval_every_n_events: int = 5
    idle_timeout_seconds: float = 120.0
    retention_seconds: float = 3600.0
    max_traces: int = 500
    max_events_per_trace: int = 20000


@dataclass
class AnalysisSettings:
    severity_escalation_ratio: float = 0.4
    replay_kinds: tuple[str, ...] = DEFAULT_REPLAY_KINDS


@dataclass
class Settings:
    normalizer: NormalizerConfig = field(default_factory=NormalizerConfig)
    rule_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    pricing: PricingCatalog | None = None
    reporting: ReportingSettings = field(default_factory=ReportingSettings)
    monitor: MonitorSettings = field(default_factory=MonitorSettings)
    analysis: AnalysisSettings = field(default_factory=AnalysisSettings)
    source_path: Path | None = None

    # ---- construction ----------------------------------------------------------------
    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], source_path: Path | None = None) -> Settings:
        errors = validate_config(data)
        if errors:
            raise ConfigError(errors)
        pricing = PricingCatalog.from_mapping(data) if data.get("pricing") else None
        reporting = ReportingSettings(**{k: v for k, v in (data.get("reporting") or {}).items()})
        monitor = MonitorSettings(**{k: v for k, v in (data.get("monitor") or {}).items()})
        analysis_data = dict(data.get("analysis") or {})
        if "replay_kinds" in analysis_data:
            analysis_data["replay_kinds"] = tuple(analysis_data["replay_kinds"])
        return cls(
            normalizer=NormalizerConfig.from_mapping(data.get("normalization")),
            rule_overrides={k: dict(v) for k, v in (data.get("rules") or {}).items()},
            pricing=pricing,
            reporting=reporting,
            monitor=monitor,
            analysis=AnalysisSettings(**analysis_data),
            source_path=source_path,
        )

    @classmethod
    def load(cls, path: str | Path | None = None, *, pricing_path: str | Path | None = None) -> Settings:
        """Load a config file (or discover one in the working directory), then an optional
        separate pricing file that overrides the config's pricing section."""
        config_path = Path(path) if path else discover_config()
        data: dict[str, Any] = {}
        if config_path is not None:
            data = load_mapping(config_path)
        settings = cls.from_mapping(data, config_path)
        if pricing_path:
            try:
                settings.pricing = PricingCatalog.from_file(pricing_path)
            except PricingError as exc:
                raise ConfigError([str(exc)]) from exc
        return settings

    def rule_config(self, rule_id: str) -> dict[str, Any]:
        return self.rule_overrides.get(rule_id, {})


def discover_config(start: Path | None = None) -> Path | None:
    base = start or Path.cwd()
    for name in CONFIG_FILENAMES:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return None


def load_mapping(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError([f"{path}: cannot read file: {exc}"]) from exc
    try:
        data = yaml.safe_load(text)  # JSON is a subset of YAML
    except yaml.YAMLError as exc:
        raise ConfigError([f"{path}: invalid YAML/JSON: {exc}"]) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError([f"{path}: expected a mapping at the top level"])
    return data


def _type_matches(default: Any, value: Any) -> bool:
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, (list, tuple)):
        return isinstance(value, list)
    if isinstance(default, dict):
        return isinstance(value, dict)
    if isinstance(default, str):
        return isinstance(value, str)
    return True


def validate_config(data: Mapping[str, Any]) -> list[str]:
    """Return every problem found; an empty list means the config is valid."""
    from ..detectors.registry import RULES  # local import: detectors do not depend on config

    errors = [f"config {e}" for e in SchemaValidator("config").errors(dict(data))]
    for rule_id, overrides in (data.get("rules") or {}).items():
        rule = RULES.get(rule_id) if isinstance(rule_id, str) else None
        if rule is None:
            if isinstance(rule_id, str) and rule_id.startswith("AEI-"):
                errors.append(f"rules.{rule_id}: unknown rule id (see 'agent-efficiency-inspector rules list')")
            continue
        if not isinstance(overrides, Mapping):
            continue
        allowed = set(rule.defaults) | {"enabled", "severity"}
        for key, value in overrides.items():
            if key not in allowed:
                errors.append(f"rules.{rule_id}.{key}: unknown threshold (allowed: {', '.join(sorted(allowed))})")
            elif key in rule.defaults and not _type_matches(rule.defaults[key], value):
                errors.append(
                    f"rules.{rule_id}.{key}: expected {type(rule.defaults[key]).__name__}, got {type(value).__name__}"
                )
    if data.get("pricing"):
        try:
            PricingCatalog.from_mapping(data)
        except PricingError as exc:
            errors.append(str(exc))
    return errors
