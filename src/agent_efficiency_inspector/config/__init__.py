"""Configuration."""

from importlib import resources

from .settings import (
    AnalysisSettings,
    ConfigError,
    MonitorSettings,
    ReportingSettings,
    Settings,
    discover_config,
    load_mapping,
    validate_config,
)


def default_config_text() -> str:
    return (resources.files(__package__) / "default_config.yaml").read_text(encoding="utf-8")


def example_pricing_text() -> str:
    return (resources.files(__package__) / "pricing.example.yaml").read_text(encoding="utf-8")


__all__ = [
    "AnalysisSettings",
    "ConfigError",
    "MonitorSettings",
    "ReportingSettings",
    "Settings",
    "default_config_text",
    "discover_config",
    "example_pricing_text",
    "load_mapping",
    "validate_config",
]
