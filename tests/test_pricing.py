"""What a metered call costs, and why the floor must not decide it.

These are the properties that were wrong. The credit used to be $0.01, which is coarser
than a whole LLM call, so `Price.minimum` set the price of every one of them and the token
rate never applied: 415 real calls billed 830 credits against rates worth 25. Each test
below fails if that shape comes back, whether through a coarser credit, a thinner rate, or
a minimum quietly doing a markup's job.

No database, no API key: this runs on a bare checkout.
"""

from __future__ import annotations

import pytest

from core.billing import pricing

# What the vendors charge, per million tokens. The rates under test are derived from these.
VENDOR_USD_PER_1M = {
    ("openai", "input_tokens"): 0.20,
    ("openai", "output_tokens"): 1.20,
    ("anthropic", "input_tokens"): 3.00,
    ("anthropic", "output_tokens"): 15.00,
}


@pytest.mark.parametrize(("identity", "usd_per_1m"), sorted(VENDOR_USD_PER_1M.items()))
def test_token_rates_carry_the_margin(identity: tuple[str, str], usd_per_1m: float) -> None:
    """Margin lives in the rate, where it scales with what a call consumes."""
    price = pricing.PRICES[identity]
    billed_per_1k = price.credits_per_unit * pricing.CREDIT_USD
    assert billed_per_1k == pytest.approx(usd_per_1m * pricing.LLM_MARGIN / 1000)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_typical_call_is_priced_by_its_tokens_not_by_the_floor(provider: str) -> None:
    """The regression. A 2k-in/250-out call must cost far more than the minimum.

    If this fails, the credit has become too coarse for the smallest thing being metered
    and `minimum` is silently setting prices again.
    """
    input_units, output_units = pricing.TYPICAL_CALL_UNITS
    input_price = pricing.PRICES[(provider, "input_tokens")]
    output_price = pricing.PRICES[(provider, "output_tokens")]

    charged = pricing.credits_for_price(input_price, input_units) + pricing.credits_for_price(
        output_price, output_units
    )
    floor = input_price.minimum + output_price.minimum

    assert charged > floor * 10, "the minimum, not the rate, is deciding this price"


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_a_typical_call_bills_close_to_its_true_cost(provider: str) -> None:
    """Rounding overhead on a normal call stays inside a few percent, not a few thousand."""
    input_units, output_units = pricing.TYPICAL_CALL_UNITS
    charged = pricing.llm_call_credits(pricing.TYPICAL_CALL_UNITS, provider)
    charged_usd = charged * pricing.CREDIT_USD
    target_usd = pricing.LLM_MARGIN * (
        input_units * VENDOR_USD_PER_1M[(provider, "input_tokens")] / 1000
        + output_units * VENDOR_USD_PER_1M[(provider, "output_tokens")] / 1000
    )
    assert charged_usd == pytest.approx(target_usd, rel=0.10)


def test_the_floor_is_worth_almost_nothing() -> None:
    """One credit has to be small enough that charging a whole one barely matters."""
    assert pricing.CREDIT_USD * 1 < 0.001


def test_rates_are_whole_credits_despite_float_division() -> None:
    """$0.0036 / $0.0001 is 35.99999999999999 in binary floating point.

    Dust either side of a whole credit becomes an off-by-one after `ceil()`, so the helpers
    round. A rate that is not a whole number here means that rounding was lost.
    """
    for identity in VENDOR_USD_PER_1M:
        rate = pricing.PRICES[identity].credits_per_unit
        assert rate == int(rate), f"{identity} has float dust: {rate!r}"


def test_credits_round_up_and_respect_the_minimum() -> None:
    price = pricing.Price("x", "y", credits_per_unit=6.0, unit_kind="1k_tokens", minimum=1)
    assert pricing.credits_for_price(price, 0) == 0  # nothing used, nothing owed
    assert pricing.credits_for_price(price, 0.001) == 1  # a trace of use is not free
    assert pricing.credits_for_price(price, 2.05) == 13  # 12.3 rounds up, never down


def test_an_unpriced_llm_model_is_refused_rather_than_billed_at_zero() -> None:
    """A model override must not turn a paid call into a free one."""
    with pytest.raises(ValueError, match="No pricing configured"):
        pricing.llm_price_for("openai", "some-unpriced-model", "input_tokens")


def test_estimation_falls_back_rather_than_pricing_an_unknown_vendor_at_zero() -> None:
    """A configured OpenAI-compatible endpoint has no PRICES row; estimates still need one."""
    assert pricing.llm_call_credits(pricing.TYPICAL_CALL_UNITS, "openai_compatible") == (
        pricing.llm_call_credits(pricing.TYPICAL_CALL_UNITS, pricing.ESTIMATION_FALLBACK_PROVIDER)
    )


def test_node_estimates_track_the_price_table() -> None:
    """A node's cost preview is derived, not hand-set.

    The old estimates were literals calibrated when a search and a short LLM call happened
    to cost the same. They silently stopped being true the moment that changed.
    """
    from core.nodes import registry

    search_only = registry._estimate(searches=1)
    call_only = registry._estimate(calls=1)
    assert search_only > call_only * 5, "a search should cost far more than a short call"
    assert registry._estimate(searches=1, calls=1) > search_only
    # Fixed vendor prices are not padded: a verification costs what it costs.
    assert registry._estimate(verifies=1) == pricing.PRICES[("reoon", "verify")].credits_per_unit
