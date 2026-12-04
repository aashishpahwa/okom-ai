"""What things cost, in credits.

Two tables, and the distinction between them is the whole billing model. The prices at the
top are what a **provider operation costs us** -- cost of goods, recorded against every call
and never charged to anyone. `RESULT_PRICES` at the bottom is what a **delivered result
costs the customer**, and is the only thing that touches a balance.

One credit is the platform's own unit; the mapping from real vendor cost to credits lives
here and nowhere else, so repricing is a single-file change.

**A credit is deliberately small.** Every price resolves through `ceil()`, so the credit has
to be finer than the cheapest thing worth metering or rounding alone decides the bill. It
used to be $0.01, which was coarser than a whole LLM call: a typical 2,000-token request
costs a fraction of a cent, so `minimum` charged every one of them at the floor and the
token rate never once decided a price. Measured against real traffic that billed 415 calls
at 830 credits against a true cost of 25 -- 33x, and worse the smaller the call. At
$0.0001 the same call prices on its tokens and the floor is noise.

**Margin belongs in the rate, not the floor.** A markup expressed as a minimum is inversely
proportional to call size, which is precisely how the number above got so large. The token
rates carry `LLM_MARGIN`; `minimum` is left as a rounding guard and nothing more.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# One credit, in US dollars. `db/migrations/20260909000100_rescale_credit_unit.sql` records
# the same figure in `billing_denomination` and rescales stored balances when it changes;
# the two must move together, or every historical ledger row silently changes meaning.
CREDIT_USD = 0.0001

# Vendor token cost is multiplied by this to get the billed rate. Chosen to sit on the same
# scale as the flat per-call vendor prices below, which have always carried roughly 2.5x.
LLM_MARGIN = 3.0


def credits_for_usd(usd: float) -> float:
    """Credits equivalent to a dollar amount.

    Rounded because binary floats cannot hold these ratios exactly -- $0.0036 / $0.0001
    evaluates to 35.99999999999999 -- and dust either side of a whole credit turns into an
    off-by-one after `ceil()`.
    """
    return round(usd / CREDIT_USD, 9)


def credits_per_1k_tokens(usd_per_1m_tokens: float, margin: float = LLM_MARGIN) -> float:
    """A vendor's published $/1M-token price as a billed credit rate per 1k tokens."""
    return credits_for_usd(usd_per_1m_tokens * margin / 1000.0)


@dataclass(frozen=True, slots=True)
class Price:
    provider: str
    operation: str
    # Cost per unit, where a unit is defined by unit_kind (1k tokens, one search, ...).
    credits_per_unit: float
    unit_kind: str
    # Charged even for a tiny call, so a thousand one-token calls cannot cost nothing. At
    # $0.0001 a credit this is a rounding guard and no more; it is not where margin lives.
    minimum: int = 1


PRICES: dict[tuple[str, str], Price] = {
    # claude-sonnet-4-5: $3.00 / 1M input, $15.00 / 1M output.
    ("anthropic", "input_tokens"): Price(
        "anthropic", "input_tokens", credits_per_1k_tokens(3.00), "1k_tokens"
    ),
    ("anthropic", "output_tokens"): Price(
        "anthropic", "output_tokens", credits_per_1k_tokens(15.00), "1k_tokens"
    ),
    # gpt-5.6-luna: $0.20 / 1M input, $1.20 / 1M output. Both vendors run through the same
    # helper, so the two are priced on one scale and switching LLM_PROVIDER does not
    # silently reprice every workspace.
    ("openai", "input_tokens"): Price(
        "openai", "input_tokens", credits_per_1k_tokens(0.20), "1k_tokens"
    ),
    ("openai", "output_tokens"): Price(
        "openai", "output_tokens", credits_per_1k_tokens(1.20), "1k_tokens"
    ),
    # Flat per-call vendor operations, stated in dollars so the markup over what the vendor
    # charges stays legible: Tavily bills around $0.008 a search, so $0.02 is about 2.5x.
    ("tavily", "search"): Price("tavily", "search", credits_for_usd(0.02), "search"),
    ("tavily", "extract"): Price("tavily", "extract", credits_for_usd(0.01), "page"),
    ("http", "fetch"): Price("http", "fetch", 0.0, "page", minimum=0),
    ("reoon", "verify"): Price("reoon", "verify", credits_for_usd(0.01), "email"),
    ("serper", "search"): Price("serper", "search", credits_for_usd(0.01), "search"),
    # Optional vendors. A provider with no row here bills ZERO -- credits_for()
    # returns 0 for anything unpriced by design -- so these must land with the
    # provider, not after it.
    ("tomba", "search"): Price("tomba", "search", credits_for_usd(0.03), "domain"),
    ("tomba", "find"): Price("tomba", "find", credits_for_usd(0.02), "lookup"),
    ("tomba", "verify"): Price("tomba", "verify", credits_for_usd(0.01), "email"),
    # Priced per webset, not per item: Exa charges for the run, and a set that
    # returns three results cost the same as one that returned thirty.
    ("exa", "webset"): Price("exa", "webset", credits_for_usd(0.25), "webset"),
    # Apollo search is free; enrichment uses the existing contact-lookup credit scale.
    # The directory's sources. All free: LangSearch's web search has no paid tier, a
    # SearXNG instance is ours, and Wikidata and Companies House are public data. Listed
    # at zero rather than left unpriced so the usage rows say "free" rather than "gap".
    ("langsearch", "search"): Price("langsearch", "search", 0.0, "search", minimum=0),
    ("searxng", "search"): Price("searxng", "search", 0.0, "search", minimum=0),
    ("wikidata", "query"): Price("wikidata", "query", 0.0, "query", minimum=0),
    ("companies_house", "lookup"): Price("companies_house", "lookup", 0.0, "lookup", minimum=0),
    ("apollo", "search"): Price("apollo", "search", 0.0, "search", minimum=0),
    ("apollo", "enrich"): Price("apollo", "enrich", credits_for_usd(0.02), "lookup"),
}

TAVILY_EXTRACT_PRICES: dict[str, Price] = {
    "basic": PRICES[("tavily", "extract")],
    # Tavily bills advanced extraction at twice the basic rate for the same number of
    # successful URLs. Keep the operation name stable while charging the selected depth.
    "advanced": Price("tavily", "extract", credits_for_usd(0.02), "page"),
}

# LLM pricing is model-aware even though the legacy pricing table is provider-aware. The
# legacy rows remain for callers of credits.record_usage(), while LLMProvider requires one
# of these exact identities before making a request. That prevents a model override from
# turning a paid call into an unpriced zero-credit event.
LLM_MODEL_PRICES: dict[tuple[str, str, str], Price] = {
    ("anthropic", "claude-sonnet-4-5", "input_tokens"): PRICES[("anthropic", "input_tokens")],
    ("anthropic", "claude-sonnet-4-5", "output_tokens"): PRICES[("anthropic", "output_tokens")],
    ("openai", "gpt-5.6-luna", "input_tokens"): PRICES[("openai", "input_tokens")],
    ("openai", "gpt-5.6-luna", "output_tokens"): PRICES[("openai", "output_tokens")],
}


def price_for(provider: str, operation: str) -> Price | None:
    return PRICES.get((provider, operation))


def tavily_extract_price(extract_depth: str) -> Price:
    try:
        return TAVILY_EXTRACT_PRICES[extract_depth]
    except KeyError:
        raise ValueError(f"Unknown Tavily extract depth {extract_depth!r}.") from None


def llm_price_for(provider: str, model: str, operation: str) -> Price:
    """Return the price for one exact LLM identity, or refuse an unknown model."""
    try:
        return LLM_MODEL_PRICES[(provider, model, operation)]
    except KeyError:
        raise ValueError(
            f"No pricing configured for LLM model {provider}/{model} operation {operation}."
        ) from None


def credits_for_price(price: Price, units: float) -> int:
    """Credits owed under an already resolved price."""
    if units <= 0:
        return 0
    return max(price.minimum, math.ceil(units * price.credits_per_unit))


def credits_for(provider: str, operation: str, units: float) -> int:
    """Credits owed for `units` of an operation. Unpriced operations are free.

    Rounds up. An operation we have not priced yet returns 0 rather than raising: a missing
    price entry should not take down a campaign, and the usage_event still records the call
    so the gap shows up in reporting.
    """
    price = price_for(provider, operation)
    if price is None:
        return 0
    return credits_for_price(price, units)


def tokens_to_units(tokens: int) -> float:
    """Token counts are priced per thousand."""
    return tokens / 1000.0


# Two call shapes the campaign nodes actually produce, measured against real traffic. They
# exist so `nodes.registry` can price a cost preview from this table rather than from magic
# numbers that rot the moment a rate moves -- which is how the preview came to assume an
# LLM call and a web search cost the same, back when the credit floor made that true.
TYPICAL_CALL_UNITS = (2.0, 0.25)  # a short structured extraction: ~2,000 in, ~250 out
EMAIL_CALL_UNITS = (2.0, 0.80)  # writing one email: same prompt, a much longer body

# Every vendor priced per token. A deployment on a provider with no rows here (a configured
# OpenAI-compatible endpoint, say) falls back to this one for estimation only; what it
# actually bills still comes from its own configured rates.
ESTIMATION_FALLBACK_PROVIDER = "openai"


def llm_call_credits(units: tuple[float, float], provider: str = "") -> int:
    """Credits for one LLM call of `units` (input, output) thousands of tokens."""
    provider = provider or ESTIMATION_FALLBACK_PROVIDER
    input_price = PRICES.get((provider, "input_tokens"))
    output_price = PRICES.get((provider, "output_tokens"))
    if input_price is None or output_price is None:
        input_price = PRICES[(ESTIMATION_FALLBACK_PROVIDER, "input_tokens")]
        output_price = PRICES[(ESTIMATION_FALLBACK_PROVIDER, "output_tokens")]
    return credits_for_price(input_price, units[0]) + credits_for_price(output_price, units[1])


# ─── What the customer is charged ────────────────────────────────────────────
#
# Everything above is what an operation costs *us*. This is the only thing that touches a
# workspace balance. The two are deliberately separate: metering says what the product cost
# to run, result pricing says what it delivered, and conflating them is what made the
# invoice a function of our implementation rather than of the customer's outcome.
#
# A contact is the unit of value: a lead with a deliverable address the customer did not
# have. It is charged once, when first found, and never again for that lead -- the unique
# index on `result_events` enforces that rather than the calling code remembering to.

CONTACT_FOUND = "contact_found"

# PROVISIONAL. Measured against the only campaign with real traffic: 65,614 credits of
# vendor cost for 40 contacts, so about 1,640 credits each, and that campaign never reached
# sending. One sample from an incomplete funnel is not a price. `/admin/usage` reports the
# blended cost per result as real campaigns land; set this from that, not from this comment.
RESULT_PRICES: dict[str, int] = {
    CONTACT_FOUND: 2_000,  # $0.20
}


def result_price(result: str) -> int:
    """Credits charged for one delivered result.

    Zero for anything not in the table, which is how a result is made non-billable: recorded
    in `result_events` for analysis, free to the customer. That is the safe direction for an
    outcome we have not decided how to price, and the opposite of the unpriced-provider case
    above, where zero means we are eating a real vendor bill.
    """
    return RESULT_PRICES.get(result, 0)
