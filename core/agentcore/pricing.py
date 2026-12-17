from __future__ import annotations

from datetime import datetime, timezone

# USD per 1M tokens at peak: (cache hit input, cache miss input, output).
# Off-peak is half price.
PEAK_PRICES = {
    "deepseek-flash": (0.006, 0.30, 1.20),
    "deepseek-v4-pro": (0.022, 0.66, 1.98),
}
_FALLBACK = PEAK_PRICES["deepseek-flash"]


def is_peak(now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if now.weekday() >= 5:
        return False
    return 1 <= now.hour < 4 or 6 <= now.hour < 10


def cost_usd(
    model: str,
    cache_hit: int,
    cache_miss: int,
    output: int,
    now: datetime | None = None,
) -> float:
    hit, miss, out = PEAK_PRICES.get(model, _FALLBACK)
    factor = 1.0 if is_peak(now) else 0.5
    return (hit * cache_hit + miss * cache_miss + out * output) * factor / 1_000_000
