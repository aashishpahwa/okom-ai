"""Plain HTTP page fetching with HTML-to-text extraction.

Free (no vendor), so it is the first choice for reading a page we already have the URL of —
notably the customer's own website during onboarding. Tavily extraction is the paid
fallback for pages this cannot handle.

Requests are constrained on purpose: this fetches URLs that ultimately originate from user
input, so it must not become a way to probe the internal network.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import structlog

from core.errors import ProviderError
from core.providers.base import DEFAULT_TIMEOUT, Provider, UsageContext

log = structlog.get_logger(__name__)

MAX_BYTES = 2_000_000
USER_AGENT = "Mozilla/5.0 (compatible; OutreachBot/1.0; +https://example.com/bot)"


@dataclass(slots=True)
class Page:
    url: str
    status: int
    title: str
    text: str
    links: list[str]
    metadata: dict[str, Any] = field(default_factory=dict)


def page_metadata(html: str) -> dict[str, Any]:
    """Bounded structured evidence, parsed with the existing selectolax dependency."""
    from selectolax.parser import HTMLParser

    tree = HTMLParser(html)
    result: dict[str, Any] = {"json_ld": []}
    for node in tree.css(
        'meta[name="description"], meta[property="og:type"], meta[property="og:site_name"]'
    ):
        key = node.attributes.get("name") or node.attributes.get("property")
        if key is None:
            continue
        result[key] = (node.attributes.get("content") or "")[:1000]
    for node in tree.css('script[type="application/ld+json"]')[:20]:
        try:
            result["json_ld"].append(json.loads(node.text()[:30000]))
        except (ValueError, RecursionError):
            continue
    return result


def _is_public_host(host: str) -> bool:
    """Reject hosts that resolve into private or reserved space.

    A user can type any URL into onboarding. Without this, "http://169.254.169.254/" would
    let them read cloud instance metadata through our server, and "http://localhost:5432"
    would point our fetcher at our own database.
    """
    infos = socket.getaddrinfo(host, None)

    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False
    return True


async def _check_public_request(request: httpx.Request) -> None:
    """HTTPX runs this hook for every redirect, before connecting to its destination."""
    try:
        public = request.url.scheme in {"http", "https"} and _is_public_host(request.url.host)
    except socket.gaierror as exc:
        raise ProviderError("http", "could not resolve fetch destination", retryable=True) from exc
    if not public:
        raise ProviderError("http", "refusing non-public fetch destination", retryable=False)


def html_to_text(html: str) -> tuple[str, str, list[str]]:
    """Return (title, visible text, absolute-ish links) from an HTML document."""
    try:
        from selectolax.parser import HTMLParser
    except ImportError as exc:  # pragma: no cover - depends on the agents extra
        raise ProviderError(
            "http",
            "selectolax is required for HTML parsing (pip install '.[agents]')",
            retryable=False,
        ) from exc

    tree = HTMLParser(html)
    for tag in tree.css("script, style, noscript, svg, iframe"):
        tag.decompose()

    title_node = tree.css_first("title")
    title = title_node.text(strip=True) if title_node else ""

    body = tree.body
    text = body.text(separator="\n", strip=True) if body else ""
    # Collapse the runs of blank lines that stripping tags leaves behind.
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)

    links = [
        node.attributes.get("href", "")
        for node in tree.css("a[href]")
        if node.attributes.get("href")
    ]
    return title, text, links


class HttpFetchProvider(Provider):
    name = "http"

    async def fetch(self, ctx: UsageContext, url: str, *, follow_redirects: bool = True) -> Page:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        if parsed.scheme not in {"http", "https"}:
            raise ProviderError(self.name, f"unsupported scheme {parsed.scheme!r}", retryable=False)
        if not parsed.hostname:
            raise ProviderError(
                self.name,
                f"refusing to fetch non-public host {parsed.hostname!r}",
                retryable=False,
            )
        try:
            public_host = _is_public_host(parsed.hostname)
        except socket.gaierror as exc:
            raise ProviderError(
                self.name,
                f"could not resolve host {parsed.hostname!r}",
                retryable=True,
            ) from exc
        if not public_host:
            raise ProviderError(
                self.name,
                f"refusing to fetch non-public host {parsed.hostname!r}",
                retryable=False,
            )

        normalized = parsed.geturl()
        try:
            async with httpx.AsyncClient(
                timeout=DEFAULT_TIMEOUT,
                follow_redirects=follow_redirects,
                headers={"User-Agent": USER_AGENT},
                event_hooks={"request": [_check_public_request]},
            ) as client:
                response = await client.get(normalized)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                self.name, f"timed out fetching {normalized}", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, str(exc), retryable=True) from exc

        if response.status_code >= 400:
            raise ProviderError(
                self.name,
                f"HTTP {response.status_code} for {normalized}",
                retryable=response.status_code >= 500,
                upstream_status=response.status_code,
                url=normalized,
            )

        content = response.text[:MAX_BYTES]
        title, text, raw_links = html_to_text(content)
        links = [urljoin(str(response.url), href) for href in raw_links]

        await self._meter(ctx, "fetch", 1, metadata={"url": normalized})

        return Page(
            url=str(response.url),
            status=response.status_code,
            title=title,
            text=text,
            links=links,
            metadata=page_metadata(content),
        )
