"""Anthropic's list prices for input tokens, used only to weigh kinds of input against each other.

Read from https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-20. No amount of money
is reported from these: list prices change, and discounts and subscriptions are not visible in a log.
A cache write costs 1.25 times the input price for five minutes and 2 times for one hour on every
model. The price of a cache read differs: from 0.025 to 0.1 times.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..schema.models import CanonicalEvent

WRITE_5M, WRITE_1H = 1.25, 2.0

# model: (input, cache read), in USD per million tokens
_PRICES: dict[str, tuple[float, float]] = {
    "fable-5-2": (8, 0.20), "mythos-5-2": (8, 0.20),
    "fable-5-1": (10, 0.25), "mythos-5-1": (10, 0.25),
    "fable-5": (10, 1.0), "mythos-5": (10, 1.0),
    "opus-5-5": (4, 0.20), "opus-5": (5, 0.50),
    "opus-4-8": (5, 0.50), "opus-4-7": (5, 0.50), "opus-4-6": (5, 0.50), "opus-4-5": (5, 0.50),
    "opus-4-1": (15, 1.50), "opus-4": (15, 1.50),
    "sonnet-5-5": (2, 0.10), "sonnet-5": (2, 0.20),
    "sonnet-4-6": (3, 0.30), "sonnet-4-5": (3, 0.30), "sonnet-4": (3, 0.30),
    "haiku-5-5": (0.10, 0.01), "haiku-4-5": (1, 0.10),
}
_HAIKU_5_5_LONG = (0.50, 0.05)  # prompts over 100,000 tokens
# The lookahead keeps a release date, as in claude-opus-4-20250514, from being read as a version.
_MODEL = re.compile(r"claude-(fable|mythos|opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?(?!\d)")


@dataclass(frozen=True)
class InputCost:
    """Relative cost of one call's input, by kind."""

    new: float
    read: float
    written: float
    extra_per_rebuilt_token: float  # writing a token to the cache instead of reading it

    @property
    def total(self) -> float:
        return self.new + self.read + self.written


def input_cost(call: CanonicalEvent) -> InputCost | None:
    """None when the model's price is not listed here or the input is unknown."""
    match = _MODEL.search(call.model_name or "")
    if match is None or call.input_tokens is None:
        return None
    key = "-".join(part for part in match.groups() if part)
    prices = _PRICES.get(key)
    if prices is None:
        return None
    if key == "haiku-5-5" and call.input_tokens > 100_000:
        prices = _HAIKU_5_5_LONG
    base, read_price = prices
    read, written = call.cached_input_tokens or 0, call.cache_write_input_tokens or 0
    write_price = base * (WRITE_1H if call.attributes.get("cache_ttl_seconds") == 3600 else WRITE_5M)
    return InputCost(
        new=base * max(0, call.input_tokens - read - written),
        read=read_price * read,
        written=write_price * written,
        extra_per_rebuilt_token=write_price - read_price,
    )
