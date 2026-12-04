"""Workspace isolation and pipeline safety, with real PostgreSQL and fake vendors."""

from unittest.mock import AsyncMock

import pytest

from core import db
from core.config import Settings
from core.errors import ProviderError, ValidationError
from core.nodes import blueprint, handlers, registry
from core.providers import credentials
from core.providers.contacts import ApolloProvider, Contact, ContactCascade
from core.providers.fetch import Page
from core.providers.verify import DomainProfile, Verification
from core.repositories import leads, workspaces
from tests.conftest import requires_db
from tests.test_api import as_user, client  # noqa: F401
from tests.test_execution import (
    FakeFetcher,
    FakeLLM,
    FakeSearch,
    context,
    fund_for_contacts,
    make_campaign,
    result,
)

pytestmark = [requires_db]


@pytest.fixture(autouse=True)
def empty_deployment(monkeypatch):
    # Explicit settings avoid accidentally using developer vendor keys in any test.
    settings = Settings(
        _env_file=None,
        exa_api_key="",
        tomba_api_key="",
        tomba_secret="",
        apollo_api_key="",
        tavily_api_key="",
        openai_api_key="",
        anthropic_api_key="",
        reoon_api_key="",
        llm_provider="openai",
    )
    monkeypatch.setattr(credentials, "get_settings", lambda: settings)
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    monkeypatch.setattr("core.nodes.context.get_settings", lambda: settings)
    monkeypatch.setattr("core.providers.llm.get_settings", lambda: settings)
    return settings


async def test_keys_encrypted_isolated_append_only_and_fallback(workspace, empty_deployment):
    empty_deployment.exa_api_key = "deployment-exa"
    empty_deployment.tomba_api_key = "deployment-tomba"
    empty_deployment.tomba_secret = "deployment-secret"
    other = await workspaces.create("Other", workspace["user_id"])
    await credentials.save(workspace["id"], "exa", "workspace-exa")
    await credentials.save(workspace["id"], "exa", "rotated-exa")
    resolved = await credentials.resolve(workspace["id"])
    assert resolved.key("exa") == "rotated-exa"
    assert resolved.sources["exa"] == "workspace"
    assert resolved.values["tomba"] == ("deployment-tomba", "deployment-secret")
    assert (await credentials.resolve(other["id"])).key("exa") == "deployment-exa"
    rows = await db.fetch("SELECT credentials_encrypted FROM workspace_provider_keys")
    assert len(rows) == 2
    assert all(
        "workspace-exa" not in r["credentials_encrypted"]
        and "rotated-exa" not in r["credentials_encrypted"]
        for r in rows
    )
    assert "rotated-exa" not in repr(resolved)
    assert "deployment-secret" not in str(resolved.status())
    with pytest.raises(ValidationError):
        await credentials.save(workspace["id"], "tomba", "partial")
    with pytest.raises(ValidationError):
        await credentials.save(workspace["id"], "unknown", "key")


async def test_key_api_permissions_and_no_secret_responses(client):  # noqa: F811
    ws = (await client.post("/workspaces", headers=as_user("owner"), json={"name": "Keys"})).json()
    endpoint = f"/workspaces/{ws['id']}/provider-keys"
    response = await client.put(
        endpoint + "/exa", headers=as_user("owner"), json={"api_key": "test-private-key"}
    )
    assert response.status_code == 200
    assert "test-private-key" not in response.text
    assert "credentials_encrypted" not in response.text
    assert (await client.get(endpoint, headers=as_user("stranger"))).status_code == 403
    member = await db.fetchval("SELECT id FROM app_users WHERE auth_user_id = 'dev_stranger'")
    await workspaces.add_member(ws["id"], str(member), "member")
    assert (await client.get(endpoint, headers=as_user("stranger"))).status_code == 200
    assert (
        await client.put(
            endpoint + "/exa", headers=as_user("stranger"), json={"api_key": "overwrite"}
        )
    ).status_code == 403
    assert (await credentials.resolve(ws["id"])).key("exa") == "test-private-key"
    assert (
        await client.put(endpoint + "/tomba", headers=as_user("owner"), json={"api_key": "partial"})
    ).status_code == 422


async def test_llm_providers_are_unlisted_but_still_saveable(client):  # noqa: F811
    """openai/anthropic/openai_compatible stay off the settings listing, not off the code path.

    workspace_llm() still resolves a workspace-saved key for these providers; only the
    discovery surface (GET/PUT provider-keys) hides them, so a client cannot see or be
    invited to configure something the settings UI has nothing to show for yet.
    """
    ws = (await client.post("/workspaces", headers=as_user("owner"), json={"name": "LLM"})).json()
    endpoint = f"/workspaces/{ws['id']}/provider-keys"

    listing = (await client.get(endpoint, headers=as_user("owner"))).json()
    listed = {row["provider"] for row in listing}
    # The directory's free sources (LangSearch, Companies House) are keyed like any vendor.
    assert listed == {"exa", "tomba", "apollo", "tavily", "reoon", "langsearch", "companies_house"}

    saved = (
        await client.put(
            endpoint + "/openai", headers=as_user("owner"), json={"api_key": "workspace-openai"}
        )
    ).json()
    assert {row["provider"] for row in saved} == listed  # still absent after saving

    from core.providers import credentials

    resolved = await credentials.resolve(ws["id"])
    assert resolved.key("openai") == "workspace-openai"
    assert resolved.sources["openai"] == "workspace"


async def test_registry_gates_workspace_and_deployment_keys(workspace, empty_deployment):
    def names(keys):
        return {n["kind"] for n in registry.describe_all(keys)}

    before = names(await credentials.resolve(workspace["id"]))
    assert "exa_discovery" not in before
    assert "serp_discovery" not in before
    assert "find_contact" in before and "verify_email" in before
    assert "filter_rules" not in before
    assert registry.get("filter_rules") and "filter_rules" in handlers.HANDLERS
    await credentials.save(workspace["id"], "exa", "tenant")
    assert "exa_discovery" in names(await credentials.resolve(workspace["id"]))
    empty_deployment.tavily_api_key = "platform"
    assert "serp_discovery" in names(await credentials.resolve(workspace["id"]))


async def test_context_uses_workspace_keys_and_vendor_priority(workspace, empty_deployment):
    empty_deployment.tomba_api_key, empty_deployment.tomba_secret = "platform", "secret"
    for vendor in ("exa", "apollo", "tavily", "reoon", "openai"):
        await credentials.save(workspace["id"], vendor, f"tenant-{vendor}")
    ctx = context(workspace, await make_campaign(workspace), "find_contact", {})
    assert (await ctx.search()).api_key == "tenant-tavily"
    assert (await ctx.websets()).api_key == "tenant-exa"
    assert (await ctx.llm()).api_key == "tenant-openai"
    assert (await ctx.credentials()).key("reoon") == "tenant-reoon"
    cascade = await ctx.contacts()
    assert [p.name for p in cascade.vendors] == ["apollo", "tomba"]
    assert cascade.vendors[0].api_key == "tenant-apollo"

    from core.providers.llm import workspace_llm

    assert (await workspace_llm(ctx.usage)).api_key == "tenant-openai"


class OfflineVerifier:
    """The in-house verifier on a host with no network: DNS finds nothing, nothing is probed.

    Set on every context that reaches find_contact or verify_email without vendor keys,
    or the test asks the real internet about acme.com.
    """

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def verify(self, email: str) -> Verification:
        self.asked.append(email)
        return Verification(email, "unverified", "mail_server_did_not_answer", "dns", mx="")

    async def find_pattern(self, *_: object, **__: object) -> None:
        return None

    async def profile(self, domain: str) -> DomainProfile:
        return DomainProfile(domain=domain)


async def test_no_vendor_keys_scrape_and_ask_the_in_house_verifier(workspace):
    await fund_for_contacts(workspace)
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"], campaign, [{"external_key": "acme", "domain": "acme.com"}]
    )
    ctx = context(workspace, campaign, "find_contact", {}, ids)
    ctx.fetch_provider = FakeFetcher(Page("https://acme.com", 200, "Acme", "hi@acme.com", []))
    ctx.verify_provider = OfflineVerifier()
    assert await ctx.contacts() is None
    assert await ctx.websets() is None
    assert (await handlers.find_contact(ctx)).stats["by_scrape"] == 1
    # No Reoon key: the in-house verifier is asked, and with no mail servers found the
    # address stays unverified rather than being passed off as good.
    assert (await handlers.verify_email(ctx)).stats == {"unverified": 1}
    assert ctx.verify_provider.asked == ["hi@acme.com"]


async def test_credential_table_denies_direct_end_user_access(workspace):
    await credentials.save(workspace["id"], "exa", "private")
    for role in ("authenticated", "anon"):
        assert not await db.fetchval(
            "SELECT has_table_privilege($1, 'workspace_provider_keys', 'SELECT')", role
        )
    assert await db.fetchval(
        "SELECT relrowsecurity FROM pg_class WHERE oid = 'workspace_provider_keys'::regclass"
    )


async def test_architect_rejects_unavailable_nodes_and_inserts_extraction(
    workspace, empty_deployment
):
    from core.agents.architect import run_architect

    empty_deployment.openai_api_key = "platform-llm"
    empty_deployment.tavily_api_key = "platform-search"
    graph = {
        "nodes": [
            {
                "id": "search",
                "kind": "serp_discovery",
                "inputs": [],
                "config": {"queries": ["companies"]},
            },
            {
                "id": "send",
                "kind": "enroll_sequence",
                "inputs": ["search"],
                "config": {"steps": [{"prompt": "Hi"}]},
            },
        ]
    }
    bad = {
        "nodes": [
            {
                "id": "search",
                "kind": "exa_discovery",
                "inputs": [],
                "config": {"query": "companies"},
            },
            graph["nodes"][1],
        ]
    }

    def response(payload=None):
        return type(
            "Response",
            (),
            {
                "credits": 0,
                "text": "Done",
                "tool_calls": []
                if payload is None
                else [{"id": "call", "name": "propose_blueprint", "input": payload}],
            },
        )()

    fake = type(
        "LLM", (), {"chat": AsyncMock(side_effect=[response(bad), response(graph), response()])}
    )()
    ctx = context(workspace, await make_campaign(workspace), "architect", {})
    output = await run_architect(ctx.usage, history=[], llm=fake)
    assert output.graph is not None
    assert any(n["kind"] == "extract_organisations" for n in output.graph["nodes"])
    assert "Unavailable node kinds: exa_discovery" in str(
        fake.chat.call_args_list[1].kwargs["messages"]
    )


async def test_provider_errors_do_not_echo_customer_credentials(workspace, monkeypatch):
    import httpx

    from core.providers.base import Provider

    async def failed_request(*args, **kwargs):
        return httpx.Response(401, text="echo-secret-test-key")

    monkeypatch.setattr(httpx.AsyncClient, "request", failed_request)
    provider = Provider("echo-secret-test-key")
    with pytest.raises(ProviderError) as error:
        await provider._request("GET", "https://vendor.invalid")
    assert "echo-secret" not in str(error.value)


async def test_apollo_search_then_enrichment_scoped_to_domain(workspace, monkeypatch):
    provider = ApolloProvider("fake-apollo")
    request = AsyncMock(
        side_effect=[
            {"people": [{"id": "one"}, {"id": "two"}, None]},
            {
                "matches": [
                    None,
                    {"email": "hello@acme.com", "first_name": "A", "email_status": "verified"},
                    {"email": "wrong@other.com"},
                ]
            },
        ]
    )
    meter = AsyncMock()
    monkeypatch.setattr(provider, "_request", request)
    monkeypatch.setattr(provider, "_meter", meter)
    ctx = context(workspace, await make_campaign(workspace), "find_contact", {})
    found = await provider.domain_search(ctx.usage, "acme.com")
    assert [c.email for c in found] == ["hello@acme.com"]
    assert found[0].source == "apollo"
    assert request.call_args_list[0].kwargs["json_body"]["q_organization_domains_list"] == [
        "acme.com"
    ]
    assert request.call_args_list[1].kwargs["json_body"]["details"] == [
        {"id": "one"},
        {"id": "two"},
    ]
    assert meter.call_count == 2


async def test_vendor_failure_falls_back(workspace):
    first = type(
        "Vendor",
        (),
        {
            "name": "tomba",
            "domain_search": AsyncMock(
                side_effect=ProviderError("tomba", "no access", retryable=False)
            ),
        },
    )()
    second = type(
        "Vendor",
        (),
        {"name": "apollo", "domain_search": AsyncMock(return_value=[Contact("hi@acme.com")])},
    )()
    ctx = context(workspace, await make_campaign(workspace), "find_contact", {})
    assert (await ContactCascade([first, second]).domain_search(ctx.usage, "acme.com"))[
        0
    ].source == "apollo"


async def test_llm_contact_flag_blocks_enrollment_even_if_verified(workspace):
    await fund_for_contacts(workspace)
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"], campaign, [{"external_key": "acme", "domain": "acme.com"}]
    )
    ctx = context(workspace, campaign, "find_contact", {}, ids)
    ctx.fetch_provider = FakeFetcher(Page("https://acme.com", 200, "Acme", "No contact", []))
    ctx.search_provider = FakeSearch([result("https://acme.com", content="Acme contact")])
    ctx.llm_provider = FakeLLM({"email": "guess@acme.com", "contact_name": "Guessed Person"})
    ctx.verify_provider = OfflineVerifier()
    await handlers.find_contact(ctx)
    row = (await leads.get_many(ids))[0]
    assert row["data"]["contact_inferred"] is True
    await leads.merge_data(ids[0], {"email_status": "valid"})
    enroll = context(
        workspace, campaign, "enroll_sequence", {"steps": [{"prompt": "Hi", "delay_days": 0}]}, ids
    )
    output = await handlers.enroll_sequence(enroll)
    assert output.lead_ids == [] and output.stats["skipped_inferred_contact"] == 1
    assert await db.fetchval("SELECT count(*) FROM enrollments") == 0
    assert (await leads.get_many(ids))[0]["email"] == "guess@acme.com"
    # Real published evidence replaces the inference flag and permits enrollment.
    ctx.fetch_provider = FakeFetcher(
        Page("https://acme.com/contact", 200, "Contact", "Email editor@acme.com", [])
    )
    await handlers.find_contact(ctx)
    assert (await leads.get_many(ids))[0]["data"]["contact_inferred"] is False
    assert (await handlers.enroll_sequence(enroll)).lead_ids == ids


async def test_llm_cannot_attach_another_company_email(workspace):
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"], campaign, [{"external_key": "acme", "domain": "acme.com"}]
    )
    ctx = context(
        workspace, campaign, "find_contact", {"max_contact_pages": 0, "use_vendor": False}, ids
    )
    ctx.search_provider = FakeSearch([result("https://acme.com")])
    ctx.llm_provider = FakeLLM({"email": "person@unrelated.com"})
    ctx.verify_provider = OfflineVerifier()
    assert (await handlers.find_contact(ctx)).stats["found"] == 0
    assert (await leads.get_many(ids))[0]["email"] == ""


async def test_organisation_fanout_grounding_dedupe_and_research(workspace):
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"],
        campaign,
        [
            {"external_key": "page1", "url": "https://directory.com/list1"},
            {"external_key": "page2", "url": "https://directory.com/list2"},
        ],
    )
    ctx = context(workspace, campaign, "extract_organisations", {}, ids)
    ctx.fetch_provider = FakeFetcher(
        Page(
            "https://directory.com/list",
            200,
            "Companies",
            "Acme makes widgets. Beta builds tools.",
            ["https://www.acme.com/about", "https://beta.com"],
        )
    )
    ctx.llm_provider = FakeLLM(
        {
            "organisations": [
                {"name": "Acme", "domain": "WWW.ACME.COM", "evidence": "Acme makes widgets."},
                {"name": "Beta", "domain": "beta.com", "evidence": "Beta builds tools."},
                {"name": "Acme", "domain": "invented.com", "evidence": "Acme makes widgets."},
                {"name": "Invented", "domain": "beta.com", "evidence": "Not on page"},
            ]
        }
    )
    first = await handlers.extract_organisations(ctx)
    second = await handlers.extract_organisations(ctx)
    assert first.lead_ids == second.lead_ids and len(first.lead_ids) == 2
    assert first.stats["rejected_ungrounded"] == 4
    assert await db.fetchval("SELECT count(*) FROM leads WHERE campaign_id = $1", campaign) == 4
    rows = await leads.get_many(first.lead_ids)
    assert {r["data"]["domain"] for r in rows} == {"acme.com", "beta.com"}
    assert all(len(r["data"]["organisation_sources"]) == 2 for r in rows)
    research = context(
        workspace,
        campaign,
        "research_entity",
        {"fields": [{"key": "angle", "description": "Why"}]},
        first.lead_ids,
    )
    research.search_provider = FakeSearch([])
    research.fetch_provider = FakeFetcher(Page("https://acme.com", 200, "Home", "Product", []))
    research.llm_provider = FakeLLM({"angle": "Evidence"})
    await handlers.research_entity(research)
    assert set(research.search_provider.queries) == {"acme.com", "beta.com"}


async def test_organisation_fetch_failure_does_not_promote_directory(workspace):
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"], campaign, [{"external_key": "page", "url": "https://directory.com"}]
    )
    ctx = context(workspace, campaign, "extract_organisations", {}, ids)
    ctx.fetch_provider = type(
        "Fetcher",
        (),
        {"fetch": AsyncMock(side_effect=ProviderError("http", "failed", retryable=False))},
    )()
    output = await handlers.extract_organisations(ctx)
    assert not output.lead_ids and output.stats["failed_pages"] == 1
    assert len(await leads.get_many(ids)) == 1


@pytest.mark.parametrize(
    "url",
    ["127.0.0.1", "localhost", "http://user:pass@acme.com", "file://acme.com", "foo.local", "::1"],
)
def test_organisation_rejects_unsafe_domains(url):
    assert not handlers.organisation_domain(url)


def test_extraction_wiring_is_idempotent_and_preserves_original():
    graph = {
        "nodes": [
            {
                "id": "search",
                "kind": "serp_discovery",
                "inputs": [],
                "config": {"queries": ["companies"]},
            },
            {
                "id": "research",
                "kind": "research_entity",
                "inputs": ["search"],
                "config": {"fields": [{"key": "angle"}]},
            },
            {
                "id": "send",
                "kind": "enroll_sequence",
                "inputs": ["research"],
                "config": {"steps": [{"prompt": "Hi"}]},
            },
        ]
    }
    normal = blueprint.with_organisation_extraction(graph)
    assert normal == blueprint.with_organisation_extraction(normal)
    assert graph["nodes"][1]["inputs"] == ["search"]
    assert normal["nodes"][1]["inputs"] == ["search_organisations"]
    assert len(blueprint.validate(normal).nodes) == 4
