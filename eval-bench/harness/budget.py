"""Budget reservations for cloud calls whose usage or price is unavailable."""

import tomllib
from functools import cache

from harness.paths import AGENT_CORE_DIR


@cache
def model_rates():
    with (AGENT_CORE_DIR / "src/handiwork_core/vlm/pricing.toml").open("rb") as pricing:
        return tomllib.load(pricing)["models"]


def unknown_call_bound(model):
    rates = model_rates()

    def bound(pair):
        input_rate, output_rate = pair
        return (8_000 * input_rate + 16_000 * output_rate) / 1_000_000

    if model in rates:
        return bound(rates[model])
    # An unlisted model uses the most expensive configured reservation.
    return max(bound(pair) for pair in rates.values())
