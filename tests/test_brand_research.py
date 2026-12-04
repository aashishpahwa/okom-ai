"""Brand research pipeline.

The network calls are faked because no provider key exists in CI, but everything around
them is real: page selection, the same-site rule, partial-failure tolerance, and the
worker handler's effect on the brand row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from core.agents.brand_research import BrandProfile, research_site, select_followup_pages
from core.errors import ProviderConfigurationError, ProviderError
from core.providers.base import UsageContext
from core.providers.fetch import HttpFetchProvider, Page, html_to_text
from tests.conftest import requires_db


def page(
    url: str, *, title: str = "", text: str = "body text", links: list[str] | None = None
) -> Page:
    return Page(url=url, status=200, title=title, text=text, links=links or [])


class FakeFetcher:
    """Serves canned pages; records what was asked for."""

    def __init__(
        self,
        pages: dict[str, Page],
        fail: set[str] | None = None,
        fail_status: dict[str, int] | None = None,
        fail_errors: dict[str, ProviderError] | None = None,
    ) -> None:
        self.pages = pages
        self.fail = fail or set()
        self.fail_status = fail_status or {}
        self.fail_errors = fail_errors or {}
        self.requested: list[str] = []

    async def fetch(self, _ctx: UsageContext, url: str) -> Page:
        self.requested.append(url)
        if url in self.fail_errors:
            raise self.fail_errors[url]
        if url in self.fail:
            status = self.fail_status.get(url, 403)
            raise ProviderError(
                "http",
                f"HTTP {status} for {url}",
                retryable=status == 429,
                upstream_status=status,
            )
        if url not in self.pages:
            raise ProviderError("http", f"404 for {url}", retryable=False)
        return self.pages[url]


class FakeExtractor:
    def __init__(
        self,
        results: dict[str, str] | None = None,
        *,
        api_key: str = "fake-tavily-key",
        error: ProviderError | None = None,
    ) -> None:
        self.results = results or {}
        self.api_key = api_key
        self.error = error
        self.requested: list[list[str]] = []
        self.depths: list[str] = []

    async def extract(
        self, _ctx: UsageContext, urls: list[str], *, extract_depth: str = "basic"
    ) -> dict[str, str]:
        self.requested.append(urls)
        self.depths.append(extract_depth)
        if self.error:
            raise self.error
        return self.results


class FakeLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.instruction = ""

    async def json_object(self, _ctx: UsageContext, *, instruction: str, **_: Any):  # noqa: ANN201
        self.instruction = instruction
        return self.payload, type("R", (), {"credits": 3})()


PROFILE_PAYLOAD = {
    "company_name": "Acme Analytics",
    "summary": "Acme sells product analytics to B2B SaaS teams.",
    "what_we_sell": "Session replay and funnels.",
    "icp": "Heads of Product at Series A-C SaaS.",
    "tone_notes": "Plain and technical.",
    "proof_points": ["400 SaaS teams", "SOC 2 Type II"],
    "confidence": "high",
}


async def test_dns_resolution_failure_is_retryable_transport_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    def fail_resolution(*args: Any, **kwargs: Any) -> list[Any]:
        raise socket.gaierror("temporary resolver failure")

    monkeypatch.setattr("core.providers.fetch.socket.getaddrinfo", fail_resolution)

    with pytest.raises(ProviderError, match="could not resolve host") as excinfo:
        await HttpFetchProvider().fetch(UsageContext(workspace_id="ws"), "https://dns.example")

    assert excinfo.value.retryable is True
    assert "upstream_status" not in excinfo.value.context


# ─── Page selection ──────────────────────────────────────────────────────────


def test_selects_high_signal_pages_in_priority_order() -> None:
    home = page(
        "https://acme.com",
        links=[
            "https://acme.com/blog/post-1",
            "https://acme.com/pricing",
            "https://acme.com/about",
            "https://acme.com/careers",
        ],
    )
    # /about outranks /pricing, and the blog and careers pages are ignored entirely.
    assert select_followup_pages(home) == ["https://acme.com/about", "https://acme.com/pricing"]


def test_ignores_links_to_other_sites() -> None:
    """Following an outbound link would research the wrong company."""
    home = page(
        "https://acme.com",
        links=[
            "https://twitter.com/about",
            "https://competitor.io/pricing",
            "https://acme.com/about",
        ],
    )
    assert select_followup_pages(home) == ["https://acme.com/about"]


def test_treats_www_and_apex_as_the_same_site() -> None:
    home = page("https://www.acme.com", links=["https://acme.com/about"])
    assert select_followup_pages(home) == ["https://acme.com/about"]


def test_deduplicates_repeated_links() -> None:
    home = page(
        "https://acme.com",
        links=["https://acme.com/about", "https://acme.com/about/", "https://acme.com/about#team"],
    )
    assert select_followup_pages(home) == ["https://acme.com/about"]


def test_respects_the_page_budget() -> None:
    """Credits are the customer's; the crawl must stay bounded."""
    home = page(
        "https://acme.com",
        links=[
            f"https://acme.com{p}"
            for p in ("/about", "/pricing", "/product", "/customers", "/services")
        ],
    )
    assert len(select_followup_pages(home)) == 3


# ─── HTML extraction ─────────────────────────────────────────────────────────


def test_html_to_text_strips_scripts_and_keeps_links() -> None:
    title, text, links = html_to_text(
        """
        <html><head><title>Acme</title></head>
        <body>
          <script>console.log('noise')</script>
          <style>.a{color:red}</style>
          <h1>We sell analytics</h1>
          <p>To SaaS teams.</p>
          <a href="/about">About</a>
        </body></html>
        """
    )
    assert title == "Acme"
    assert "We sell analytics" in text
    assert "console.log" not in text
    assert "color:red" not in text
    assert links == ["/about"]


# ─── The pipeline ────────────────────────────────────────────────────────────


async def test_research_reads_home_plus_followups_and_extracts() -> None:
    fetcher = FakeFetcher(
        {
            "https://acme.com": page(
                "https://acme.com",
                title="Acme",
                text="We sell analytics.",
                links=["https://acme.com/about"],
            ),
            "https://acme.com/about": page("https://acme.com/about", text="Founded 2019."),
        }
    )
    llm = FakeLLM(PROFILE_PAYLOAD)

    profile = await research_site(
        UsageContext(workspace_id="ws"), "https://acme.com", fetcher=fetcher, llm=llm
    )

    assert isinstance(profile, BrandProfile)
    assert profile.company_name == "Acme Analytics"
    assert profile.proof_points == ["400 SaaS teams", "SOC 2 Type II"]
    assert profile.pages_read == ["https://acme.com", "https://acme.com/about"]
    # Both pages must reach the model, or the extraction is working from the homepage alone.
    assert "We sell analytics." in llm.instruction
    assert "Founded 2019." in llm.instruction


async def test_one_unreadable_subpage_does_not_fail_onboarding() -> None:
    fetcher = FakeFetcher(
        pages={
            "https://acme.com": page(
                "https://acme.com", text="Homepage copy.", links=["https://acme.com/pricing"]
            )
        },
        fail={"https://acme.com/pricing"},
    )

    profile = await research_site(
        UsageContext(workspace_id="ws"),
        "https://acme.com",
        fetcher=fetcher,
        extractor=FakeExtractor(api_key=""),
        llm=FakeLLM(PROFILE_PAYLOAD),
    )
    assert profile.pages_read == ["https://acme.com"]


async def test_unreachable_homepage_is_a_hard_failure() -> None:
    fetcher = FakeFetcher(pages={}, fail={"https://acme.com"})

    with pytest.raises(ProviderError):
        await research_site(
            UsageContext(workspace_id="ws"),
            "https://acme.com",
            fetcher=fetcher,
            extractor=FakeExtractor(api_key=""),
            llm=FakeLLM({}),
        )


async def test_javascript_only_site_fails_with_an_explanation() -> None:
    """An empty render without Tavily should explain how to enable the fallback."""
    fetcher = FakeFetcher({"https://spa.com": page("https://spa.com", text="   ")})

    with pytest.raises(ProviderError, match="TAVILY_API_KEY"):
        await research_site(
            UsageContext(workspace_id="ws"),
            "https://spa.com",
            fetcher=fetcher,
            extractor=FakeExtractor(api_key=""),
            llm=FakeLLM({}),
        )


async def test_successful_direct_fetch_does_not_call_tavily() -> None:
    fetcher = FakeFetcher({"https://acme.com": page("https://acme.com", text="Direct copy")})
    extractor = FakeExtractor({"https://acme.com": "Fallback copy"})
    llm = FakeLLM(PROFILE_PAYLOAD)

    await research_site(
        UsageContext(workspace_id="ws"),
        "https://acme.com",
        fetcher=fetcher,
        extractor=extractor,
        llm=llm,
    )

    assert fetcher.requested == ["https://acme.com"]
    assert extractor.requested == []
    assert "Direct copy" in llm.instruction
    assert "Fallback copy" not in llm.instruction


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503, 520, 527, 599])
async def test_access_and_server_failures_use_tavily_extract(status: int) -> None:
    url = "https://blocked.example"
    fetcher = FakeFetcher(pages={}, fail={url}, fail_status={url: status})
    extractor = FakeExtractor({url: "Extracted company copy"})
    llm = FakeLLM(PROFILE_PAYLOAD)

    profile = await research_site(
        UsageContext(workspace_id="ws"),
        url,
        fetcher=fetcher,
        extractor=extractor,
        llm=llm,
    )

    assert extractor.requested == [[url]]
    assert extractor.depths == ["advanced"]
    assert "Extracted company copy" in llm.instruction
    assert profile.pages_read == [url]


@pytest.mark.parametrize(
    "diagnostic",
    [
        "timed out fetching https://blocked.example",
        "could not resolve host 'blocked.example'",
        "TLS certificate verification failed",
    ],
)
async def test_transport_failures_use_tavily_extract(diagnostic: str) -> None:
    url = "https://blocked.example"
    fetcher = FakeFetcher(
        pages={},
        fail_errors={url: ProviderError("http", diagnostic, retryable=True)},
    )
    extractor = FakeExtractor({url: "Extracted company copy"})
    llm = FakeLLM(PROFILE_PAYLOAD)

    await research_site(
        UsageContext(workspace_id="ws"),
        url,
        fetcher=fetcher,
        extractor=extractor,
        llm=llm,
    )

    assert extractor.requested == [[url]]


async def test_nonretryable_local_validation_failure_does_not_use_tavily() -> None:
    url = "http://127.0.0.1"
    fetcher = FakeFetcher(
        pages={},
        fail_errors={url: ProviderError("http", "refusing non-public host", retryable=False)},
    )
    extractor = FakeExtractor({url: "Should not be used"})

    with pytest.raises(ProviderError, match="non-public"):
        await research_site(
            UsageContext(workspace_id="ws"),
            url,
            fetcher=fetcher,
            extractor=extractor,
            llm=FakeLLM(PROFILE_PAYLOAD),
        )

    assert extractor.requested == []


async def test_empty_direct_page_uses_tavily_extract() -> None:
    url = "https://spa.example"
    fetcher = FakeFetcher({url: page(url, text="   ")})
    extractor = FakeExtractor({url: "Rendered application copy"})
    llm = FakeLLM(PROFILE_PAYLOAD)

    await research_site(
        UsageContext(workspace_id="ws"),
        url,
        fetcher=fetcher,
        extractor=extractor,
        llm=llm,
    )

    assert extractor.requested == [[url]]
    assert "Rendered application copy" in llm.instruction


@pytest.mark.parametrize(
    "challenge_text",
    [
        "Access denied. Verify you are human.",
        "Just a moment while we check your browser.",
        "Please wait while we verify this request.",
        "Complete the security check CAPTCHA to continue.",
    ],
)
async def test_blocked_access_page_uses_tavily_extract(challenge_text: str) -> None:
    url = "https://challenge.example"
    fetcher = FakeFetcher({url: page(url, text=challenge_text)})
    extractor = FakeExtractor({url: "Actual company copy"})
    llm = FakeLLM(PROFILE_PAYLOAD)

    await research_site(
        UsageContext(workspace_id="ws"),
        url,
        fetcher=fetcher,
        extractor=extractor,
        llm=llm,
    )

    assert extractor.requested == [[url]]
    assert "Actual company copy" in llm.instruction


async def test_ordinary_404_does_not_call_tavily() -> None:
    url = "https://missing.example"
    fetcher = FakeFetcher(pages={}, fail={url}, fail_status={url: 404})
    extractor = FakeExtractor({url: "Should not be used"})

    with pytest.raises(ProviderError, match="HTTP 404"):
        await research_site(
            UsageContext(workspace_id="ws"),
            url,
            fetcher=fetcher,
            extractor=extractor,
            llm=FakeLLM(PROFILE_PAYLOAD),
        )

    assert extractor.requested == []


async def test_fallback_failure_preserves_diagnostics_and_redacts_key() -> None:
    url = "https://blocked.example"
    secret = "fake-secret-must-not-escape"
    fetcher = FakeFetcher(pages={}, fail={url}, fail_status={url: 403})
    extractor = FakeExtractor(
        api_key=secret,
        error=ProviderError("tavily", f"upstream rejected credential {secret}", retryable=False),
    )

    with pytest.raises(ProviderError) as excinfo:
        await research_site(
            UsageContext(workspace_id="ws"),
            url,
            fetcher=fetcher,
            extractor=extractor,
            llm=FakeLLM(PROFILE_PAYLOAD),
        )

    diagnostic = str(excinfo.value)
    assert "HTTP 403" in diagnostic
    assert "Tavily Extract failed" in diagnostic
    assert "upstream rejected credential" in diagnostic
    assert secret not in diagnostic
    assert "[redacted]" in diagnostic


# ─── Persistence ─────────────────────────────────────────────────────────────


@requires_db
async def test_research_does_not_overwrite_human_edits(clean_db: None, workspace: dict) -> None:
    """If the user corrected their profile while research ran, their text wins."""
    from core.repositories import brands

    # The workspace already has its default brand; creating a second would (correctly) hit
    # the one-default-per-workspace index.
    brand = await brands.get_default(workspace["id"])
    assert brand is not None
    brand_id = brand["id"]

    await brands.update(brand_id, {"summary": "My own words."})
    assert (await brands.get(brand_id))["source"] == "edited"

    result = await brands.apply_research(brand_id, PROFILE_PAYLOAD)

    assert result["summary"] == "My own words.", "a machine guess must not clobber a correction"
    assert result["research_status"] == "ready"


@requires_db
async def test_research_fills_an_untouched_profile(clean_db: None, workspace: dict) -> None:
    from core.repositories import brands

    brand = await brands.get_default(workspace["id"])
    assert brand is not None
    brand_id = brand["id"]

    result = await brands.apply_research(brand_id, PROFILE_PAYLOAD)

    assert result["summary"] == PROFILE_PAYLOAD["summary"]
    assert result["proof_points"] == PROFILE_PAYLOAD["proof_points"]
    assert result["research_status"] == "ready"
    assert result["researched_at"] is not None
    assert result["source"] == "auto", "still awaiting human review"


async def test_provider_configuration_failure_marks_brand_failed_without_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bad provider setting needs an operator fix, not five identical brand jobs."""
    from core.queue import queue
    from core.queue.queue import Job
    from core.queue.worker import Worker
    from core.repositories import brands
    from worker.handlers import brand as brand_handler

    statuses: list[tuple[str, str]] = []
    failures: list[tuple[str, str, bool]] = []

    async def fake_get(brand_id: str) -> dict[str, str]:
        assert brand_id == "brand-1"
        return {
            "id": brand_id,
            "workspace_id": "workspace-1",
            "website_url": "https://acme.example",
        }

    async def fake_set_research_status(brand_id: str, status: str, error: str = "") -> None:
        assert brand_id == "brand-1"
        statuses.append((status, error))

    async def fail_for_bad_configuration(*args: Any, **kwargs: Any) -> BrandProfile:
        raise ProviderConfigurationError(
            "openai_compatible", "OPENAI_COMPATIBLE_API_KEY is missing"
        )

    async def fake_fail(job_id: str, error: str, *, retryable: bool = True) -> str:
        failures.append((job_id, error, retryable))
        return "dead"

    monkeypatch.setattr(brands, "get", fake_get)
    monkeypatch.setattr(brands, "set_research_status", fake_set_research_status)
    monkeypatch.setattr(brand_handler, "research_site", fail_for_bad_configuration)
    monkeypatch.setattr(queue, "fail", fake_fail)
    job = Job(
        id="job-1",
        workspace_id="workspace-1",
        kind=brand_handler.JOB_KIND,
        payload={"brand_id": "brand-1"},
        status="running",
        attempts=1,
        max_attempts=5,
        run_at=datetime.now(UTC),
    )

    await Worker(worker_id="worker-provider-config")._run_job(job)

    assert statuses == [
        ("running", ""),
        ("failed", "openai_compatible: OPENAI_COMPATIBLE_API_KEY is missing"),
    ]
    assert failures == [("job-1", "openai_compatible: OPENAI_COMPATIBLE_API_KEY is missing", False)]
