"""Research a company from its website and extract a reusable brand profile.

This runs at onboarding, against the customer's own site, and produces the paragraph that
replaces the old hardcoded ODYS_CONTEXT. The same routine generalises to researching a
*lead's* site in M3's `research_entity` node — the only difference is the extraction schema
and who is being described — so the fetch/select/extract pipeline lives here once.

Deliberately a fixed pipeline rather than a free-running agent loop: the task is
"read a handful of pages, fill in eight fields". Letting a model decide how many pages to
crawl would spend a customer's credits unpredictably during their first two minutes on the
platform. The architect agent (M2), where the reasoning genuinely branches, is where an
agent loop earns its keep.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

import structlog

from core.errors import ProviderError
from core.providers.base import UsageContext
from core.providers.credentials import resolve as resolve_credentials
from core.providers.fetch import HttpFetchProvider, Page
from core.providers.llm import LLMProvider, workspace_llm
from core.providers.search import TavilyProvider

log = structlog.get_logger(__name__)

MAX_PAGES = 4
MAX_CHARS_PER_PAGE = 6000
FALLBACK_STATUSES = {401, 403, 429} | set(range(500, 600))
BLOCKED_TEXT_MARKERS = (
    "access denied",
    "request blocked",
    "verify you are human",
    "enable javascript and cookies to continue",
    "checking your browser",
    "just a moment",
    "security verification",
    "complete the security check",
    "please wait while we verify",
    "captcha",
)

# Pages that tend to carry positioning and proof, in priority order. Matching is on the
# URL path, which is far cheaper and more reliable than asking a model to pick.
PRIORITY_PATH_HINTS = [
    "/about",
    "/customers",
    "/case-stud",
    "/pricing",
    "/product",
    "/solutions",
    "/services",
    "/who-we-serve",
]

BRAND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "company_name": {"type": "string", "description": "The company's own name."},
        "summary": {
            "type": "string",
            "description": (
                "One paragraph, 40-80 words, describing what the company does and who it "
                "serves. Written to be pasted into a cold-email system prompt as background, "
                "so it must be factual and specific, not marketing copy."
            ),
        },
        "what_we_sell": {
            "type": "string",
            "description": "The concrete product or service sold, in one or two sentences.",
        },
        "icp": {
            "type": "string",
            "description": "The ideal customer: role, company type, and size where evident.",
        },
        "tone_notes": {
            "type": "string",
            "description": (
                "How the company writes about itself: formal or casual, technical or plain. "
                "One or two sentences."
            ),
        },
        "proof_points": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Concrete, citable facts a cold email could reference: customer counts, named "
                "customers, funding, awards, years in business, measurable results. Only facts "
                "actually stated on the site. Empty array if the site states none."
            ),
        },
        "confidence": {
            "type": "string",
            "enum": ["high", "medium", "low"],
            "description": "How well the fetched pages supported these conclusions.",
        },
    },
    "required": ["company_name", "summary", "what_we_sell", "icp", "tone_notes", "proof_points"],
}

EXTRACTION_SYSTEM = """You are analysing a company's own website to build a factual profile \
that will be given to an AI writing cold emails on that company's behalf.

Rules:
- Use only what the pages actually say. Do not infer a customer count, funding round, or \
named customer that is not stated.
- Prefer specifics over adjectives. "Sells aged expiring domains with verified backlink \
profiles" beats "premium domain solutions".
- If the pages are thin or mostly navigation, say so through a low confidence value and keep \
the fields short rather than inventing detail.
- No marketing language. This is a briefing document, not a pitch."""


@dataclass(slots=True)
class BrandProfile:
    company_name: str = ""
    summary: str = ""
    what_we_sell: str = ""
    icp: str = ""
    tone_notes: str = ""
    proof_points: list[str] = field(default_factory=list)
    confidence: str = "low"
    pages_read: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _same_site(base: str, candidate: str) -> bool:
    base_host = urlparse(base).hostname or ""
    cand_host = urlparse(candidate).hostname or ""
    # Treat www and apex as the same site; anything else is somebody else's website.
    return base_host.removeprefix("www.") == cand_host.removeprefix("www.")


def select_followup_pages(home: Page, limit: int = MAX_PAGES - 1) -> list[str]:
    """Pick the most informative same-site pages to read after the homepage."""
    seen: set[str] = set()
    scored: list[tuple[int, str]] = []

    for link in home.links:
        clean = link.split("#")[0].rstrip("/")
        if not clean or clean in seen or not _same_site(home.url, clean):
            continue
        seen.add(clean)

        path = (urlparse(clean).path or "").lower()
        for rank, hint in enumerate(PRIORITY_PATH_HINTS):
            if hint in path:
                scored.append((rank, clean))
                break

    scored.sort(key=lambda pair: pair[0])
    return [url for _, url in scored[:limit]]


def _safe_diagnostic(value: object, *secrets: str) -> str:
    """Keep upstream detail while ensuring configured credentials cannot reach logs."""
    diagnostic = str(value)
    for secret in secrets:
        if secret:
            diagnostic = diagnostic.replace(secret, "[redacted]")
    return diagnostic


def _fallback_reason(page: Page) -> str:
    if not page.text.strip():
        return "direct fetch returned no readable text"
    lowered = page.text[:2000].lower()
    if any(marker in lowered for marker in BLOCKED_TEXT_MARKERS):
        return "direct fetch returned a blocked-access page"
    return ""


def _error_needs_fallback(exc: ProviderError) -> bool:
    status = exc.context.get("upstream_status")
    if status in FALLBACK_STATUSES:
        return True
    # HttpFetchProvider marks local validation failures non-retryable. A retryable fetch
    # failure with no response status is transport-level (DNS, timeout, connection, TLS),
    # which an external extractor may still be able to reach from its own network.
    if status is None and exc.retryable:
        return True
    diagnostic = str(exc).lower()
    return "blocked" in diagnostic or any(
        f"http {status}" in diagnostic for status in FALLBACK_STATUSES
    )


async def _tavily_fallback(
    ctx: UsageContext,
    url: str,
    direct_diagnostic: str,
    extractor: TavilyProvider | None,
) -> Page:
    if extractor is None:
        extractor = TavilyProvider((await resolve_credentials(ctx.workspace_id)).key("tavily"))
    api_key = getattr(extractor, "api_key", "")
    safe_direct = _safe_diagnostic(direct_diagnostic, api_key)
    if not api_key:
        raise ProviderError(
            "brand_research",
            f"{safe_direct}. Configure TAVILY_API_KEY to enable the Tavily Extract fallback.",
            retryable=False,
        )

    try:
        # This path exists specifically because the ordinary fetch was blocked or empty.
        # Tavily's advanced extraction has higher success on those pages; basic remains the
        # provider default for callers that do not need the more expensive fallback.
        extracted = await extractor.extract(ctx, [url], extract_depth="advanced")
    except ProviderError as exc:
        safe_fallback = _safe_diagnostic(exc, api_key)
        raise ProviderError(
            "brand_research",
            f"{safe_direct}; Tavily Extract failed: {safe_fallback}",
            retryable=exc.retryable,
        ) from exc

    text = extracted.get(url, "")
    if not text.strip():
        text = next((value for value in extracted.values() if value.strip()), "")
    if not text.strip():
        raise ProviderError(
            "brand_research",
            f"{safe_direct}; Tavily Extract returned no readable text for {url}.",
            retryable=True,
        )

    return Page(url=url, status=200, title="", text=text, links=[])


async def _fetch_with_fallback(
    ctx: UsageContext,
    url: str,
    fetcher: HttpFetchProvider,
    extractor: TavilyProvider | None,
) -> Page:
    try:
        page = await fetcher.fetch(ctx, url)
    except ProviderError as exc:
        if not _error_needs_fallback(exc):
            raise
        return await _tavily_fallback(ctx, url, _safe_diagnostic(exc), extractor)

    reason = _fallback_reason(page)
    if reason:
        return await _tavily_fallback(ctx, url, reason, extractor)
    return page


async def research_site(
    ctx: UsageContext,
    website_url: str,
    *,
    fetcher: HttpFetchProvider | None = None,
    extractor: TavilyProvider | None = None,
    llm: LLMProvider | None = None,
) -> BrandProfile:
    """Read a company's site and extract its brand profile.

    Raises ProviderError when the homepage cannot be read at all; partial failures on
    follow-up pages are tolerated, because one 403 on /pricing should not cost the customer
    their whole onboarding.
    """
    fetcher = fetcher or HttpFetchProvider()
    llm = llm or await workspace_llm(ctx)

    home = await _fetch_with_fallback(ctx, website_url, fetcher, extractor)
    pages: list[Page] = [home]

    for url in select_followup_pages(home):
        try:
            pages.append(await _fetch_with_fallback(ctx, url, fetcher, extractor))
        except ProviderError as exc:
            log.info("brand_research.page_skipped", url=url, error=str(exc))

    if not any(p.text.strip() for p in pages):
        raise ProviderError(
            "brand_research",
            f"{website_url} returned no readable text. It may be a JavaScript-only site.",
            retryable=False,
        )

    corpus = "\n\n".join(
        f"--- {page.url} ---\n{page.title}\n{page.text[:MAX_CHARS_PER_PAGE]}" for page in pages
    )

    data, _response = await llm.json_object(
        ctx,
        instruction=(
            f"Build the brand profile for the company at {website_url}.\n\nPages read:\n\n{corpus}"
        ),
        schema=BRAND_SCHEMA,
        system=EXTRACTION_SYSTEM,
        max_tokens=1500,
    )

    return BrandProfile(
        company_name=str(data.get("company_name", "")).strip(),
        summary=str(data.get("summary", "")).strip(),
        what_we_sell=str(data.get("what_we_sell", "")).strip(),
        icp=str(data.get("icp", "")).strip(),
        tone_notes=str(data.get("tone_notes", "")).strip(),
        proof_points=[str(p).strip() for p in data.get("proof_points", []) if str(p).strip()],
        confidence=str(data.get("confidence", "low")),
        pages_read=[p.url for p in pages],
    )
