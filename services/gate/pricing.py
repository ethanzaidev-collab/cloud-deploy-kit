"""What a model call costs, in whole nano-dollars (1 USD = 1,000,000,000), so sums never round.

Prices: https://platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-25.
A model that is not listed here cannot be called, because its cost could not be bounded.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

NANO = 1_000_000_000

# Haiku 5.5 costs five times as much above this prompt size. The gate refuses such prompts
# (see config.MAX_BODY_CEILING), so only the lower tier is listed.
LONG_PROMPT_TOKENS = 100_000


@dataclass(frozen=True)
class Price:
    """Nano-dollars per token."""

    input: int
    output: int
    cache_write: int  # the dearer one-hour rate, used for any cache write
    cache_read: int


PRICES: dict[str, Price] = {
    "claude-sonnet-5-6": Price(input=2_000, output=10_000, cache_write=4_000, cache_read=100),
    "claude-haiku-5-5": Price(input=100, output=500, cache_write=200, cache_read=10),
}


def worst_case(price: Price, body_bytes: int, max_tokens: int) -> int:
    """The most one call can cost.

    A token covers at least one byte of text, so the size of the request in bytes is an upper
    bound for its text tokens. The margin covers what the provider adds around the messages.
    """
    return (body_bytes + 1_000) * price.input + max_tokens * price.output


def actual_cost(price: Price, usage: Any) -> int | None:
    """The cost of a finished call from the provider's own count, or None if the count is unusable."""
    if not isinstance(usage, Mapping):
        return None
    counts = []
    for key, needed in (
        ("input_tokens", True),
        ("output_tokens", True),
        ("cache_creation_input_tokens", False),
        ("cache_read_input_tokens", False),
    ):
        value = usage.get(key)
        if value is None and not needed:
            value = 0
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        counts.append(value)
    fresh, output, written, read = counts
    return fresh * price.input + output * price.output + written * price.cache_write + read * price.cache_read


def nano(usd: str) -> int:
    """A dollar amount from the configuration. Anything unclear is an error, never "no limit"."""
    try:
        amount = Decimal(usd.strip())
    except (InvalidOperation, AttributeError) as err:
        raise ValueError(f"not an amount in USD: {usd!r}") from err
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"an amount in USD must be zero or more: {usd!r}")
    return int((amount * NANO).to_integral_value(ROUND_DOWN))
