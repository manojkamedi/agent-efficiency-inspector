"""Pricing catalog and cost calculation.

No price is built into the engine. A catalog is supplied by the user (YAML or JSON):

    pricing:
      example_provider:
        example_model:                      # a mapping, or a list of mappings for history
          input_per_million: 2.00
          output_per_million: 8.00
          cached_input_per_million: 0.50    # optional; falls back to the input price
          cache_write_per_million: 2.50     # optional; falls back to the input price
          currency: USD
          effective_from: "2026-01-01"      # optional
          effective_to: "2026-06-30"        # optional
    pricing_version: "2026-01-example"
    pricing_source: "internal rate card"

Cost rules (documented in docs/token-accounting.md):

* ``input_tokens`` is the total input. Cached and cache-write tokens are subsets, so the
  uncached remainder is billed at the input rate and nothing is counted twice.
* Reasoning tokens are reported as a subset of output tokens by the providers this tool
  understands, so they are not billed again.
* Unknown usage yields no cost. A monetary amount is never invented.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

MILLION = Decimal(1_000_000)
_PRICE_KEYS = (
    "input_per_million",
    "output_per_million",
    "cached_input_per_million",
    "cache_write_per_million",
)


class PricingError(ValueError):
    """The pricing catalog is malformed."""


@dataclass(frozen=True)
class PriceEntry:
    input_per_million: Decimal
    output_per_million: Decimal
    cached_input_per_million: Decimal | None = None
    cache_write_per_million: Decimal | None = None
    currency: str = "USD"
    effective_from: date | None = None
    effective_to: date | None = None


@dataclass
class PriceLookup:
    entry: PriceEntry | None
    provider: str | None = None
    model: str | None = None
    note: str | None = None


@dataclass
class CostResult:
    total: Decimal
    input_cost: Decimal
    cached_cost: Decimal
    cache_write_cost: Decimal
    output_cost: Decimal
    currency: str
    complete: bool
    assumptions: list[str] = field(default_factory=list)


def _decimal(value: Any, where: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise PricingError(f"{where}: expected a number, got {value!r}")
    try:
        number = Decimal(str(value))
    except Exception as exc:
        raise PricingError(f"{where}: expected a number, got {value!r}") from exc
    if number < 0 or not number.is_finite():
        raise PricingError(f"{where}: price must be a finite, non-negative number")
    return number


def _date(value: Any, where: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise PricingError(f"{where}: expected an ISO date (YYYY-MM-DD), got {value!r}") from exc


def _entry(data: Mapping[str, Any], where: str) -> PriceEntry:
    for required in ("input_per_million", "output_per_million"):
        if required not in data:
            raise PricingError(f"{where}: missing '{required}'")
    unknown = set(data) - set(_PRICE_KEYS) - {"currency", "effective_from", "effective_to", "source"}
    if unknown:
        raise PricingError(f"{where}: unknown key(s) {sorted(unknown)}")
    optional = {
        key: _decimal(data[key], f"{where}.{key}") for key in _PRICE_KEYS[2:] if data.get(key) is not None
    }
    return PriceEntry(
        input_per_million=_decimal(data["input_per_million"], f"{where}.input_per_million"),
        output_per_million=_decimal(data["output_per_million"], f"{where}.output_per_million"),
        cached_input_per_million=optional.get("cached_input_per_million"),
        cache_write_per_million=optional.get("cache_write_per_million"),
        currency=str(data.get("currency", "USD")).upper(),
        effective_from=_date(data.get("effective_from"), f"{where}.effective_from"),
        effective_to=_date(data.get("effective_to"), f"{where}.effective_to"),
    )


class PricingCatalog:
    def __init__(
        self,
        entries: dict[tuple[str, str], list[PriceEntry]],
        *,
        version: str | None = None,
        source: str | None = None,
        aliases: Mapping[str, str] | None = None,
    ) -> None:
        self.entries = {
            key: sorted(vals, key=lambda e: e.effective_from or date.min)
            for key, vals in entries.items()
        }
        self.version = version
        self.source = source
        self.aliases = {k.lower(): v.lower() for k, v in (aliases or {}).items()}

    # ---- loading ------------------------------------------------------------------
    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PricingCatalog:
        """Accepts a config-style mapping with a ``pricing`` key, or the pricing mapping itself."""
        body = data.get("pricing", data) if isinstance(data, Mapping) else None
        if not isinstance(body, Mapping):
            raise PricingError("pricing must be a mapping of provider -> model -> prices")
        entries: dict[tuple[str, str], list[PriceEntry]] = {}
        for provider, models in body.items():
            if not isinstance(models, Mapping):
                raise PricingError(f"pricing.{provider}: expected a mapping of models")
            for model, spec in models.items():
                where = f"pricing.{provider}.{model}"
                items = spec if isinstance(spec, list) else [spec]
                parsed = []
                for index, item in enumerate(items):
                    if not isinstance(item, Mapping):
                        raise PricingError(f"{where}: expected a mapping of prices")
                    parsed.append(_entry(item, f"{where}[{index}]" if isinstance(spec, list) else where))
                entries[(str(provider).lower(), str(model).lower())] = parsed
        top = data if "pricing" in data else {}
        return cls(
            entries,
            version=str(top["pricing_version"]) if top.get("pricing_version") else None,
            source=str(top["pricing_source"]) if top.get("pricing_source") else None,
            aliases=top.get("pricing_aliases") or {},
        )

    @classmethod
    def from_file(cls, path: str | Path) -> PricingCatalog:
        text = Path(path).read_text(encoding="utf-8-sig")
        try:
            data = yaml.safe_load(text)  # JSON is valid YAML
        except yaml.YAMLError as exc:
            raise PricingError(f"{path}: invalid YAML/JSON: {exc}") from exc
        if not isinstance(data, Mapping):
            raise PricingError(f"{path}: expected a mapping at the top level")
        return cls.from_mapping(data)

    # ---- lookup -------------------------------------------------------------------
    def _candidates(self, provider: str | None, model: str) -> list[tuple[str, str]]:
        def matches(key_model: str) -> bool:
            return model == key_model or model.startswith(key_model + "-") or model.startswith(key_model + "@")

        found = [
            key
            for key in self.entries
            if (provider is None or key[0] == provider) and matches(key[1])
        ]
        exact = [k for k in found if k[1] == model]
        if exact:
            return exact
        if found:
            longest = max(len(k[1]) for k in found)
            return [k for k in found if len(k[1]) == longest]
        return []

    def lookup(self, provider: str | None, model: str | None, when: datetime | date | None = None) -> PriceLookup:
        if not model:
            return PriceLookup(None, provider, model, "model name unknown")
        provider_key = provider.lower() if provider else None
        model_key = self.aliases.get(model.lower(), model.lower())
        keys = self._candidates(provider_key, model_key)
        if not keys:
            where = f"{provider_key}/{model_key}" if provider_key else model_key
            return PriceLookup(None, provider, model, f"no pricing configured for {where}")
        if len(keys) > 1:
            return PriceLookup(
                None, provider, model, f"model '{model_key}' matches several providers; set model_provider"
            )
        key = keys[0]
        day = when.date() if isinstance(when, datetime) else when
        usable = [
            e
            for e in self.entries[key]
            if day is None
            or (
                (e.effective_from is None or e.effective_from <= day)
                and (e.effective_to is None or day <= e.effective_to)
            )
        ]
        if not usable:
            return PriceLookup(None, key[0], key[1], f"no price for {key[0]}/{key[1]} effective on {day}")
        return PriceLookup(usable[-1], key[0], key[1], None)

    # ---- calculation --------------------------------------------------------------
    @staticmethod
    def price(
        entry: PriceEntry,
        input_tokens: int | None,
        output_tokens: int | None,
        cached_tokens: int | None = None,
        cache_write_tokens: int | None = None,
    ) -> CostResult | None:
        """Cost of one call. Returns None if neither input nor output is known."""
        if input_tokens is None and output_tokens is None:
            return None
        assumptions: list[str] = []
        zero = Decimal(0)
        input_cost = cached_cost = write_cost = zero
        if input_tokens is not None:
            cached = cached_tokens or 0
            written = cache_write_tokens or 0
            uncached = max(input_tokens - cached - written, 0)
            cached_rate = entry.cached_input_per_million
            if cached_rate is None and cached:
                cached_rate = entry.input_per_million
                assumptions.append("cached_input_per_million not configured: cached tokens billed at the input rate")
            write_rate = entry.cache_write_per_million
            if write_rate is None and written:
                write_rate = entry.input_per_million
                assumptions.append("cache_write_per_million not configured: cache writes billed at the input rate")
            input_cost = Decimal(uncached) * entry.input_per_million / MILLION
            cached_cost = Decimal(cached) * (cached_rate or zero) / MILLION
            write_cost = Decimal(written) * (write_rate or zero) / MILLION
        output_cost = (
            Decimal(output_tokens) * entry.output_per_million / MILLION if output_tokens is not None else zero
        )
        complete = input_tokens is not None and output_tokens is not None
        if not complete:
            assumptions.append("usage partially unknown: cost covers the known side only")
        return CostResult(
            total=input_cost + cached_cost + write_cost + output_cost,
            input_cost=input_cost,
            cached_cost=cached_cost,
            cache_write_cost=write_cost,
            output_cost=output_cost,
            currency=entry.currency,
            complete=complete,
            assumptions=assumptions,
        )

    def describe(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "source": self.source,
            "models": sorted(f"{p}/{m}" for p, m in self.entries),
        }
