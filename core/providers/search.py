"""Tavily web search and extraction.

Carried over from the original `enrich-company` edge function, which paired Tavily search
with an LLM summariser. Same pairing here, but generalised: the thing being researched is
a brand at onboarding, a competitor during discovery, or a lead during enrichment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.billing import pricing
from core.config import get_settings
from core.errors import ProviderError
from core.providers.base import Provider, UsageContext

TAVILY_SEARCH = "https://api.tavily.com/search"
TAVILY_EXTRACT = "https://api.tavily.com/extract"


@dataclass(slots=True)
class SearchResult:
    title: str
    url: str
    content: str
    score: float = 0.0


class TavilyProvider(Provider):
    name = "tavily"

    def __init__(self, api_key: str = "") -> None:
        super().__init__(api_key or get_settings().tavily_api_key)

    async def search(
        self,
        ctx: UsageContext,
        query: str,
        *,
        max_results: int = 5,
        search_depth: str = "basic",
        include_domains: list[str] | None = None,
        exclude_domains: list[str] | None = None,
    ) -> list[SearchResult]:
        key = self._require_key()

        body = {
            "api_key": key,
            "query": query,
            "max_results": max_results,
            "search_depth": search_depth,
        }
        if include_domains:
            body["include_domains"] = include_domains
        if exclude_domains:
            body["exclude_domains"] = exclude_domains

        payload = await self._request("POST", TAVILY_SEARCH, json_body=body)
        await self._meter(ctx, "search", 1, metadata={"query": query[:200]})

        return [
            SearchResult(
                title=item.get("title", ""),
                url=item.get("url", ""),
                content=item.get("content", ""),
                score=float(item.get("score", 0) or 0),
            )
            for item in payload.get("results") or []
        ]

    async def extract(
        self, ctx: UsageContext, urls: list[str], *, extract_depth: str = "basic"
    ) -> dict[str, str]:
        """Fetch clean page text for up to a handful of URLs. Returns {url: text}."""
        if not urls:
            return {}
        if extract_depth not in {"basic", "advanced"}:
            raise ValueError("extract_depth must be 'basic' or 'advanced'")
        key = self._require_key()

        payload = await self._request(
            "POST",
            TAVILY_EXTRACT,
            json_body={"api_key": key, "urls": urls, "extract_depth": extract_depth},
        )
        extracted = {
            item["url"]: item["raw_content"]
            for item in payload.get("results") or []
            if isinstance(item.get("url"), str)
            and item["url"]
            and isinstance(item.get("raw_content"), str)
            and item["raw_content"].strip()
        }
        if extracted:
            await self._meter(
                ctx,
                "extract",
                len(extracted),
                metadata={"count": len(extracted), "extract_depth": extract_depth},
                explicit_price=pricing.tavily_extract_price(extract_depth),
            )

        return extracted


class LangSearchProvider(Provider):
    """LangSearch web search: free, keyed, ten results a call.

    Bing-shaped answers (`data.webPages.value`, each with `name`, `url`, `snippet`). Used
    by the directory ahead of any paid engine; a campaign node keeps Tavily unless told
    otherwise, because Tavily's extraction is what the researcher was tuned on.
    """

    name = "langsearch"
    API = "https://api.langsearch.com/v1/web-search"

    def __init__(self, api_key: str = "") -> None:
        super().__init__(api_key or get_settings().langsearch_api_key)

    async def search(
        self,
        ctx: UsageContext,
        query: str,
        *,
        max_results: int = 5,
        freshness: str = "noLimit",
        **_: object,
    ) -> list[SearchResult]:
        key = self._require_key()
        payload = await self._request(
            "POST",
            self.API,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json_body={
                "query": query,
                "freshness": freshness,
                "summary": False,
                "count": max(1, min(10, max_results)),
            },
        )
        await self._meter(ctx, "search", 1, metadata={"query": query[:200]})
        pages = ((payload.get("data") or {}).get("webPages") or {}).get("value") or []
        return [
            SearchResult(
                title=str(item.get("name") or ""),
                url=str(item.get("url") or ""),
                content=str(item.get("snippet") or item.get("summary") or ""),
            )
            for item in pages
            if isinstance(item, dict) and item.get("url")
        ]


class SearxngProvider(Provider):
    """A SearXNG instance of our own. Free, unkeyed, and only as reliable as the engines
    behind it, so it goes first and anything it cannot answer falls through."""

    name = "searxng"

    def __init__(self, base_url: str = "") -> None:
        super().__init__("")
        self.base_url = (base_url or get_settings().searxng_url).rstrip("/")

    async def search(
        self, ctx: UsageContext, query: str, *, max_results: int = 5, **_: object
    ) -> list[SearchResult]:
        if not self.base_url:
            raise ProviderError(self.name, "SEARXNG_URL is not set.", retryable=False)
        payload = await self._request(
            "GET",
            f"{self.base_url}/search",
            headers={"Accept": "application/json"},
            params={"q": query, "format": "json", "safesearch": 0},
        )
        await self._meter(ctx, "search", 1, metadata={"query": query[:200]})
        return [
            SearchResult(
                title=str(item.get("title") or ""),
                url=str(item.get("url") or ""),
                content=str(item.get("content") or ""),
                score=float(item.get("score") or 0),
            )
            for item in (payload.get("results") or [])[:max_results]
            if isinstance(item, dict) and item.get("url")
        ]


class SearchCascade:
    """Try engines in order; the first that answers with anything wins.

    An engine that raises is skipped, not fatal: a free engine rate-limiting us is
    exactly the case the next one is there for. Raises only when every engine failed and
    none answered, so a caller can tell "nothing on the web" from "nobody would look".
    """

    name = "search"

    def __init__(self, engines: list[Any]) -> None:
        self.engines = engines

    async def search(self, ctx: UsageContext, query: str, **kwargs: Any) -> list[SearchResult]:
        last: ProviderError | None = None
        answered = False
        for engine in self.engines:
            try:
                results = await engine.search(ctx, query, **kwargs)
            except ProviderError as exc:
                last = exc
                continue
            answered = True
            if results:
                return results
        if last is not None and not answered:
            raise last
        return []


def free_search_engines(*, langsearch_key: str = "", searxng_url: str = "") -> list[Any]:
    """The engines that cost nothing, in the order to try them."""
    settings = get_settings()
    engines: list[Any] = []
    if searxng_url or settings.searxng_url:
        engines.append(SearxngProvider(searxng_url))
    if langsearch_key or settings.langsearch_api_key:
        engines.append(LangSearchProvider(langsearch_key))
    return engines


def directory_search(*, allow_paid: bool | None = None) -> SearchCascade | None:
    """What the directory searches with: free engines first, Tavily only when allowed."""
    settings = get_settings()
    engines = free_search_engines()
    if allow_paid is None:
        allow_paid = settings.directory_allow_paid_search
    if allow_paid and settings.tavily_api_key:
        engines.append(TavilyProvider())
    return SearchCascade(engines) if engines else None
