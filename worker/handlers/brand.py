"""Brand research job.

Runs during onboarding, right after a workspace is created with a website. Kept off the
request path deliberately: reading four pages and calling a model takes tens of seconds,
and a signup form that hangs that long feels broken.
"""

from __future__ import annotations

import structlog

from core.agents.brand_research import research_site
from core.errors import InsufficientCredits, ProviderError
from core.providers.base import UsageContext
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories import brands

log = structlog.get_logger(__name__)

JOB_KIND = "brand.research"


@handler(JOB_KIND)
async def research_brand(job: Job) -> dict[str, object]:
    brand_id = str(job.payload.get("brand_id") or "")
    if not brand_id:
        raise ProviderError("brand.research", "job payload has no brand_id", retryable=False)

    brand = await brands.get(brand_id)
    website = (brand.get("website_url") or "").strip()

    if not website:
        await brands.set_research_status(brand_id, "skipped")
        return {"skipped": "no website"}

    await brands.set_research_status(brand_id, "running")
    ctx = UsageContext(workspace_id=str(brand["workspace_id"]), node_id="onboarding")

    try:
        profile = await research_site(ctx, website)
    except InsufficientCredits:
        # The workspace is out of credits before it has even onboarded. Surface it as a
        # state the UI can explain rather than a generic failure, and do not retry.
        await brands.set_research_status(
            brand_id,
            "failed",
            "This workspace has no credits yet, so the site was not read. The welcome "
            "credits go to an account's first workspace; write to hello@okom.ai for more.",
        )
        raise
    except ProviderError as exc:
        await brands.set_research_status(brand_id, "failed", str(exc))
        raise

    await brands.apply_research(brand_id, profile.to_dict())
    log.info(
        "brand.research_complete",
        brand_id=brand_id,
        pages=len(profile.pages_read),
        confidence=profile.confidence,
    )
    return {
        "company_name": profile.company_name,
        "pages_read": profile.pages_read,
        "confidence": profile.confidence,
    }
