"""Company discovery tests. Synthetic sources; real persistence in integration cases."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core import db
from core.errors import BudgetExceeded, ProviderError, ValidationError
from core.nodes import blueprint, handlers, registry
from core.nodes import company_discovery as cd
from core.providers.fetch import Page, page_metadata
from core.repositories import leads
from tests.conftest import requires_db
from tests.test_execution import context, make_campaign, result

BRIEF = "mid-high ticket custom AI clients in India"
PLAN = {
    "brief": BRIEF,
    "adapters": ["job_postings", "funding_news", "directories"],
    "roles": ["operations analyst"],
    "categories": ["logistics"],
    "location": "India",
    "target_count": 2,
    "max_rounds": 4,
    "max_candidates": 20,
    "max_search_queries": 12,
}


def test_existing_scraper_extracts_metadata_and_job_organisation():
    metadata = page_metadata("""<html><head><meta name="description" content="Hiring in India">
      <script type="application/ld+json">{"@type":"JobPosting","title":"Operations analyst",
      "hiringOrganization":{"@type":"Organization","name":"Fixture Logistics","url":"https://fixture.test/about"}}</script>
      <script type="application/ld+json">invalid</script></head></html>""")
    page = Page("https://jobs.test/1", 200, "Job", "Job", [], metadata)
    candidates = cd.structured_candidates(page, "job_postings")
    assert candidates[0].name == "Fixture Logistics"
    assert candidates[0].homepage_hint == "https://fixture.test"
    assert "Operations analyst" in candidates[0].evidence
    assert candidates[0].evidence_url == "https://jobs.test/1"
    assert metadata["description"] == "Hiring in India"
    assert cd.structured_candidates(page, "funding_news") == []


@pytest.mark.parametrize("adapter", cd.ADAPTERS)
def test_adapters_use_buyer_roles_categories_and_location(adapter):
    queries = [q for i in range(4) for q in cd.SOURCES[adapter].queries(PLAN, i)]
    assert len(queries) == len(set(queries))
    assert all("India" in q for q in queries)
    term = "operations analyst" if adapter == "job_postings" else "logistics"
    assert all(term in q and "custom AI clients" not in q for q in queries)


@pytest.mark.parametrize(
    "patch",
    [
        {"adapters": ["fake"]},
        {"target_count": 0},
        {"max_rounds": 99},
        {"roles": []},
        {"categories": []},
        {"max_candidates": True},
    ],
)
def test_invalid_discovery_plans_are_rejected(patch):
    with pytest.raises(ValidationError):
        cd.plan({**PLAN, **patch})


def test_new_graph_paths_always_cross_resolution_and_gate():
    graph = {
        "nodes": [
            {"id": "source", "kind": "company_discovery", "inputs": [], "config": dict(PLAN)},
            {
                "id": "research",
                "kind": "research_entity",
                "inputs": ["source"],
                "config": {"fields": [{"key": "angle"}]},
            },
            {
                "id": "send",
                "kind": "enroll_sequence",
                "inputs": ["research", "source"],
                "config": {"steps": [{"prompt": "Hi"}]},
            },
        ]
    }
    normal = blueprint.with_company_pipeline(graph)
    assert normal == blueprint.with_company_pipeline(normal)
    bp = blueprint.validate(normal)
    gate = next(n for n in bp.nodes if n["kind"] == "operating_company_gate")
    assert bp.by_id()["research"]["inputs"] == [gate["id"]]
    assert bp.by_id()["send"]["inputs"] == ["research", gate["id"]]
    assert gate["config"]["target_count"] == 2
    assert graph["nodes"][1]["inputs"] == ["source"]
    assert "serp_discovery" in registry.REGISTRY and "serp_discovery" in handlers.HANDLERS


def test_validate_rejects_hand_edited_company_pipeline_bypasses():
    graph = blueprint.with_company_pipeline(
        {
            "nodes": [
                {"id": "source", "kind": "company_discovery", "inputs": [], "config": PLAN},
                {
                    "id": "research",
                    "kind": "research_entity",
                    "inputs": ["source"],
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
    )
    nodes = {node["kind"]: node for node in graph["nodes"]}

    nodes["research_entity"]["inputs"] = [nodes["resolve_company_domains"]["id"]]
    with pytest.raises(ValidationError, match="operating_company_gate"):
        blueprint.validate(graph)

    nodes["research_entity"]["inputs"] = [nodes["company_discovery"]["id"]]
    with pytest.raises(ValidationError, match="resolve_company_domains"):
        blueprint.validate(graph)


@requires_db
async def test_adapter_rejects_hallucinated_company_and_url(workspace):
    ctx = context(workspace, await make_campaign(workspace), "company_discovery", PLAN)
    ctx.fetch_provider = type(
        "Fetcher",
        (),
        {"fetch": AsyncMock(side_effect=ProviderError("http", "blocked", retryable=False))},
    )()
    ctx.llm_provider = type(
        "LLM",
        (),
        {
            "json_object": AsyncMock(
                return_value=(
                    {
                        "companies": [
                            {
                                "name": "Fixture Logistics",
                                "evidence": "Fixture Logistics raised funding.",
                                "homepage": "https://invented.test",
                            },
                            {
                                "name": "Invented",
                                "evidence": "Not in the source",
                                "homepage": "https://invented.test",
                            },
                        ]
                    },
                    None,
                )
            )
        },
    )()
    found = await cd.extract_candidates(
        ctx,
        cd.SOURCES["funding_news"],
        result("https://publisher.test/story", content="Fixture Logistics raised funding."),
        PLAN,
    )
    assert len(found) == 1 and found[0].homepage_hint == ""
    assert found[0].evidence_url == "https://publisher.test/story"


@requires_db
async def test_resolution_uses_observed_root_only(workspace):
    ctx = context(workspace, await make_campaign(workspace), "resolve_company_domains", PLAN)
    ctx.search_provider = type(
        "Search",
        (),
        {
            "search": AsyncMock(
                return_value=[
                    result("https://www.fixture.test/careers?source=jobs", "Fixture Logistics")
                ]
            )
        },
    )()
    ctx.llm_provider = type(
        "LLM",
        (),
        {
            "json_object": AsyncMock(
                return_value=({"homepage": "https://fixture.test", "reason": "Official"}, None)
            )
        },
    )()
    row = {"data": {"company_name": "Fixture Logistics", "company_evidence": "Hiring in India"}}
    resolved = await cd.resolve_one(ctx, row, PLAN)
    assert resolved["url"] == "https://fixture.test" and resolved["domain"] == "fixture.test"
    ctx.llm_provider.json_object.return_value = ({"homepage": "https://invented.test"}, None)
    assert (await cd.resolve_one(ctx, row, PLAN))["resolution_status"] == "unresolved"


def decision(category="operating_company", **overrides):
    return {
        "classification": category,
        "identity_match": True,
        "location_match": True,
        "size_fit": True,
        "buyer_fit": True,
        "reason": "Evidence-based fixture decision",
        "identity_evidence": "Fixture Logistics operates warehouses.",
        "location_evidence": "Headquarters in India.",
        **overrides,
    }


@requires_db
@pytest.mark.parametrize("category", cd.CLASSES)
async def test_gate_excludes_all_nonoperating_classes(workspace, category):
    ctx = context(workspace, await make_campaign(workspace), "operating_company_gate", PLAN)
    ctx.fetch_provider = type(
        "Fetcher",
        (),
        {
            "fetch": AsyncMock(
                return_value=Page(
                    "https://fixture.test/about",
                    200,
                    "Fixture Logistics",
                    "Fixture Logistics operates warehouses. Headquarters in India.",
                    [],
                )
            )
        },
    )()
    ctx.llm_provider = type(
        "LLM", (), {"json_object": AsyncMock(return_value=(decision(category), None))}
    )()
    output = await cd.classify(
        ctx,
        {
            "data": {
                "company_name": "Fixture Logistics",
                "url": "https://fixture.test",
                "resolution_status": "resolved",
            }
        },
        cd.plan(PLAN),
    )
    assert output["company_gate_pass"] is (category == "operating_company")
    assert output["url"] == "https://fixture.test"


def gate_context(workspace, campaign_id, page, override, plan=None):
    ctx = context(workspace, campaign_id, "operating_company_gate", plan or PLAN)
    ctx.fetch_provider = type("Fetcher", (), {"fetch": AsyncMock(return_value=page)})()
    ctx.llm_provider = type(
        "LLM", (), {"json_object": AsyncMock(return_value=(decision(**override), None))}
    )()
    return ctx


HOMEPAGE = Page(
    "https://fixture.test",
    200,
    "Fixture Logistics",
    "Fixture Logistics operates warehouses. Headquarters in India.",
    [],
)


@requires_db
@pytest.mark.parametrize(
    "override",
    [
        {"identity_evidence": "Invented evidence"},
        {"identity_evidence": ""},
        {"identity_evidence": "   "},
    ],
)
async def test_an_ungrounded_identity_quote_is_advisory_not_a_rejection(workspace, override):
    """The quote is kept as evidence and flagged, but no longer decides the gate.

    Held to a verbatim quote it rejected real companies whose homepage said little about
    them, or said it in an image, without ever catching a listing the classification had
    not caught already.
    """
    ctx = gate_context(workspace, await make_campaign(workspace), HOMEPAGE, override)
    output = await cd.classify(
        ctx,
        {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
        cd.plan(PLAN),
    )
    assert output["company_gate_pass"] is True
    assert output["company_gate_advisory"]["identity_evidence_grounded"] is False
    assert output["company_gate_detail"] == ""


@requires_db
async def test_only_an_explicit_buyer_fit_false_rejects(workspace):
    """A clear no from the model is a rejection, with its sentence kept as the detail."""
    ctx = gate_context(
        workspace,
        await make_campaign(workspace),
        HOMEPAGE,
        {"buyer_fit": False, "reason": "Sells the same thing the brief's author sells."},
    )
    output = await cd.classify(
        ctx,
        {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
        cd.plan(PLAN),
    )
    assert output["company_gate_pass"] is False
    assert output["company_gate_reason"] == "buyer_fit_rejected"
    assert output["company_gate_detail"] == (
        "operating_company: Sells the same thing the brief's author sells."
    )


@requires_db
@pytest.mark.parametrize("buyer_fit", [None, "true"])
async def test_an_undecided_buyer_fit_is_given_the_benefit_of_the_doubt(workspace, buyer_fit):
    """Missing or malformed is not a no. A poor fit costs one unanswered email, not the run."""
    ctx = gate_context(
        workspace, await make_campaign(workspace), HOMEPAGE, {"buyer_fit": buyer_fit}
    )
    output = await cd.classify(
        ctx,
        {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
        cd.plan(PLAN),
    )
    assert output["company_gate_pass"] is True


@requires_db
@pytest.mark.parametrize(
    "override",
    [
        {"location_match": False},
        {"size_fit": False},
        {"identity_match": False},
        {"location_evidence": "Invented location"},
        {"location_evidence": ""},
    ],
)
async def test_location_and_size_signals_are_advisory_not_gating(workspace, override):
    """A homepage that never states its city or headcount is not evidence against the company.

    These signals are recorded for tuning; classification, identity and buyer fit decide.
    """
    ctx = gate_context(workspace, await make_campaign(workspace), HOMEPAGE, override)
    output = await cd.classify(
        ctx,
        {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
        cd.plan(PLAN),
    )
    assert output["company_gate_pass"] is True
    assert set(output["company_gate_advisory"]) == {
        "identity_match",
        "location_match",
        "size_fit",
        "buyer_fit",
        "identity_evidence_grounded",
        "location_evidence_grounded",
    }
    key, value = next(iter(override.items()))
    if key != "location_evidence":
        assert output["company_gate_advisory"][key] is value
    else:
        assert output["company_gate_advisory"]["location_evidence_grounded"] is False


@requires_db
async def test_non_boolean_advisory_signals_are_stored_as_null(workspace):
    ctx = gate_context(
        workspace, await make_campaign(workspace), HOMEPAGE, {"identity_match": "true"}
    )
    output = await cd.classify(
        ctx,
        {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
        cd.plan(PLAN),
    )
    assert output["company_gate_advisory"]["identity_match"] is None
    assert output["company_gate_pass"] is True


@requires_db
async def test_resolver_skips_every_candidate_with_a_recorded_status(workspace, monkeypatch):
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"],
        campaign,
        [
            {"external_key": "resolved", "resolution_status": "resolved"},
            {"external_key": "unresolved", "resolution_status": "unresolved"},
            {"external_key": "pending", "company_name": "Pending"},
        ],
    )
    resolver = AsyncMock(
        return_value={"resolution_status": "unresolved", "resolution_reason": "fixture"}
    )
    monkeypatch.setattr(cd, "resolve_one", resolver)
    ctx = context(workspace, campaign, "resolve_company_domains", PLAN)

    assert await cd.resolve_ids(ctx, ids, cd.plan(PLAN)) == ids
    resolver.assert_awaited_once()
    assert resolver.await_args.args[1]["external_key"] == "pending"


@requires_db
async def test_gate_refills_dedupes_and_stores_reasons_without_deleting(workspace, monkeypatch):
    campaign = await make_campaign(workspace)
    ctx = context(workspace, campaign, "operating_company_gate", PLAN)
    first = await leads.upsert_many(
        workspace["id"],
        campaign,
        [
            {"external_key": "publisher", "company_name": "Publisher", "domain": "publisher.test"},
            {"external_key": "buyer1", "company_name": "Buyer1", "domain": "buyer1.test"},
        ],
    )
    extra = await leads.upsert_many(
        workspace["id"],
        campaign,
        [
            {"external_key": "duplicate", "company_name": "Buyer1", "domain": "buyer1.test"},
            {"external_key": "buyer2", "company_name": "Buyer2", "domain": "buyer2.test"},
        ],
    )
    ctx.input_lead_ids = first

    async def classify(_ctx, row, config):
        domain = row["data"]["domain"]
        good = domain != "publisher.test"
        return {
            "company_class": "operating_company" if good else "publisher",
            "company_gate_pass": good,
            "company_gate_reason": "buyer" if good else "publisher",
            "domain": domain,
        }

    monkeypatch.setattr(cd, "classify", classify)
    refill = AsyncMock(return_value=extra)
    monkeypatch.setattr(cd, "discover", refill)
    monkeypatch.setattr(cd, "resolve_ids", AsyncMock(return_value=extra))
    output = await cd.operating_company_gate(ctx)
    assert len(output.lead_ids) == 2 and output.stats["shortfall"] == 0
    assert refill.await_count == 1
    assert {r["data"]["domain"] for r in await leads.get_many(output.lead_ids)} == {
        "buyer1.test",
        "buyer2.test",
    }
    rows = await leads.get_many(first + extra)
    assert len(rows) == 4
    assert {r["data"]["company_gate_reason"] for r in rows} >= {"publisher", "duplicate_domain"}


@requires_db
async def test_empty_refills_stop_with_honest_shortfall(workspace, monkeypatch):
    ctx = context(workspace, await make_campaign(workspace), "operating_company_gate", PLAN)
    refill = AsyncMock(return_value=[])
    monkeypatch.setattr(cd, "discover", refill)
    output = await cd.operating_company_gate(ctx)
    assert output.lead_ids == [] and output.stats["shortfall"] == 2
    assert refill.await_count == 3 and output.stats["rounds"] == 4


@requires_db
async def test_gate_resume_uses_its_own_persisted_refill_state(workspace, monkeypatch):
    from core.repositories import campaigns

    config = {**PLAN, "target_count": 1, "max_rounds": 2}
    campaign = await make_campaign(workspace)
    graph = blueprint.with_company_pipeline(
        {
            "nodes": [
                {"id": "source", "kind": "company_discovery", "inputs": [], "config": config},
                {
                    "id": "send",
                    "kind": "enroll_sequence",
                    "inputs": ["source"],
                    "config": {"steps": [{"prompt": "Hi"}]},
                },
            ]
        }
    )
    saved = await campaigns.save_blueprint(campaign, graph)
    run = await campaigns.start_run(campaign, workspace["id"], saved["id"])
    gate = next(node for node in graph["nodes"] if node["kind"] == "operating_company_gate")
    refill_id = (
        await leads.upsert_many(
            workspace["id"],
            campaign,
            [{"external_key": "refill", "company_name": "Refill Buyer"}],
        )
    )[0]
    ctx = context(workspace, campaign, "operating_company_gate", gate["config"])
    ctx.run_id = run["id"]
    ctx.node_id = gate["id"]

    async def discover_round(_ctx, _config, round_index, state, _limit, _widen=False):
        assert round_index == 1
        state.update(queries=["round one query"], pages=["https://source.test"], next_round=2)
        return [refill_id]

    discovery = AsyncMock(side_effect=discover_round)
    resolution = AsyncMock(
        side_effect=[BudgetExceeded(campaign_id=campaign, cap=1, spent=1), [refill_id]]
    )
    monkeypatch.setattr(cd, "discover", discovery)
    monkeypatch.setattr(cd, "resolve_ids", resolution)
    monkeypatch.setattr(
        cd,
        "classify",
        AsyncMock(
            return_value={
                "company_class": "operating_company",
                "company_gate_pass": True,
                "company_gate_reason": "buyer",
                "domain": "refill.test",
            }
        ),
    )

    with pytest.raises(BudgetExceeded):
        await cd.operating_company_gate(ctx)
    persisted = await db.fetchval(
        "SELECT stats->'discovery_state' FROM node_runs WHERE run_id=$1 AND node_id=$2",
        run["id"],
        gate["id"],
    )
    assert persisted["next_round"] == 2
    assert persisted["refill_lead_ids"] == [refill_id]

    resumed = await cd.operating_company_gate(ctx)
    assert resumed.lead_ids == [refill_id]
    assert discovery.await_count == 1
    assert resolution.await_count == 2


@requires_db
async def test_discovery_honours_campaign_budget_before_vendor_call(workspace):
    campaign = await make_campaign(workspace)
    await db.execute("UPDATE campaigns SET budget_credits=1, spent_credits=1 WHERE id=$1", campaign)
    ctx = context(workspace, campaign, "company_discovery", PLAN)
    search = AsyncMock()
    ctx.search_provider = type("Search", (), {"search": search})()
    with pytest.raises(BudgetExceeded):
        await cd.company_discovery(ctx)
    search.assert_not_awaited()


@requires_db
async def test_company_inputs_cannot_cross_workspaces(workspace):
    campaign = await make_campaign(workspace)
    other_campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(workspace["id"], other_campaign, [{"external_key": "other"}])
    ctx = context(workspace, campaign, "operating_company_gate", PLAN, ids)
    with pytest.raises(ValidationError):
        await cd.operating_company_gate(ctx)


def test_malformed_structured_metadata_is_ignored():
    page = Page(
        "https://directory.test",
        200,
        "",
        "",
        [],
        {"json_ld": [{"@graph": 7}, {"@type": "ItemList", "itemListElement": 8}]},
    )
    assert cd.structured_candidates(page, "directories") == []


@pytest.mark.parametrize("destination", ["http://127.0.0.1/secret", "http://metadata.internal/"])
async def test_source_scraping_revalidates_redirect_destinations(monkeypatch, destination):
    import httpx

    from core.providers.base import UsageContext
    from core.providers.fetch import HttpFetchProvider

    fetched = []

    def transport(request):
        fetched.append(str(request.url))
        return httpx.Response(302, headers={"location": destination})

    client = httpx.AsyncClient
    monkeypatch.setattr("core.providers.fetch._is_public_host", lambda host: host == "public.test")
    monkeypatch.setattr(
        "core.providers.fetch.httpx.AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(transport), **kw),
    )
    with pytest.raises(ProviderError, match="non-public"):
        await HttpFetchProvider().fetch(
            UsageContext(workspace_id="fixture"), "https://public.test/"
        )
    assert fetched == ["https://public.test/"]


def test_shared_source_plans_must_merge_after_the_gate():
    graph = {
        "nodes": [
            {"id": s, "kind": "company_discovery", "config": PLAN, "inputs": []} for s in ("a", "b")
        ]
        + [{"id": "resolve", "kind": "resolve_company_domains", "inputs": ["a", "b"]}]
    }
    with pytest.raises(ValidationError, match="single source plan"):
        blueprint.with_company_pipeline(graph)


def test_cost_preview_matches_the_candidate_ceiling_the_gate_actually_runs_to():
    """Candidates track `target_count * overfetch_factor`, not `* max_rounds`.

    `max_rounds` only bounds extra refill rounds on a resumed run, which is not the
    default path -- multiplying by it inflated every estimate by a constant factor
    regardless of campaign size, which is why the old preview ran 3-10x over real spend.
    """
    nodes = [
        {"id": k, "kind": k, "config": PLAN}
        for k in ("company_discovery", "resolve_company_domains", "operating_company_gate")
    ]
    cost = registry.estimate_cost({"nodes": nodes}, expected_leads=2)
    # What is under test is the candidate ceiling, not the price of an operation, so the
    # per-unit cost comes from the registry's own model. Pinning credit literals here made
    # this test fail for the unrelated reason that a vendor was repriced.
    per_candidate_resolve = registry._estimate(searches=1, calls=1)
    per_candidate_gate = registry._estimate(calls=1)
    per_query = registry._estimate(searches=1, calls=10)
    # PLAN: target_count=2, overfetch_factor=3 (default) -> candidates = min(20, 6) = 6.
    assert cost.per_node["resolve_company_domains"] == 6 * per_candidate_resolve
    assert cost.per_node["operating_company_gate"] == 6 * per_candidate_gate
    # queries = ceil(6 / 10) * 3 adapters = 3, capped at max_search_queries=12.
    assert cost.per_node["company_discovery"] == 3 * per_query
    standalone = registry.estimate_cost(
        {"nodes": [{"kind": "resolve_company_domains", "config": {}}]}
    )
    assert standalone.total_credits > 0


def test_invalid_gate_plan_is_rejected_before_execution():
    graph = {
        "nodes": [
            {
                "id": "source",
                "kind": "seed_input",
                "inputs": [],
                "config": {"values": ["fixture.test"]},
            },
            {
                "id": "gate",
                "kind": "operating_company_gate",
                "inputs": ["source"],
                "config": {**PLAN, "max_rounds": 99},
            },
            {
                "id": "send",
                "kind": "enroll_sequence",
                "inputs": ["gate"],
                "config": {"steps": [{"prompt": "Hi"}]},
            },
        ]
    }
    with pytest.raises(ValidationError, match="max_rounds"):
        blueprint.validate(graph)


def test_new_nodes_require_search_and_llm_credentials(monkeypatch):
    from core.config import get_settings
    from core.providers.credentials import Credentials

    monkeypatch.setattr(get_settings(), "llm_provider", "openai")
    kinds = {"company_discovery", "resolve_company_domains", "operating_company_gate"}
    for values in ({}, {"tavily": ("fixture",)}, {"openai": ("fixture",)}):
        assert not kinds & {n["kind"] for n in registry.describe_all(Credentials(values))}
    configured = Credentials({"openai": ("fixture",), "tavily": ("fixture",)})
    assert kinds <= {n["kind"] for n in registry.describe_all(configured)}


async def test_architect_proposal_inserts_company_gate_and_requested_count(monkeypatch):
    from core.agents import architect
    from core.config import get_settings
    from core.providers.base import UsageContext
    from core.providers.credentials import Credentials

    monkeypatch.setattr(get_settings(), "llm_provider", "openai")
    monkeypatch.setattr(
        architect,
        "resolve_credentials",
        AsyncMock(return_value=Credentials({"openai": ("fixture",), "tavily": ("fixture",)})),
    )
    config = {k: v for k, v in PLAN.items() if k != "target_count"}
    graph = {
        "nodes": [
            {"id": "source", "kind": "company_discovery", "inputs": [], "config": config},
            {
                "id": "send",
                "kind": "enroll_sequence",
                "inputs": ["source"],
                "config": {"steps": [{"prompt": "Hi"}]},
            },
        ]
    }
    llm = SimpleNamespace(
        chat=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    credits=0,
                    text="",
                    tool_calls=[{"id": "proposal", "name": "propose_blueprint", "input": graph}],
                ),
                SimpleNamespace(credits=0, text="Ready for review", tool_calls=[]),
            ]
        )
    )
    output = await architect.run_architect(
        UsageContext(workspace_id="fixture"),
        history=[{"role": "user", "content": BRIEF}],
        expected_leads=7,
        llm=llm,
    )
    assert output.graph is not None
    nodes = blueprint.validate(output.graph).by_id()
    assert nodes["send"]["inputs"] == ["source_operating_company_gate"]
    assert all(n["config"]["target_count"] == 7 for n in nodes.values() if n["id"] != "send")
    system = llm.chat.call_args_list[0].kwargs["system"]
    assert "Requested lead count for this design: 7" in system
    assert all(adapter in system for adapter in cd.ADAPTERS)


@requires_db
async def test_gate_does_not_spend_on_duplicates_or_surplus(workspace, monkeypatch):
    config = {**PLAN, "target_count": 1}
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"],
        campaign,
        [{"external_key": str(i), "domain": f"buyer{i}.test"} for i in range(3)],
    )
    classifier = AsyncMock(
        return_value={
            "company_class": "operating_company",
            "company_gate_pass": True,
            "company_gate_reason": "fixture",
            "domain": "buyer0.test",
        }
    )
    monkeypatch.setattr(cd, "classify", classifier)
    output = await cd.operating_company_gate(
        context(workspace, campaign, "operating_company_gate", config, ids)
    )
    assert output.lead_ids == [ids[0]]
    assert classifier.await_count == 1
    assert all(r["stage"] == "rejected" for r in await leads.get_many(ids[1:]))


@requires_db
@pytest.mark.parametrize(
    "data,reason",
    [
        ({"resolution_status": "unresolved"}, "unresolved"),
        (
            {"resolution_status": "resolved", "url": "https://linkedin.com/jobs/view/1"},
            "source_platform_not_company",
        ),
    ],
)
async def test_unknown_or_source_domains_never_call_the_gate_model(workspace, data, reason):
    ctx = context(workspace, await make_campaign(workspace), "operating_company_gate", PLAN)
    ctx.fetch_provider = SimpleNamespace(fetch=AsyncMock())
    ctx.llm_provider = SimpleNamespace(json_object=AsyncMock())
    rejected = await cd.classify(ctx, {"data": data}, cd.plan(PLAN))
    assert rejected["company_gate_reason"] == reason
    ctx.fetch_provider.fetch.assert_not_awaited()
    ctx.llm_provider.json_object.assert_not_awaited()


@requires_db
async def test_blocked_homepage_and_classifier_failure_have_distinct_reasons(workspace):
    campaign = await make_campaign(workspace)
    blocked = context(workspace, campaign, "operating_company_gate", PLAN)
    blocked.fetch_provider = SimpleNamespace(
        fetch=AsyncMock(
            side_effect=ProviderError("http", "HTTP 403", retryable=False, upstream_status=403)
        )
    )
    blocked.llm_provider = SimpleNamespace(json_object=AsyncMock())
    row = {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}}

    rejected = await cd.classify(blocked, row, cd.plan(PLAN))
    assert rejected["company_gate_reason"] == "homepage_fetch_blocked"
    blocked.llm_provider.json_object.assert_not_awaited()

    classifier_failed = gate_context(workspace, campaign, HOMEPAGE, {})
    classifier_failed.llm_provider.json_object.side_effect = ProviderError("llm", "unavailable")
    rejected = await cd.classify(classifier_failed, row, cd.plan(PLAN))
    assert rejected["company_gate_reason"] == "classifier_failed"


@requires_db
async def test_same_brief_worker_replay_with_synthetic_sources(workspace, monkeypatch):
    """Real handlers/worker/Postgres; only external services are deterministic fixtures.

    This proves mechanics, not live lead quality. No real company/contact names are used.
    """
    from core.nodes.context import NodeContext
    from core.repositories import campaigns
    from tests.test_budget import node_job
    from tests.test_execution import FakeSearch
    from worker.handlers.campaign import run_node

    classes = {
        "p01": "publisher",
        "v01": "vendor_competitor",
        "e01": "too_large",
        "d01": "directory",
        "c01": "operating_company",
        "c02": "operating_company",
    }
    pages = {}
    for alias in classes:
        home = f"https://{alias}.test"
        pages[home] = Page(
            home, 200, alias, f"{alias} operates its business. Headquarters in India.", []
        )

    def job(alias):
        url = f"https://jobs.test/{alias}"
        pages[url] = Page(
            url,
            200,
            "Hiring",
            "Hiring operations analysts in India",
            [],
            {
                "json_ld": [
                    {
                        "@type": "JobPosting",
                        "title": "Operations analyst",
                        "hiringOrganization": {"name": alias, "url": f"https://{alias}.test"},
                    }
                ]
            },
        )
        return result(url)

    first_jobs, refill_jobs = [job("p01"), job("c01")], [job("c02")]
    funding_url = "https://news.test/funding"
    pages[funding_url] = Page(
        funding_url, 200, "Funding", "v01 raised funding in India.", ["https://v01.test"]
    )
    directory_url = "https://list.test/logistics"
    pages[directory_url] = Page(
        directory_url,
        200,
        "Directory",
        "India logistics",
        [],
        {
            "json_ld": [
                {
                    "@type": "ItemList",
                    "itemListElement": [
                        {"item": {"name": alias, "url": f"https://{alias}.test"}}
                        for alias in ("d01", "e01")
                    ],
                }
            ]
        },
    )
    queries = []

    async def search(_usage, query, **kwargs):
        queries.append(query)
        if "hiring careers" in query:
            return first_jobs
        if "site:naukri.com" in query:
            return refill_jobs
        if "raised funding startup" in query:
            return [result(funding_url)]
        if "companies directory" in query:
            return [result(directory_url)]
        return []

    async def model(_usage, *, instruction, schema, **kwargs):
        payload = json.loads(instruction)
        if "companies" in schema["properties"]:
            return {
                "companies": [
                    {
                        "name": "v01",
                        "evidence": "v01 raised funding in India.",
                        "homepage": "https://v01.test",
                    }
                ]
            }, None
        if "candidates" in payload:
            return {"homepage": next(iter(payload["candidates"])), "reason": "fixture"}, None
        alias = payload["company"]
        return decision(classes[alias], identity_evidence=f"{alias} operates its business."), None

    async def fetch(_usage, url):
        return pages[url]

    # Actual legacy source emits the source domains, not the buyers mentioned inside.
    before_campaign = await make_campaign(workspace)
    before_ctx = context(workspace, before_campaign, "serp_discovery", {"queries": [BRIEF]})
    before_ctx.search_provider = FakeSearch(
        [result(f"https://{alias}.test/article") for alias in ("p01", "v01", "e01")]
    )
    before = await handlers.serp_discovery(before_ctx)
    assert len(before.lead_ids) == 3

    monkeypatch.setattr(
        NodeContext, "search", AsyncMock(return_value=SimpleNamespace(search=search))
    )
    monkeypatch.setattr(
        NodeContext, "llm", AsyncMock(return_value=SimpleNamespace(json_object=model))
    )
    monkeypatch.setattr(NodeContext, "fetcher", lambda self: SimpleNamespace(fetch=fetch))
    campaign = await make_campaign(workspace)
    graph = blueprint.with_company_pipeline(
        {
            "nodes": [
                {"id": "source", "kind": "company_discovery", "inputs": [], "config": PLAN},
                {"id": "review", "kind": "human_review", "inputs": ["source"], "config": {}},
                {
                    "id": "send",
                    "kind": "enroll_sequence",
                    "inputs": ["review"],
                    "config": {"steps": [{"prompt": "Hi"}]},
                },
            ]
        }
    )
    saved = await campaigns.save_blueprint(campaign, graph)
    run = await campaigns.start_run(campaign, workspace["id"], saved["id"])
    for node in blueprint.validate(graph).topological_order():
        if node["kind"] in {
            "company_discovery",
            "resolve_company_domains",
            "operating_company_gate",
        }:
            job = node_job(workspace, campaign, run["id"], node["id"])
            if node["inputs"]:
                queued = await db.fetchrow(
                    "SELECT payload FROM jobs WHERE payload->>'run_id'=$1 "
                    "AND payload->>'node_id'=$2",
                    run["id"],
                    node["id"],
                )
                assert queued is not None
                job.payload.update(queued["payload"])
            await run_node(job)
    node_runs = {n["kind"]: n for n in await campaigns.node_runs(run["id"])}
    stats = node_runs["operating_company_gate"]["stats"]
    after = await cd.ordered_leads(stats["emitted"])
    assert [r["data"]["company_name"] for r in after] == ["c01", "c02"]
    assert stats["shortfall"] == 0 and stats["rounds"] == 2
    assert len(queries) == len(set(queries)) == len(stats["discovery_state"]["queries"])
    assert all(r["data"]["url"] == f"https://{r['data']['domain']}" for r in after)
    rejected = await leads.list_for_campaign(campaign, stage="rejected")
    assert {r["data"]["company_class"] for r in rejected} == set(classes.values()) - {
        "operating_company"
    }
    assert all(r["data"]["company_gate_reason"] for r in rejected)
    print(
        json.dumps(
            {
                "mode": "SYNTHETIC_FIXTURE_NOT_LIVE",
                "brief": BRIEF,
                "before": ["p01:publisher", "v01:vendor_competitor", "e01:too_large"],
                "after": ["c01:operating_company", "c02:operating_company"],
                "requested": 2,
                "accepted": 2,
                "shortfall": 0,
                "rounds": 2,
            }
        )
    )


# ─── Risk 2: typographic drift must not read as fabricated evidence ──────────────

MESSY = (
    "Zomato — India’s largest food‑delivery platform. "
    "Head office: Bengaluru, Karnataka. “We deliver”. Team of 250."
)


@pytest.mark.parametrize(
    "quote",
    [
        "India's largest food-delivery platform",  # curly apostrophe + non-breaking hyphen
        "Zomato - India's largest",  # em dash quoted back as a hyphen
        "Zomato – India’s largest",  # en dash against the page's em dash
        '"We deliver"',  # curly double quotes
        "Zomato",  # a name shorter than the old eight-character floor
        "ZOMATO — INDIA’S LARGEST",  # case
        "Head office: Bengaluru,  Karnataka",  # non-breaking and repeated whitespace
    ],
)
def test_grounded_tolerates_the_punctuation_a_model_rewrites(quote):
    assert cd.grounded(quote, MESSY)


@pytest.mark.parametrize("quote", ["", "   ", "Mumbai head office", "Team of 900"])
def test_grounded_still_rejects_absent_or_empty_evidence(quote):
    """Dropping the length floor must not let an empty quote match everything."""
    assert not cd.grounded(quote, MESSY)


def test_material_keeps_description_ahead_of_a_large_json_ld_block():
    """A single huge ld+json block used to evict the fields that carry the identity line."""
    html = (
        '<html><head><meta name="description" content="Bengaluru logistics operator">'
        '<meta property="og:site_name" content="Fixture Logistics">'
        '<script type="application/ld+json">'
        + json.dumps({"@type": "Organization", "filler": "x" * 20000})
        + "</script></head><body>Body copy.</body></html>"
    )
    metadata = page_metadata(html)
    described = {
        k: metadata[k] for k in ("description", "og:site_name", "og:type") if metadata.get(k)
    }
    material = "\n".join(
        (
            "Fixture Logistics"[:500],
            json.dumps(described)[:1000],
            json.dumps(metadata.get("json_ld") or [])[:1000],
            "Body copy."[:4500],
        )
    )
    assert cd.grounded("Bengaluru logistics operator", material)
    assert cd.grounded("Fixture Logistics", material)


@requires_db
async def test_gate_caps_stored_metadata_and_keeps_identity_fields_first(workspace):
    metadata = {
        "json_ld": [{"@type": "Organization", "filler": "x" * 100_000}],
        "description": "Bengaluru logistics operator",
        "og:site_name": "Fixture Logistics",
        "og:type": "website",
    }
    page = Page(
        "https://fixture.test",
        200,
        "Fixture Logistics",
        "Fixture Logistics operates warehouses. Headquarters in India.",
        [],
        metadata,
    )
    ctx = gate_context(workspace, await make_campaign(workspace), page, {})
    output = await cd.classify(
        ctx,
        {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
        cd.plan(PLAN),
    )
    stored = output["page_metadata"]
    assert len(json.dumps(stored).encode()) <= cd.LEAD_METADATA_MAX_BYTES
    assert list(stored)[:2] == ["description", "og:site_name"]
    assert stored["description"] == metadata["description"]
    assert stored["og:site_name"] == metadata["og:site_name"]
    assert stored["json_ld"] == []


# ─── Risk 1: a broken provider must not read as "no buyers exist" ────────────────


def config_error():
    from core.errors import ProviderConfigurationError

    return ProviderConfigurationError("tavily", "no API key configured")


@requires_db
async def test_missing_credentials_fail_the_node_instead_of_rejecting_everything(workspace):
    """A local configuration fault repairs nothing on retry and is not a verdict on a company."""
    from core.errors import ProviderConfigurationError

    ctx = context(workspace, await make_campaign(workspace), "company_discovery", PLAN)
    ctx.search_provider = type("Search", (), {"search": AsyncMock(side_effect=config_error())})()
    with pytest.raises(ProviderConfigurationError):
        await cd.discover(ctx, cd.plan(PLAN), 0, {}, 10)


@requires_db
async def test_classifier_configuration_fault_is_not_a_rejection(workspace):
    from core.errors import ProviderConfigurationError

    ctx = context(workspace, await make_campaign(workspace), "operating_company_gate", PLAN)
    ctx.fetch_provider = type("Fetcher", (), {"fetch": AsyncMock(return_value=HOMEPAGE)})()
    ctx.llm_provider = type("LLM", (), {"json_object": AsyncMock(side_effect=config_error())})()
    with pytest.raises(ProviderConfigurationError):
        await cd.classify(
            ctx,
            {"data": {"url": "https://fixture.test", "resolution_status": "resolved"}},
            cd.plan(PLAN),
        )


@requires_db
async def test_transient_source_failures_still_degrade_rather_than_raise(workspace):
    """A retryable upstream error is a counted miss, not a node failure."""
    ctx = context(workspace, await make_campaign(workspace), "company_discovery", PLAN)
    ctx.search_provider = type(
        "Search", (), {"search": AsyncMock(side_effect=ProviderError("tavily", "503"))}
    )()
    state: dict = {}
    assert await cd.discover(ctx, cd.plan(PLAN), 0, state, 10) == []
    assert state["source_errors"] > 0


@requires_db
async def test_source_pages_read_together_still_fill_the_round_in_search_order(workspace):
    """Pages are read a chunk at a time, but the round keeps the first page's company even
    when that page answers last, and a page read past the cap stays unread for later."""
    ctx = context(workspace, await make_campaign(workspace), "company_discovery", PLAN)
    names = {
        "https://a.test/story": "Alpha Logistics",
        "https://b.test/story": "Beta Freight",
        "https://c.test/story": "Gamma Cargo",
    }
    searches = []

    async def search(_usage, query, **_):
        searches.append(query)
        if len(searches) > 1:
            return []
        return [result(url, content=f"{name} raised funding.") for url, name in names.items()]

    async def model(_usage, *, instruction, **_):
        text = json.loads(instruction)["text"]
        name = next(n for n in names.values() if n in text)
        # The first page answers last: the order has to come from the search, not the clock.
        await asyncio.sleep(0.05 if name == "Alpha Logistics" else 0)
        company = {"name": name, "evidence": f"{name} raised funding.", "homepage": ""}
        return {"companies": [company]}, None

    ctx.search_provider = SimpleNamespace(search=search)
    ctx.fetch_provider = SimpleNamespace(
        fetch=AsyncMock(side_effect=ProviderError("http", "blocked", retryable=False))
    )
    ctx.llm_provider = SimpleNamespace(json_object=model)
    state: dict = {}

    ids = await cd.discover(ctx, cd.plan(PLAN), 0, state, 1)

    assert [row["data"]["company_name"] for row in await leads.get_many(ids)] == ["Alpha Logistics"]
    assert state["pages"] == ["https://a.test/story"]


@requires_db
async def test_failing_sources_are_reported_as_failing_not_exhausted(workspace, monkeypatch):
    """An outage and an honest shortfall both end empty; the stop reason must tell them apart."""
    campaign_id = await make_campaign(workspace)
    ctx = context(workspace, campaign_id, "operating_company_gate", {**PLAN, "target_count": 5})
    lead_ids = await leads.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {
                "external_key": f"company-candidate:{i}",
                "company_name": f"Fixture {i}",
                "url": "https://fixture.test",
                "resolution_status": "resolved",
            }
            for i in range(4)
        ],
    )
    ctx.input_lead_ids = lead_ids
    monkeypatch.setattr(
        cd,
        "classify",
        AsyncMock(
            return_value={
                "company_class": "unknown",
                "company_gate_pass": False,
                "company_gate_reason": "classifier_failed",
            }
        ),
    )
    monkeypatch.setattr(cd, "discover", AsyncMock(return_value=[]))
    monkeypatch.setattr(cd, "resolve_ids", AsyncMock(return_value=[]))
    output = await cd.operating_company_gate(ctx)
    assert output.stats["gate_errors"] == 4
    assert output.stats["stop_reason"] == "sources_failing"
    assert output.stats["accepted"] == 0


# ─── Risk 8: the gate must judge against the brief, not a hardcoded industry ─────


def test_prompts_do_not_hardcode_one_brief():
    import inspect

    from core.agents import architect

    gate_source = inspect.getsource(cd.classify)
    for banned in ("custom AI", "mid-market", "enterprise vendor"):
        assert banned not in gate_source, f"gate prompt still names {banned!r}"
        assert banned not in architect.SYSTEM, f"architect prompt still names {banned!r}"
    assert "brief alone defines who counts as a buyer" in gate_source


# ─── Recall: the resolution miss that ate 51 of 71 live candidates ───────────────


def fixture_page(url, title, text="Fixture body copy.", *, site_name=None, links=None):
    metadata = {"json_ld": []}
    if site_name:
        metadata["og:site_name"] = site_name
    return Page(url, 200, title, text, links or [], metadata)


# What a search for a Bengaluru venue actually returns: listings, review pages and a
# wedding directory. Every one of these is a real page and none is the venue's own site,
# which is why the first pass correctly refuses all of them -- and why refusing was the
# end of the candidate. Each mentions the venue in its body copy, so a check looser than
# "the page introduces itself as this company" would resolve straight into an aggregator.
NOISE = {
    "https://zomatoclone.test": fixture_page(
        "https://zomatoclone.test",
        "Zomatoclone — Order Food Online in Bengaluru",
        "Jayamahal Palace, Bengaluru. 4.1 stars, 320 reviews. Book a table.",
        site_name="Zomatoclone",
    ),
    "https://venuejunction.test": fixture_page(
        "https://venuejunction.test",
        "Venue Junction: Book Banquet Halls & Party Places in Bangalore",
        "Jayamahal Palace · Ozone Banquets · The Grandeur Hall · 1,240 venues listed.",
        site_name="Venue Junction",
    ),
    "https://eventtimes.test": fixture_page(
        "https://eventtimes.test",
        "Bengaluru Event Times | Weddings, Venues, Culture",
        "The 10 best wedding venues in Bengaluru, including Jayamahal Palace.",
        site_name="Bengaluru Event Times",
    ),
}
VENUE = fixture_page(
    "https://jayamahalpalace.test",
    "Jayamahal Palace — Heritage Venue in Bengaluru",
    "A 1930s palace hosting weddings, conferences and receptions.",
    site_name="Jayamahal Palace",
)
BENGALURU = {**PLAN, "categories": ["banquet hall"], "location": "Bengaluru"}


def resolution_context(workspace, campaign, pages, first, second):
    """A resolver whose first-pass candidate list holds nothing it can honestly pick."""
    ctx = context(workspace, campaign, "resolve_company_domains", BENGALURU)
    queries = []

    async def search(_usage, query, **_):
        queries.append(query)
        return [result(url) for url in (second if "official site" in query else first)]

    async def fetch(_usage, url):
        if url not in pages:
            raise ProviderError("http", f"HTTP 404 for {url}", retryable=False)
        return pages[url]

    ctx.search_provider = SimpleNamespace(search=search)
    ctx.fetch_provider = SimpleNamespace(fetch=fetch)
    ctx.llm_provider = SimpleNamespace(
        json_object=AsyncMock(return_value=({"homepage": "", "reason": "all listings"}, None))
    )
    return ctx, queries


@requires_db
async def test_second_attempt_resolves_a_venue_the_candidate_list_could_not(workspace):
    """The live failure: real venue, four aggregator candidates, model rightly picks none."""
    ctx, queries = resolution_context(
        workspace,
        await make_campaign(workspace),
        {**NOISE, VENUE.url: VENUE},
        list(NOISE),
        [*NOISE, VENUE.url],
    )
    resolved = await cd.resolve_one(ctx, {"data": {"company_name": "Jayamahal Palace"}}, BENGALURU)

    assert resolved["resolution_status"] == "resolved"
    assert resolved["url"] == "https://jayamahalpalace.test"
    assert resolved["domain"] == "jayamahalpalace.test"
    assert resolved["resolution_method"] == "site_identity"
    # One extra search, phrased the way a company's own site is titled -- not a repeat.
    assert queries == [
        '"Jayamahal Palace" Bengaluru official company website',
        '"Jayamahal Palace" official site Bengaluru',
    ]


@requires_db
async def test_second_attempt_reads_og_site_name_when_the_title_is_generic(workspace):
    ozone = fixture_page(
        "https://ozonebanquets.test",
        "Home",
        "Banquets and conferences.",
        site_name="OZONE  BANQUETS",
    )
    ctx, _ = resolution_context(
        workspace,
        await make_campaign(workspace),
        {**NOISE, ozone.url: ozone},
        list(NOISE),
        [*NOISE, ozone.url],
    )
    resolved = await cd.resolve_one(
        ctx, {"data": {"company_name": "Ozone Banquets Pvt. Ltd."}}, BENGALURU
    )
    assert resolved["url"] == "https://ozonebanquets.test"
    assert resolved["resolution_method"] == "site_identity"


@requires_db
async def test_second_attempt_never_accepts_an_aggregator_that_merely_mentions_the_venue(workspace):
    """Precision floor: every noise page names the venue in its body and must still lose."""
    campaign = await make_campaign(workspace)
    ctx, queries = resolution_context(workspace, campaign, NOISE, list(NOISE), list(NOISE))
    rejected = await cd.resolve_one(ctx, {"data": {"company_name": "Jayamahal Palace"}}, BENGALURU)

    assert rejected == {
        "resolution_status": "unresolved",
        "resolution_reason": "no_supported_homepage",
    }
    assert len(queries) == 2


@requires_db
async def test_second_attempt_is_bounded_to_one_search_and_a_fixed_page_budget(workspace):
    roots = [f"https://noise{i}.test" for i in range(8)]
    pages = {url: fixture_page(url, "Bengaluru Venue Guide", "Jayamahal Palace") for url in roots}
    ctx, queries = resolution_context(
        workspace, await make_campaign(workspace), pages, roots[:1], roots
    )
    fetched = []
    inner = ctx.fetch_provider.fetch

    async def counted(usage, url):
        fetched.append(url)
        return await inner(usage, url)

    ctx.fetch_provider = SimpleNamespace(fetch=counted)
    rejected = await cd.resolve_one(ctx, {"data": {"company_name": "Jayamahal Palace"}}, BENGALURU)

    assert rejected["resolution_reason"] == "no_supported_homepage"
    assert len(queries) == 2
    assert len(fetched) == cd.CONFIRM_FETCH_LIMIT


@requires_db
async def test_second_attempt_runs_when_the_first_pass_found_no_candidates(workspace):
    """A hint-free name whose search returned only source platforms still gets its shot."""
    ctx, queries = resolution_context(
        workspace,
        await make_campaign(workspace),
        {VENUE.url: VENUE},
        ["https://www.justdial.com/Bangalore/Jayamahal-Palace"],
        [VENUE.url],
    )
    resolved = await cd.resolve_one(ctx, {"data": {"company_name": "Jayamahal Palace"}}, BENGALURU)
    assert resolved["url"] == VENUE.url
    ctx.llm_provider.json_object.assert_not_awaited()
    assert len(queries) == 2


@requires_db
async def test_a_transient_second_attempt_failure_keeps_the_original_rejection(workspace):
    ctx, _ = resolution_context(workspace, await make_campaign(workspace), {}, list(NOISE), [])
    ctx.search_provider = SimpleNamespace(
        search=AsyncMock(
            side_effect=[[result(url) for url in NOISE], ProviderError("tavily", "503")]
        )
    )
    rejected = await cd.resolve_one(ctx, {"data": {"company_name": "Jayamahal Palace"}}, BENGALURU)
    assert rejected["resolution_reason"] == "no_supported_homepage"


@requires_db
async def test_second_attempt_configuration_faults_still_fail_the_node(workspace):
    from core.errors import ProviderConfigurationError

    ctx, _ = resolution_context(workspace, await make_campaign(workspace), {}, list(NOISE), [])
    ctx.search_provider = SimpleNamespace(
        search=AsyncMock(side_effect=[[result(url) for url in NOISE], config_error()])
    )
    with pytest.raises(ProviderConfigurationError):
        await cd.resolve_one(ctx, {"data": {"company_name": "Jayamahal Palace"}}, BENGALURU)


@pytest.mark.parametrize(
    "title,name",
    [
        ("Jayamahal Palace — Heritage Venue in Bengaluru", "Jayamahal Palace"),
        ("Home | Ozone Banquets, Bengaluru", "Ozone Banquets Pvt. Ltd."),
        ("THE LEELA PALACE BENGALURU", "The Leela Palace"),
        ("Café Noir Bengaluru", "Cafe Noir"),
        ("Fixture Venues Pvt. Ltd. | Bengaluru", "Fixture Venues"),
    ],
)
def test_site_identity_accepts_a_page_that_names_the_company(title, name):
    assert cd.names_company(title, name)


@pytest.mark.parametrize(
    "title,name",
    [
        # The directory, review site and publisher that outrank every venue.
        ("Venue Junction: Book Banquet Halls in Bangalore", "Jayamahal Palace"),
        ("Zomatoclone — Order Food Online in Bengaluru", "Jayamahal Palace"),
        ("Bengaluru Event Times | Weddings, Venues, Culture", "Ozone Banquets"),
        # A namesake, and a longer name the page only partly carries.
        ("The Grandeur Hotels & Resorts", "The Grandeur Hall"),
        ("Jayamahal Realty", "Jayamahal Palace"),
        ("Ozone Group", "Ozone Banquets"),
        ("", "Jayamahal Palace"),
        ("Jayamahal Palace", "Pvt Ltd"),
    ],
)
def test_site_identity_rejects_a_page_that_does_not(title, name):
    assert not cd.names_company(title, name)


def test_site_identity_ignores_body_text():
    assert not cd.site_identity(NOISE["https://venuejunction.test"], "Jayamahal Palace")
    assert cd.site_identity(VENUE, "Jayamahal Palace") == VENUE.title


# ─── Refill: a round of resolution misses widens sources, it does not re-query ───


@pytest.mark.parametrize(
    "reasons,widen",
    [
        (["no_supported_homepage"] * 3 + ["publisher"], True),
        (["no_supported_homepage", "no_homepage_candidates"], True),
        # Bookkeeping is evidence either way and must not outvote the misses.
        (["no_supported_homepage", "duplicate_domain", "target_already_met"], True),
        (["no_supported_homepage", "publisher", "directory"], False),
        (["publisher", "directory", "vendor sells the same thing"], False),
        (["duplicate_domain", "target_already_met"], False),
        ([], False),
    ],
)
def test_widening_follows_resolution_misses_not_rejections_in_general(reasons, widen):
    assert cd.widen_next_round(reasons) is widen


@pytest.mark.parametrize("adapter", cd.ADAPTERS)
def test_widened_rounds_reach_new_source_families_within_the_query_budget(adapter):
    source = cd.SOURCES[adapter]
    config = {**BENGALURU, "roles": ["events manager"], "categories": ["banquet hall", "hotel"]}
    ordinary = {q for i in range(4) for q in source.queries(config, i)}
    widened = source.queries(config, 1, widen=True)

    assert widened, "a widened round must still search"
    assert len(widened) == len(set(widened))
    # New families, not the next pattern over the same searches, and no cheaper round
    # smuggled in as "widening": every ordinary query is still uniquely reachable.
    assert set(widened) - ordinary
    assert len(widened) <= len(source.queries(config, 1)) + 4
    term = "events manager" if adapter == "job_postings" else "banquet hall"
    assert all("Bengaluru" in q for q in widened)
    assert any(term in q for q in widened)


@requires_db
async def test_gate_widens_the_round_after_candidates_it_could_not_resolve(workspace, monkeypatch):
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"],
        campaign,
        [{"external_key": f"miss{i}", "company_name": f"Venue {i}"} for i in range(3)],
    )
    monkeypatch.setattr(
        cd,
        "classify",
        AsyncMock(
            return_value={
                "company_class": "unknown",
                "company_gate_pass": False,
                "company_gate_reason": "no_supported_homepage",
            }
        ),
    )
    refill = AsyncMock(return_value=[])
    monkeypatch.setattr(cd, "discover", refill)
    monkeypatch.setattr(cd, "resolve_ids", AsyncMock(return_value=[]))
    ctx = context(
        workspace, campaign, "operating_company_gate", {**BENGALURU, "max_rounds": 2}, ids
    )

    output = await cd.operating_company_gate(ctx)

    assert refill.await_args.args[5] is True
    assert output.stats["widened_rounds"] == 1


@requires_db
async def test_gate_does_not_widen_when_the_round_judged_the_companies(workspace, monkeypatch):
    campaign = await make_campaign(workspace)
    ids = await leads.upsert_many(
        workspace["id"],
        campaign,
        [{"external_key": f"judged{i}", "domain": f"pub{i}.test"} for i in range(3)],
    )
    monkeypatch.setattr(
        cd,
        "classify",
        AsyncMock(
            return_value={
                "company_class": "publisher",
                "company_gate_pass": False,
                "company_gate_reason": "publisher",
            }
        ),
    )
    refill = AsyncMock(return_value=[])
    monkeypatch.setattr(cd, "discover", refill)
    monkeypatch.setattr(cd, "resolve_ids", AsyncMock(return_value=[]))
    ctx = context(
        workspace, campaign, "operating_company_gate", {**BENGALURU, "max_rounds": 2}, ids
    )

    output = await cd.operating_company_gate(ctx)

    assert refill.await_args.args[5] is False
    assert output.stats["widened_rounds"] == 0


# ─── Precision: messy real-shaped sources, where only real venues may be accepted ─


LISTING = "https://venuejunction.test/bangalore/banquet-halls"
MESSY_WORLD = {
    **NOISE,
    VENUE.url: VENUE,
    "https://ozonebanquets.test": fixture_page(
        "https://ozonebanquets.test",
        "Home",
        "Two halls, 600 covers, in-house catering.",
        site_name="Ozone Banquets",
    ),
    # A namesake with a polished site. Nothing but the name check keeps it out.
    "https://grandeurhotels.test": fixture_page(
        "https://grandeurhotels.test",
        "The Grandeur Hotels & Resorts",
        "Business hotels across South India.",
        site_name="The Grandeur Hotels & Resorts",
    ),
    LISTING: Page(
        LISTING,
        200,
        "Banquet Halls in Bangalore — Venue Junction",
        "1,240 venues listed",
        [],
        {
            "json_ld": [
                {
                    "@type": "ItemList",
                    "itemListElement": [
                        {"item": {"name": name, "url": url}}
                        for name, url in (
                            # A directory lists its venues by its own detail pages, so the
                            # only homepage hint a candidate carries is the directory root.
                            ("Jayamahal Palace", f"{LISTING}/jayamahal-palace"),
                            ("Ozone Banquets", f"{LISTING}/ozone-banquets"),
                            ("The Grandeur Hall", f"{LISTING}/grandeur-hall"),
                            # And it lists itself and its media partner alongside them.
                            ("Venue Junction", "https://venuejunction.test"),
                            ("Bengaluru Event Times", "https://eventtimes.test"),
                        )
                    ],
                }
            ]
        },
    ),
}
# Second-pass results, in the order a search actually returns them: aggregators first.
OFFICIAL_SITE = {
    "Jayamahal Palace": [*NOISE, VENUE.url],
    "Ozone Banquets": ["https://venuejunction.test", "https://ozonebanquets.test"],
    "The Grandeur Hall": [
        "https://venuejunction.test",
        "https://grandeurhotels.test",
        "https://zomatoclone.test",
    ],
}
CLASSES_BY_DOMAIN = {
    "jayamahalpalace.test": "operating_company",
    "ozonebanquets.test": "operating_company",
    "venuejunction.test": "directory",
    "eventtimes.test": "publisher",
    "zomatoclone.test": "directory",
    "grandeurhotels.test": "operating_company",
}


@requires_db
async def test_messy_sources_keep_precision_while_the_second_attempt_raises_recall(workspace):
    """Directories, review sites, a media partner and a namesake, against two real venues.

    Every candidate here comes out of one directory listing, so every one of them carries
    the directory's root as its only homepage hint -- the shape that sent 51 of 71 live
    candidates to `no_supported_homepage`. The second attempt has to recover the two real
    venues without letting any of the rest through: the venue whose site does not exist
    stays unresolved, and the directory and publisher resolve honestly to their own sites
    and are then rejected by the gate for what they are.
    """
    campaign = await make_campaign(workspace)
    searched = []

    async def search(_usage, query, **_):
        searched.append(query)
        if "official site" in query:
            name = query.split('"')[1]
            return [result(url) for url in OFFICIAL_SITE.get(name, [])]
        return [result(LISTING)] if "directory" in query else []

    async def fetch(_usage, url):
        if url not in MESSY_WORLD:
            raise ProviderError("http", f"HTTP 404 for {url}", retryable=False)
        return MESSY_WORLD[url]

    async def model(_usage, *, instruction, schema, **_):
        payload = json.loads(instruction)
        if "homepage" in schema["properties"]:
            # Stands in for the real resolver: vouch for a candidate only when its page
            # is that company's, which is exactly what an aggregator root never is.
            chosen = next(
                (
                    url
                    for url in payload["candidates"]
                    if cd.names_company(MESSY_WORLD[url].title, payload["company"])
                ),
                "",
            )
            return {"homepage": chosen, "reason": "fixture"}, None
        page = MESSY_WORLD[payload["homepage"]]
        # Buyer fit is true for everything, so the class is what has to do the rejecting.
        return decision(
            CLASSES_BY_DOMAIN[page.url.split("//")[1]], identity_evidence=page.title
        ), None

    config = {**BENGALURU, "adapters": ["directories"], "target_count": 4, "max_rounds": 1}

    def node(kind, lead_ids=None):
        ctx = context(workspace, campaign, kind, config, lead_ids)
        ctx.search_provider = SimpleNamespace(search=search)
        ctx.fetch_provider = SimpleNamespace(fetch=fetch)
        ctx.llm_provider = SimpleNamespace(json_object=model)
        return ctx

    found = await cd.company_discovery(node("company_discovery"))
    assert len(found.lead_ids) == 5
    await cd.resolve_company_domains(node("resolve_company_domains", found.lead_ids))
    output = await cd.operating_company_gate(node("operating_company_gate", found.lead_ids))

    accepted = await cd.ordered_leads(output.lead_ids)
    assert {row["data"]["domain"] for row in accepted} == {
        "jayamahalpalace.test",
        "ozonebanquets.test",
    }
    assert all(row["data"]["resolution_method"] == "site_identity" for row in accepted)
    assert all(row["data"]["url"] == f"https://{row['data']['domain']}" for row in accepted)
    # An honest shortfall, not padding: four asked for, two real venues exist here.
    assert output.stats == {**output.stats, "accepted": 2, "requested": 4, "shortfall": 2}

    rejected = {
        row["data"].get("company_name"): row["data"]
        for row in await leads.list_for_campaign(campaign, stage="rejected")
    }
    assert set(rejected) == {"Venue Junction", "Bengaluru Event Times", "The Grandeur Hall"}
    assert rejected["Venue Junction"]["company_class"] == "directory"
    assert rejected["Bengaluru Event Times"]["company_class"] == "publisher"
    # The namesake outranked nothing: a hall is not a hotel group, so the name never matched.
    assert rejected["The Grandeur Hall"]["company_gate_reason"] == "no_supported_homepage"
    assert "grandeurhotels.test" not in {row["data"].get("domain") for row in accepted}
