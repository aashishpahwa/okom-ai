"""Tomba and Exa Websets, checked without keys or a network.

Both are optional vendors, and the property that matters most is that they stay optional:
an unconfigured key must leave the pipeline working rather than breaking a campaign. The
rest is response translation, which is stubbed the same way the LLM providers are.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.billing import pricing
from core.errors import ProviderError
from core.providers.base import UsageContext
from core.providers.contacts import TombaProvider, default_contact_finder
from core.providers.search import TavilyProvider
from core.providers.websets import ExaWebsetsProvider, default_websets

CTX = UsageContext(workspace_id="ws-1", campaign_id="c-1", node_id="n-1")


def _stub(monkeypatch: pytest.MonkeyPatch, provider: Any, *payloads: dict[str, Any]) -> dict:
    """Return canned payloads in order, capturing what was sent."""
    sent: dict[str, Any] = {"calls": []}
    queue = list(payloads)

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        sent["calls"].append(
            {"url": url, "params": kwargs.get("params"), "body": kwargs.get("json_body")}
        )
        sent["headers"] = kwargs.get("headers") or {}
        return queue.pop(0) if len(queue) > 1 else queue[0]

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        sent.setdefault("metered", []).append(operation)
        return 0

    monkeypatch.setattr(type(provider), "_request", fake_request, raising=False)
    monkeypatch.setattr(type(provider), "_meter", fake_meter, raising=False)
    return sent


# ── Optionality ──────────────────────────────────────────────────────────────


def test_no_keys_means_no_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point of "optional": an unset key must not raise anywhere."""
    from core.config import get_settings

    for var in ("TOMBA_API_KEY", "TOMBA_SECRET", "EXA_API_KEY"):
        monkeypatch.setenv(var, "")
    get_settings.cache_clear()

    assert default_contact_finder() is None
    assert default_websets() is None
    get_settings.cache_clear()


def test_tomba_needs_both_halves_of_its_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key without a secret is a misconfiguration, not a usable provider."""
    from core.config import get_settings

    monkeypatch.setenv("TOMBA_API_KEY", "key-only")
    monkeypatch.setenv("TOMBA_SECRET", "")
    get_settings.cache_clear()

    assert default_contact_finder() is None
    get_settings.cache_clear()


# ── Pricing ──────────────────────────────────────────────────────────────────


def test_every_new_operation_is_priced() -> None:
    """An unpriced operation bills zero silently, so a missing row is a revenue bug."""
    for provider, operation in (
        ("tomba", "search"),
        ("tomba", "find"),
        ("tomba", "verify"),
        ("exa", "webset"),
    ):
        assert pricing.price_for(provider, operation) is not None, f"{provider}.{operation}"
        assert pricing.credits_for(provider, operation, 1) > 0


# ── Tavily ───────────────────────────────────────────────────────────────────


async def test_tavily_extract_sends_requested_depth(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TavilyProvider(api_key="k")
    sent = _stub(
        monkeypatch,
        provider,
        {"results": [{"url": "https://blocked.example", "raw_content": "content"}]},
    )

    result = await provider.extract(CTX, ["https://blocked.example"], extract_depth="advanced")

    assert result == {"https://blocked.example": "content"}
    assert sent["calls"][0]["body"]["extract_depth"] == "advanced"
    assert sent["metered"] == ["extract"]


async def test_tavily_extract_does_not_meter_empty_results(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TavilyProvider(api_key="k")
    sent = _stub(monkeypatch, provider, {"results": []})

    assert await provider.extract(CTX, ["https://empty.example"]) == {}
    assert sent.get("metered", []) == []


async def test_tavily_extract_does_not_meter_complete_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = TavilyProvider(api_key="k")
    metered: list[tuple[str, float]] = []

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        raise ProviderError("tavily", "timed out", retryable=True)

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        metered.append((operation, units))
        return 0

    monkeypatch.setattr(TavilyProvider, "_request", fake_request)
    monkeypatch.setattr(TavilyProvider, "_meter", fake_meter)

    with pytest.raises(ProviderError, match="timed out"):
        await provider.extract(CTX, ["https://failed.example"])

    assert metered == []


async def test_tavily_extract_meters_only_successful_partial_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = TavilyProvider(api_key="k")
    _stub(
        monkeypatch,
        provider,
        {
            "results": [
                {"url": "https://worked.example", "raw_content": "Extracted copy"},
                {"url": "https://empty.example", "raw_content": "   "},
            ]
        },
    )
    metered: list[dict[str, Any]] = []

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        metered.append(
            {
                "operation": operation,
                "units": units,
                "metadata": kw["metadata"],
                "rate": kw["explicit_price"].credits_per_unit,
            }
        )
        return 0

    monkeypatch.setattr(TavilyProvider, "_meter", fake_meter)

    result = await provider.extract(CTX, ["https://worked.example", "https://empty.example"])

    assert result == {"https://worked.example": "Extracted copy"}
    assert metered == [
        {
            "operation": "extract",
            "units": 1,
            "metadata": {"count": 1, "extract_depth": "basic"},
            "rate": 100.0,
        }
    ]


async def test_tavily_advanced_extract_preserves_depth_in_usage_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = TavilyProvider(api_key="k")
    _stub(
        monkeypatch,
        provider,
        {"results": [{"url": "https://advanced.example", "raw_content": "Detailed copy"}]},
    )
    metered: list[dict[str, Any]] = []

    async def fake_meter(self: Any, ctx: Any, operation: str, units: float, **kw: Any) -> int:
        metered.append(
            {
                "operation": operation,
                "units": units,
                "metadata": kw["metadata"],
                "rate": kw["explicit_price"].credits_per_unit,
            }
        )
        return 0

    monkeypatch.setattr(TavilyProvider, "_meter", fake_meter)

    await provider.extract(CTX, ["https://advanced.example"], extract_depth="advanced")

    assert metered == [
        {
            "operation": "extract",
            "units": 1,
            "metadata": {"count": 1, "extract_depth": "advanced"},
            "rate": 200.0,
        }
    ]


# ── Tomba ────────────────────────────────────────────────────────────────────


def test_tomba_sends_both_auth_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TombaProvider(api_key="k", secret="s")
    sent = _stub(monkeypatch, provider, {"data": {"emails": []}})

    import asyncio

    asyncio.run(provider.domain_search(CTX, "blog.com"))

    assert sent["headers"]["X-Tomba-Key"] == "k"
    assert sent["headers"]["X-Tomba-Secret"] == "s"


async def test_tomba_ranks_by_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TombaProvider(api_key="k", secret="s")
    _stub(
        monkeypatch,
        provider,
        {
            "data": {
                "emails": [
                    {"email": "guess@blog.com", "score": 30},
                    {
                        "email": "editor@blog.com",
                        "score": 95,
                        "first_name": "Ada",
                        "position": "Editor",
                    },
                ]
            }
        },
    )

    contacts = await provider.domain_search(CTX, "blog.com")

    assert [c.email for c in contacts] == ["editor@blog.com", "guess@blog.com"]
    assert contacts[0].full_name == "Ada"


async def test_tomba_carries_its_own_verification_onto_the_contact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A vendor that already checked an address spares the verifier a mail-server call."""
    provider = TombaProvider(api_key="k", secret="s")
    _stub(
        monkeypatch,
        provider,
        {
            "data": {
                "emails": [
                    {"email": "ada@blog.com", "score": 90, "verification": {"status": "valid"}},
                    {"email": "old@blog.com", "score": 95, "verification": {"status": "invalid"}},
                    {"email": "any@blog.com", "score": 80},
                ]
            }
        },
    )

    contacts = {c.email: c.verification for c in await provider.domain_search(CTX, "blog.com")}

    assert contacts == {"ada@blog.com": "valid", "old@blog.com": "invalid", "any@blog.com": ""}


async def test_tomba_verify_reads_the_deliverability_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = TombaProvider(api_key="k", secret="s")
    sent = _stub(
        monkeypatch,
        provider,
        {"data": {"email": {"email": "ada@blog.com", "status": "valid", "result": "deliverable"}}},
    )

    assert await provider.verify(CTX, "ada@blog.com") == "valid"
    assert sent["calls"][0]["url"].endswith("/email-verifier/ada@blog.com")

    _stub(monkeypatch, provider, {"unexpected": True})
    assert await provider.verify(CTX, "ada@blog.com") == "unverified"


async def test_tomba_survives_a_reshaped_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """A vendor changing its response must not raise KeyError inside a campaign node."""
    provider = TombaProvider(api_key="k", secret="s")
    _stub(monkeypatch, provider, {"unexpected": True})

    assert await provider.domain_search(CTX, "blog.com") == []


async def test_tomba_skips_rows_without_an_address(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = TombaProvider(api_key="k", secret="s")
    _stub(
        monkeypatch,
        provider,
        {
            "data": {
                "emails": [
                    {"first_name": "No"},
                    {"email": "not-an-address"},
                    {"email": "ok@blog.com"},
                ]
            }
        },
    )

    assert [c.email for c in await provider.domain_search(CTX, "blog.com")] == ["ok@blog.com"]


# ── Exa Websets ──────────────────────────────────────────────────────────────


async def test_webset_creation_shapes_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = ExaWebsetsProvider(api_key="k")
    sent = _stub(monkeypatch, provider, {"id": "ws_1"})

    webset_id = await provider.create(
        CTX, "AI blogs accepting guest posts", count=30, criteria=["publishes guest posts"]
    )

    assert webset_id == "ws_1"
    body = sent["calls"][0]["body"]
    assert body["search"]["query"] == "AI blogs accepting guest posts"
    assert body["search"]["count"] == 30
    assert body["search"]["entity"] == {"type": "company"}
    assert body["search"]["criteria"] == [{"description": "publishes guest posts"}]
    assert sent["headers"]["x-api-key"] == "k"
    # Billed on creation: Exa starts working immediately.
    assert sent["metered"] == ["webset"]


async def test_missing_webset_id_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.errors import ProviderError

    provider = ExaWebsetsProvider(api_key="k")
    _stub(monkeypatch, provider, {"error": "nope"})

    with pytest.raises(ProviderError) as excinfo:
        await provider.create(CTX, "anything")

    assert excinfo.value.retryable is True


async def test_items_flatten_enrichments_into_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enrichment answers become ordinary lead fields downstream, so flatten them here."""
    provider = ExaWebsetsProvider(api_key="k")
    _stub(
        monkeypatch,
        provider,
        {
            "data": [
                {
                    "properties": {"url": "https://blog.com", "name": "Blog", "description": "d"},
                    "enrichments": [
                        {"description": "Accepts guest posts?", "result": ["yes"]},
                        {"description": "Editor email", "result": "editor@blog.com"},
                    ],
                },
                {"properties": {"name": "no url here"}},
            ]
        },
    )

    items = await provider.items(CTX, "ws_1")

    assert len(items) == 1, "an item with no url cannot become a lead"
    assert items[0].title == "Blog"
    assert items[0].enrichments["Accepts guest posts?"] == "yes"
    assert items[0].enrichments["Editor email"] == "editor@blog.com"


async def test_collect_stops_polling_once_settled(monkeypatch: pytest.MonkeyPatch) -> None:
    """`paused` is deliberately not terminal: a paused set can resume and grow."""
    provider = ExaWebsetsProvider(api_key="k")
    calls: list[str] = []

    async def fake_create(ctx: Any, query: str, **kw: Any) -> str:
        return "ws_1"

    statuses = iter(["running", "paused", "completed"])

    async def fake_status(ctx: Any, webset_id: str) -> str:
        state = next(statuses)
        calls.append(state)
        return state

    async def fake_items(ctx: Any, webset_id: str, **kw: Any) -> list[Any]:
        return []

    monkeypatch.setattr(provider, "create", fake_create)
    monkeypatch.setattr(provider, "status", fake_status)
    monkeypatch.setattr(provider, "items", fake_items)

    await provider.collect(CTX, "q", poll_seconds=0.001, timeout_seconds=5)

    assert calls == ["running", "paused", "completed"]


async def test_collect_returns_partial_results_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A partial set beats discarding work already paid for."""
    provider = ExaWebsetsProvider(api_key="k")

    async def fake_create(ctx: Any, query: str, **kw: Any) -> str:
        return "ws_1"

    async def never_done(ctx: Any, webset_id: str) -> str:
        return "running"

    async def fake_items(ctx: Any, webset_id: str, **kw: Any) -> list[str]:
        return ["partial"]

    monkeypatch.setattr(provider, "create", fake_create)
    monkeypatch.setattr(provider, "status", never_done)
    monkeypatch.setattr(provider, "items", fake_items)

    assert await provider.collect(CTX, "q", poll_seconds=0.001, timeout_seconds=0.05) == ["partial"]


# ── Registry ─────────────────────────────────────────────────────────────────


def test_exa_node_is_registered_and_costed() -> None:
    from core.nodes import registry

    kind = registry.REGISTRY.get("exa_discovery")
    assert kind is not None
    assert kind.category == "source"
    assert kind.takes_input is False
    assert kind.cost_flat > 0
    assert "query" in kind.config_schema.get("required", [])
