"""Exa Websets: entity discovery that runs asynchronously.

Websets is not a search API. You describe a set ("AI blogs that accept guest posts"), Exa
goes and builds it over minutes, and you collect the items when it settles. That maps badly
onto a request/response provider and well onto a job queue.

This provider creates a webset and polls it to completion inside the node. That only became
safe once the worker started renewing its claim: without the heartbeat, a poll lasting
longer than the claim TTL would have the reaper reclaim the job mid-flight, restart it, and
create a second webset -- paying twice for the same set. See `core.queue.worker._heartbeat`.

Optional throughout. With no key the provider is never constructed and the node is simply
unavailable to the architect.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from core.config import get_settings
from core.errors import ProviderError
from core.providers.base import Provider, UsageContext

EXA_API = "https://api.exa.ai/websets/v0"

# Terminal states. "paused" is not one: a paused webset can resume, so treating it as done
# would silently truncate the set.
DONE_STATES = {"idle", "completed", "canceled"}


@dataclass(slots=True)
class WebsetItem:
    url: str
    title: str = ""
    description: str = ""
    # Enrichment answers, keyed by the description asked for.
    enrichments: dict[str, str] = field(default_factory=dict)


class ExaWebsetsProvider(Provider):
    name = "exa"

    def __init__(self, api_key: str = "") -> None:
        super().__init__(api_key or get_settings().exa_api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._require_key(),
            "content-type": "application/json",
            "accept": "application/json",
        }

    async def create(
        self,
        ctx: UsageContext,
        query: str,
        *,
        count: int = 25,
        entity: str = "company",
        criteria: list[str] | None = None,
        enrichments: list[str] | None = None,
    ) -> str:
        """Start building a set. Returns the webset id; nothing is ready yet."""
        search: dict[str, Any] = {"query": query, "count": count}
        if entity:
            search["entity"] = {"type": entity}
        if criteria:
            search["criteria"] = [{"description": c} for c in criteria]

        body: dict[str, Any] = {"search": search}
        if enrichments:
            body["enrichments"] = [{"description": e, "format": "text"} for e in enrichments]

        payload = await self._request(
            "POST", f"{EXA_API}/websets", headers=self._headers(), json_body=body
        )
        webset_id = str(payload.get("id") or "")
        if not webset_id:
            raise ProviderError(self.name, f"No webset id in response: {payload}", retryable=True)

        # Billed on creation rather than per item: the cost is incurred the moment Exa
        # starts working, whether or not we like the results.
        await self._meter(ctx, "webset", 1, metadata={"query": query, "count": count})
        return webset_id

    async def status(self, ctx: UsageContext, webset_id: str) -> str:
        payload = await self._request(
            "GET", f"{EXA_API}/websets/{webset_id}", headers=self._headers()
        )
        return str(payload.get("status") or "")

    async def items(
        self, ctx: UsageContext, webset_id: str, *, limit: int = 100
    ) -> list[WebsetItem]:
        payload = await self._request(
            "GET",
            f"{EXA_API}/websets/{webset_id}/items",
            headers=self._headers(),
            params={"limit": limit},
        )

        items: list[WebsetItem] = []
        for row in payload.get("data") or payload.get("items") or []:
            if not isinstance(row, dict):
                continue
            props = row.get("properties") or {}
            url = str(props.get("url") or row.get("url") or "")
            if not url:
                continue

            # Enrichment answers come back as a list of results, each naming what it
            # answered. Flatten to a plain dict so a node can drop them onto a lead.
            enrichments: dict[str, str] = {}
            for enrichment in row.get("enrichments") or []:
                if not isinstance(enrichment, dict):
                    continue
                label = str(enrichment.get("description") or enrichment.get("format") or "")
                result = enrichment.get("result")
                if isinstance(result, list):
                    result = ", ".join(str(r) for r in result)
                if label and result:
                    enrichments[label] = str(result)

            items.append(
                WebsetItem(
                    url=url,
                    title=str(props.get("name") or props.get("title") or ""),
                    description=str(props.get("description") or ""),
                    enrichments=enrichments,
                )
            )
        return items

    async def collect(
        self,
        ctx: UsageContext,
        query: str,
        *,
        count: int = 25,
        entity: str = "company",
        criteria: list[str] | None = None,
        enrichments: list[str] | None = None,
        timeout_seconds: float = 600,
        poll_seconds: float = 10,
    ) -> list[WebsetItem]:
        """Create a webset, wait for it, and return what it found.

        Waits inline rather than re-enqueuing a job per poll. The queue could model this as
        a job that reschedules itself, but that means persisting the webset id in node state
        and teaching the engine to resume a node -- machinery worth adding when a set takes
        hours, not the minutes these do.

        On timeout it returns whatever is ready instead of raising: a partial set is still
        useful, and the alternative is throwing away work already paid for.
        """
        webset_id = await self.create(
            ctx, query, count=count, entity=entity, criteria=criteria, enrichments=enrichments
        )

        # A wall-clock deadline rather than accumulating the sleep interval: summing the
        # interval never terminates when the interval is zero, and it drifts from real time
        # whenever a status call is slow -- which is exactly when the timeout matters.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds

        while loop.time() < deadline:
            await asyncio.sleep(max(0.0, min(poll_seconds, deadline - loop.time())))
            state = await self.status(ctx, webset_id)
            if state in DONE_STATES:
                break

        return await self.items(ctx, webset_id, limit=count)


def default_websets() -> ExaWebsetsProvider | None:
    """The configured provider, or None when EXA_API_KEY is unset."""
    return ExaWebsetsProvider() if get_settings().exa_api_key else None
