"""Shared plumbing for metered provider calls.

Every outbound call to a paid API goes through a provider class in this package. That is
what makes "platform-owned keys with per-workspace credits" enforceable: there is one
place where a call can happen, and it always records usage.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from core.billing import credits, pricing
from core.errors import ProviderError

log = structlog.get_logger(__name__)

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


@dataclass(slots=True)
class UsageContext:
    """Who to bill and what to attribute the spend to.

    campaign_id and node_id are optional because the same providers serve onboarding
    (brand research), where there is no campaign yet.
    """

    workspace_id: str
    campaign_id: str | None = None
    node_id: str = ""


class Provider:
    """Base class handling HTTP, error translation and usage recording."""

    name: str = "provider"

    def __init__(self, api_key: str = "", *, timeout: httpx.Timeout | None = None) -> None:
        self.api_key = api_key
        self.timeout = timeout or DEFAULT_TIMEOUT

    def _require_key(self) -> str:
        if not self.api_key:
            # Not retryable: no amount of waiting produces a key.
            raise ProviderError(
                self.name,
                f"No API key configured for {self.name}. Set it in the environment.",
                retryable=False,
            )
        return self.api_key

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.request(
                    method, url, headers=headers, json=json_body, params=params
                )
        except httpx.TimeoutException:
            raise ProviderError(self.name, "Request timed out", retryable=True) from None
        except httpx.HTTPError:
            # Exception URLs and upstream bodies can echo customer keys (query/header/body).
            raise ProviderError(self.name, "Transport error", retryable=True) from None

        if response.status_code >= 400:
            # 4xx means we sent something wrong (bad key, malformed request); retrying
            # replays the same mistake. 5xx and 429 are worth another attempt.
            retryable = response.status_code >= 500 or response.status_code == 429
            raise ProviderError(
                self.name,
                f"HTTP {response.status_code}",
                retryable=retryable,
                upstream_status=response.status_code,
            )

        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(self.name, f"non-JSON response: {exc}", retryable=True) from exc

    async def _meter(
        self,
        ctx: UsageContext,
        operation: str,
        units: float,
        *,
        metadata: dict[str, Any] | None = None,
        explicit_price: pricing.Price | None = None,
    ) -> int:
        return await credits.record_usage(
            ctx.workspace_id,
            self.name,
            operation,
            units,
            campaign_id=ctx.campaign_id,
            node_id=ctx.node_id,
            metadata=metadata,
            explicit_price=explicit_price,
        )
