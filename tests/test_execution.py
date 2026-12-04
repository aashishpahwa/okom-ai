"""Node handlers and campaign execution.

Provider calls are faked; everything else is real, running against Postgres. The cases here
are the ones where a bug has consequences outside the system: a filter that keeps a lead it
should drop, or a review gate that fails to stop a branch, both end with email reaching
someone it should not have.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from core.nodes import handlers
from core.nodes.context import NodeContext
from core.providers.fetch import Page
from core.providers.verify import DomainProfile, Verification
from tests.conftest import requires_db

pytestmark = [requires_db]


class FakeSearch:
    def __init__(self, results: list[Any]) -> None:
        self.results = results
        self.queries: list[str] = []

    async def search(self, _ctx, query: str, **_: Any):  # noqa: ANN201
        self.queries.append(query)
        return self.results


class FakeLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls = 0

    async def json_object(self, _ctx, **_: Any):  # noqa: ANN201
        self.calls += 1
        return self.payload, type("R", (), {"credits": 1})()


class FakeFetcher:
    def __init__(self, page: Page) -> None:
        self.page = page

    async def fetch(self, _ctx, _url: str, **_: Any) -> Page:
        return self.page


def result(url: str, title: str = "T", content: str = "C"):  # noqa: ANN201
    return type("R", (), {"url": url, "title": title, "content": content, "score": 1.0})()


async def fund_for_contacts(workspace: dict, count: int = 5) -> None:
    """Top up a workspace so it can pay for the contacts a test expects to find.

    `find_contact` charges per delivered contact, and the shared fixture grants less than
    one costs. Only tests that actually expect a contact call this: a test asserting nothing
    was found should fail on that assertion, not on an unexpected charge.
    """
    from core.billing import credits, pricing

    await credits.grant(
        workspace["id"], pricing.result_price(pricing.CONTACT_FOUND) * count, reason="test"
    )


async def make_campaign(workspace: dict) -> str:
    from core.repositories import campaigns as campaigns_repo

    campaign = await campaigns_repo.create(workspace["id"], "Test", "goal")
    return campaign["id"]


def context(
    workspace: dict, campaign_id: str, kind: str, config: dict, lead_ids=None
) -> NodeContext:
    return NodeContext(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        run_id="00000000-0000-0000-0000-000000000000",
        node_id=f"{kind}_1",
        kind=kind,
        config=config,
        input_lead_ids=lead_ids or [],
    )


# ─── Source ──────────────────────────────────────────────────────────────────


async def test_seed_input_creates_one_lead_per_value(clean_db: None, workspace: dict) -> None:
    campaign_id = await make_campaign(workspace)
    ctx = context(workspace, campaign_id, "seed_input", {"values": ["a.com", "b.com"]})

    outcome = await handlers.seed_input(ctx)

    assert len(outcome.lead_ids) == 2
    from core.repositories import leads as leads_repo

    leads = await leads_repo.list_for_campaign(campaign_id)
    assert {lead["external_key"] for lead in leads} == {"a.com", "b.com"}


async def test_serp_discovery_dedupes_across_queries(clean_db: None, workspace: dict) -> None:
    """Overlapping searches must not produce the same site three times."""
    campaign_id = await make_campaign(workspace)
    ctx = context(
        workspace,
        campaign_id,
        "serp_discovery",
        {"queries": ["one", "two"], "results_per_query": 5},
    )
    search = FakeSearch([result("https://acme.com/a"), result("https://acme.com/b")])
    ctx.search_provider = search

    outcome = await handlers.serp_discovery(ctx)

    assert len(outcome.lead_ids) == 1, "both results share a domain"
    assert search.queries == ["one", "two"]


async def test_serp_discovery_excludes_listed_domains(clean_db: None, workspace: dict) -> None:
    campaign_id = await make_campaign(workspace)
    ctx = context(
        workspace,
        campaign_id,
        "serp_discovery",
        {"queries": ["q"], "exclude_domains": ["acme.com"]},
    )
    ctx.search_provider = FakeSearch([result("https://acme.com/a"), result("https://other.com/b")])

    outcome = await handlers.serp_discovery(ctx)
    assert len(outcome.lead_ids) == 1


def test_template_rendering_drops_unknown_fields() -> None:
    """An unresolved {{field}} would be sent verbatim to a paid search API."""
    assert handlers.render("links to {{seed}}", {"seed": "x.com"}) == "links to x.com"
    assert handlers.render("about {{missing}}", {}) == "about"


# ─── Enrich ──────────────────────────────────────────────────────────────────


async def test_research_entity_writes_agent_defined_fields(clean_db: None, workspace: dict) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "acme.com", "domain": "acme.com"}]
    )

    ctx = context(
        workspace,
        campaign_id,
        "research_entity",
        {"fields": [{"key": "recent_post", "description": "latest article"}]},
        lead_ids,
    )
    ctx.search_provider = FakeSearch([result("https://acme.com", content="They wrote about churn")])
    ctx.llm_provider = FakeLLM({"recent_post": "How we cut churn"})

    outcome = await handlers.research_entity(ctx)

    assert outcome.lead_ids == lead_ids
    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["data"]["recent_post"] == "How we cut churn"


async def test_research_keeps_leads_when_extraction_fails(clean_db: None, workspace: dict) -> None:
    """One failed extraction should not silently delete a lead from the campaign."""
    from core.errors import ProviderError
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "acme.com", "domain": "acme.com"}]
    )

    class Failing:
        async def json_object(self, *_a: Any, **_k: Any):  # noqa: ANN201
            raise ProviderError("anthropic", "boom", retryable=True)

    ctx = context(
        workspace,
        campaign_id,
        "research_entity",
        {"fields": [{"key": "x", "description": "y"}]},
        lead_ids,
    )
    ctx.search_provider = FakeSearch([result("https://acme.com")])
    ctx.llm_provider = Failing()

    outcome = await handlers.research_entity(ctx)
    assert outcome.lead_ids == lead_ids


async def test_find_contact_rejects_a_malformed_address(clean_db: None, workspace: dict) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "acme.com", "domain": "acme.com"}]
    )

    ctx = context(workspace, campaign_id, "find_contact", {}, lead_ids)
    ctx.search_provider = FakeSearch([result("https://acme.com/contact")])
    ctx.llm_provider = FakeLLM({"email": "not-an-address"})

    await handlers.find_contact(ctx)

    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["email"] == "", "a value without @ must not be stored as an address"


class FakeVerifier:
    """The in-house verifier with the network replaced by a table of answers."""

    def __init__(
        self,
        verdicts: dict[str, Verification] | None = None,
        patterns: dict[str, Verification] | None = None,
        mx: bool = True,
        reachable: bool | None = True,
    ) -> None:
        self.verdicts = verdicts or {}
        self.patterns = patterns or {}
        self.mx = mx
        self.reachable = reachable
        self.asked: list[str] = []

    async def verify(self, email: str) -> Verification:
        self.asked.append(email)
        return self.verdicts.get(
            email, Verification(email, "unverified", "mail_server_did_not_answer", "dns", mx="")
        )

    async def find_pattern(self, first: str, last: str, domain: str, **_: Any):  # noqa: ANN201
        return self.patterns.get(f"{first}.{last}@{domain}")

    async def profile(self, domain: str):  # noqa: ANN201
        return DomainProfile(
            domain=domain, mx=["mx." + domain] if self.mx else [], reachable=self.reachable
        )


async def test_verify_email_without_a_vendor_asks_the_mail_server(
    clean_db: None, workspace: dict
) -> None:
    """No vendor no longer means no answer: the in-house verifier decides, and an address
    the server would not discuss is accepted on its mail servers alone by default."""
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {"external_key": "a.com", "email": "sam@a.com"},
            {"external_key": "b.com"},
            {"external_key": "c.com", "email": "gone@c.com"},
            {"external_key": "d.com", "email": "quiet@d.com"},
        ],
    )

    ctx = context(workspace, campaign_id, "verify_email", {}, lead_ids)
    ctx.verify_provider = FakeVerifier(
        {
            "sam@a.com": Verification("sam@a.com", "valid", "mailbox_confirmed", "smtp"),
            "gone@c.com": Verification("gone@c.com", "invalid", "mailbox_rejected", "smtp"),
            "quiet@d.com": Verification(
                "quiet@d.com", "unverified", "mail_server_did_not_answer", "dns", mx="mx.d.com"
            ),
        }
    )
    outcome = await handlers.verify_email(ctx)

    by_key = {
        lead["external_key"]: lead["data"] for lead in await leads_repo.get_many(outcome.lead_ids)
    }
    assert by_key["a.com"]["email_status"] == "valid"
    assert by_key["a.com"]["email_verification_method"] == "smtp"
    assert by_key["b.com"]["email_status"] == "missing"
    assert by_key["c.com"]["email_status"] == "invalid"
    assert by_key["d.com"]["email_status"] == "valid"
    assert by_key["d.com"]["email_verification_reason"] == "mail_server_found_mailbox_not_probed"
    assert outcome.stats == {"valid": 2, "missing": 1, "invalid": 1}


async def test_verify_email_can_hold_what_the_server_would_not_confirm(
    clean_db: None, workspace: dict
) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "d.com", "email": "quiet@d.com"}]
    )
    ctx = context(workspace, campaign_id, "verify_email", {"accept_mx_only": False}, lead_ids)
    ctx.verify_provider = FakeVerifier(
        {
            "quiet@d.com": Verification(
                "quiet@d.com", "unverified", "mail_server_did_not_answer", "dns", mx="mx.d.com"
            )
        }
    )
    outcome = await handlers.verify_email(ctx)
    lead = (await leads_repo.get_many(outcome.lead_ids))[0]
    assert lead["data"]["email_status"] == "unverified"


async def test_find_contact_confirms_a_named_person_with_the_mail_server(
    clean_db: None, workspace: dict
) -> None:
    """No contact page, no vendor, no model: a profile title names a person and the
    domain's mail server confirms the address pattern. That is a contact the sequence
    may use, not an inference it must skip."""
    await fund_for_contacts(workspace)
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [{"external_key": "acme.com", "domain": "acme.com", "organisation_name": "Acme Labs"}],
    )

    ctx = context(
        workspace, campaign_id, "find_contact", {"prefer_roles": ["Head of L&D"]}, lead_ids
    )
    ctx.fetch_provider = FakeFetcher(
        Page(url="https://acme.com/contact", status=404, title="", text="", links=[])
    )
    ctx.search_provider = FakeSearch(
        [
            result(
                "https://www.linkedin.com/in/priya",
                "Priya Sharma - Head of L&D - Acme Labs | LinkedIn",
            ),
            result(
                "https://www.linkedin.com/in/other",
                "Someone Else - Head of L&D - Other Co | LinkedIn",
            ),
        ]
    )
    ctx.llm_provider = FakeLLM({"email": ""})
    ctx.verify_provider = FakeVerifier(
        patterns={
            "priya.sharma@acme.com": Verification(
                "priya.sharma@acme.com", "valid", "pattern_confirmed", "smtp", mx="mx.acme.com"
            )
        }
    )

    outcome = await handlers.find_contact(ctx)

    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["email"] == "priya.sharma@acme.com"
    assert lead["data"]["contact_name"] == "Priya Sharma"
    assert lead["data"]["contact_role"] == "Head of L&D"
    assert lead["data"]["contact_inferred"] is False
    assert lead["data"]["contact_provenance"] == "pattern_verified"
    assert lead["data"]["email_status"] == "valid"
    assert outcome.stats["by_pattern"] == 1
    assert ctx.llm_provider.calls == 0, "a confirmed person needs no model call"
    assert any("site:linkedin.com/in" in q for q in ctx.search_provider.queries)


async def test_find_contact_confirms_a_model_guess_before_trusting_it(
    clean_db: None, workspace: dict
) -> None:
    await fund_for_contacts(workspace)
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "acme.com", "domain": "acme.com"}]
    )
    ctx = context(workspace, campaign_id, "find_contact", {"people_search": False}, lead_ids)
    ctx.fetch_provider = FakeFetcher(
        Page(url="https://acme.com/contact", status=404, title="", text="", links=[])
    )
    ctx.search_provider = FakeSearch([result("https://acme.com/team")])
    ctx.llm_provider = FakeLLM({"email": "sam@acme.com", "contact_name": "Sam Jones"})
    ctx.verify_provider = FakeVerifier(
        {"sam@acme.com": Verification("sam@acme.com", "valid", "mailbox_confirmed", "smtp")}
    )

    outcome = await handlers.find_contact(ctx)

    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["email"] == "sam@acme.com"
    assert lead["data"]["contact_inferred"] is False
    assert lead["data"]["contact_provenance"] == "llm_verified"
    assert outcome.stats["llm_verified"] == 1


async def test_find_contact_reads_contact_pages_together_in_priority_order(
    clean_db: None, workspace: dict
) -> None:
    """The pages are read at once, and a slow first page still beats a fast second one."""
    await fund_for_contacts(workspace)
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "acme.com", "domain": "acme.com"}]
    )
    first, second = handlers._contact_urls("acme.com", [])[:2]
    addresses = {first: "first@acme.com", second: "second@acme.com"}
    in_flight = widest = 0

    class Pages:
        async def fetch(self, _ctx, url: str, **_: Any) -> Page:
            nonlocal in_flight, widest
            in_flight += 1
            widest = max(widest, in_flight)
            await asyncio.sleep(0.05 if url == first else 0.01)
            in_flight -= 1
            if url not in addresses:
                return Page(url=url, status=404, title="", text="", links=[])
            return Page(url=url, status=200, title="", text=f"Write to {addresses[url]}", links=[])

    config = {"use_vendor": False, "people_search": False, "llm_fallback": False}
    ctx = context(workspace, campaign_id, "find_contact", config, lead_ids)
    ctx.fetch_provider = Pages()
    ctx.verify_provider = FakeVerifier({})

    outcome = await handlers.find_contact(ctx)

    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["email"] == "first@acme.com"
    assert lead["data"]["contact_source"] == first
    assert outcome.stats["by_scrape"] == 1
    assert widest > 1, "the contact pages should be read at once, not one after another"


# ─── Decide ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("op", "value", "field_value", "expected"),
    [
        ("equals", "valid", "valid", True),
        ("equals", "valid", "invalid", False),
        ("not_equals", "invalid", "valid", True),
        ("contains", "saas", "b2b saas tools", True),
        ("not_contains", "casino", "b2b saas", True),
        ("exists", None, "anything", True),
        ("exists", None, "", False),
        ("not_exists", None, "", True),
        ("gt", 50, 80, True),
        ("gt", 50, 20, False),
        ("lt", 50, 20, True),
        ("gt", 50, "not-a-number", False),
    ],
)
def test_filter_rule_operators(op: str, value: Any, field_value: Any, expected: bool) -> None:
    rule = {"field": "f", "op": op, "value": value}
    assert handlers._rule_passes(rule, {"f": field_value}) is expected


async def test_filter_drops_and_marks_rejected(clean_db: None, workspace: dict) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {"external_key": "good.com", "email_status": "valid"},
            {"external_key": "bad.com", "email_status": "invalid"},
        ],
    )

    ctx = context(
        workspace,
        campaign_id,
        "filter_rules",
        {"rules": [{"field": "email_status", "op": "equals", "value": "valid"}]},
        lead_ids,
    )
    outcome = await handlers.filter_rules(ctx)

    assert len(outcome.lead_ids) == 1
    kept = (await leads_repo.get_many(outcome.lead_ids))[0]
    assert kept["external_key"] == "good.com"

    dropped = [
        lead
        for lead in await leads_repo.list_for_campaign(campaign_id)
        if lead["external_key"] == "bad.com"
    ][0]
    assert dropped["stage"] == "rejected"


async def test_filter_any_mode(clean_db: None, workspace: dict) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "a.com", "x": "1", "y": "0"}]
    )

    ctx = context(
        workspace,
        campaign_id,
        "filter_rules",
        {
            "match": "any",
            "rules": [
                {"field": "x", "op": "equals", "value": "1"},
                {"field": "y", "op": "equals", "value": "9"},
            ],
        },
        lead_ids,
    )
    assert len((await handlers.filter_rules(ctx)).lead_ids) == 1


async def test_dedupe_keeps_the_first_of_each(clean_db: None, workspace: dict) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {"external_key": "one", "domain": "acme.com"},
            {"external_key": "two", "domain": "acme.com"},
            {"external_key": "three", "domain": "other.com"},
        ],
    )

    ctx = context(workspace, campaign_id, "dedupe", {"field": "domain"}, lead_ids)
    assert len((await handlers.dedupe(ctx)).lead_ids) == 2


async def test_human_review_halts_the_branch(clean_db: None, workspace: dict) -> None:
    """The gate the whole product depends on: nothing continues until a human says so."""
    from core import db
    from core.repositories import campaigns as campaigns_repo
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    run = await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])

    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "a.com"}, {"external_key": "b.com"}]
    )

    ctx = NodeContext(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        run_id=run["id"],
        node_id="review",
        kind="human_review",
        config={"title": "Pick sites"},
        input_lead_ids=lead_ids,
    )

    outcome = await handlers.human_review(ctx)

    assert outcome.waiting is True
    assert outcome.lead_ids == [], "nothing may flow downstream while waiting"

    approval = await db.fetchrow("SELECT * FROM approvals WHERE run_id = $1", run["id"])
    assert approval["status"] == "pending"
    assert set(approval["payload"]["lead_ids"]) == set(lead_ids)

    for lead in await leads_repo.get_many(lead_ids):
        assert lead["stage"] == "awaiting_review"


async def test_human_review_is_idempotent(clean_db: None, workspace: dict) -> None:
    """A retried job must not open a second approval for the same node."""
    from core import db
    from core.repositories import campaigns as campaigns_repo

    campaign_id = await make_campaign(workspace)
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    run = await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])

    ctx = NodeContext(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        run_id=run["id"],
        node_id="review",
        kind="human_review",
        config={},
        input_lead_ids=[],
    )

    await handlers.human_review(ctx)
    await handlers.human_review(ctx)

    count = await db.fetchval("SELECT count(*) FROM approvals WHERE run_id = $1", run["id"])
    assert count == 1


# ─── Act ─────────────────────────────────────────────────────────────────────


async def test_enroll_skips_leads_without_an_address(clean_db: None, workspace: dict) -> None:
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {"external_key": "a.com", "email": "sam@a.com", "email_status": "valid"},
            {"external_key": "b.com"},
        ],
    )

    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {"steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}]},
        lead_ids,
    )
    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 1
    assert outcome.stats["skipped_no_email"] == 1

    enrolled = await db.fetchval("SELECT count(*) FROM enrollments")
    assert enrolled == 1
    skipped = await db.fetchrow(
        "SELECT event_type, node_id, payload FROM lead_events WHERE lead_id = $1",
        lead_ids[1],
    )
    assert dict(skipped) == {
        "event_type": "sequence_skipped",
        "node_id": "enroll_sequence_1",
        "payload": {"reason": "no_usable_email"},
    }


async def _failing_node_job(
    workspace: dict, *, attempts: int, max_attempts: int
) -> tuple[object, str, str]:
    from core.queue.queue import Job
    from core.repositories import campaigns as campaigns_repo

    campaign_id = await make_campaign(workspace)
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {
                    "id": "seed",
                    "kind": "seed_input",
                    "config": {"values": ["a.com"]},
                    "inputs": [],
                },
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    run = await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])
    return (
        Job(
            id="00000000-0000-0000-0000-000000000001",
            workspace_id=workspace["id"],
            kind="campaign.node",
            payload={"campaign_id": campaign_id, "run_id": run["id"], "node_id": "seed"},
            status="running",
            attempts=attempts,
            max_attempts=max_attempts,
            run_at=datetime.now(UTC),
        ),
        campaign_id,
        run["id"],
    )


async def test_retryable_node_failure_keeps_run_live(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import db
    from core.errors import ProviderError
    from worker.handlers import campaign as campaign_worker

    job, campaign_id, run_id = await _failing_node_job(workspace, attempts=1, max_attempts=3)

    async def fail(_ctx):  # noqa: ANN001, ANN202
        raise ProviderError("provider", "temporary outage", retryable=True)

    monkeypatch.setitem(campaign_worker.HANDLERS, "seed_input", fail)
    with pytest.raises(ProviderError, match="temporary outage"):
        await campaign_worker.run_node(job)

    node = await db.fetchrow(
        "SELECT status, error, finished_at FROM node_runs WHERE run_id = $1", run_id
    )
    assert node["status"] == "pending"
    assert "temporary outage" in node["error"]
    assert node["finished_at"] is None
    assert await db.fetchval("SELECT status FROM campaign_runs WHERE id = $1", run_id) == "running"
    assert await db.fetchval("SELECT status FROM campaigns WHERE id = $1", campaign_id) == "running"


@pytest.mark.parametrize("failure_kind", ["provider_exhausted", "validation"])
async def test_terminal_node_failure_finishes_run(
    clean_db: None,
    workspace: dict,
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: str,
) -> None:
    from core import db
    from core.errors import ProviderError, ValidationError
    from worker.handlers import campaign as campaign_worker

    job, campaign_id, run_id = await _failing_node_job(workspace, attempts=3, max_attempts=3)

    async def fail(_ctx):  # noqa: ANN001, ANN202
        if failure_kind == "validation":
            raise ValidationError("bad node configuration")
        raise ProviderError("provider", "outage exhausted retries", retryable=True)

    monkeypatch.setitem(campaign_worker.HANDLERS, "seed_input", fail)
    with pytest.raises((ProviderError, ValidationError)):
        await campaign_worker.run_node(job)

    node = await db.fetchrow(
        "SELECT status, error, finished_at FROM node_runs WHERE run_id = $1", run_id
    )
    run = await db.fetchrow(
        "SELECT status, error, finished_at FROM campaign_runs WHERE id = $1", run_id
    )
    assert node["status"] == "failed"
    assert node["error"]
    assert node["finished_at"] is not None
    assert run["status"] == "failed"
    assert run["error"] == node["error"]
    assert run["finished_at"] is not None
    assert await db.fetchval("SELECT status FROM campaigns WHERE id = $1", campaign_id) == "failed"


async def test_start_job_is_a_noop_when_the_run_was_paused_before_it_was_claimed(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.queue.queue import Job
    from core.repositories import campaigns as campaigns_repo
    from worker.handlers import campaign as campaign_worker

    campaign_id = await make_campaign(workspace)
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    run = await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])
    await db.execute("UPDATE campaign_runs SET status = 'paused' WHERE id = $1", run["id"])

    job = Job(
        id="00000000-0000-0000-0000-000000000002",
        workspace_id=workspace["id"],
        kind="campaign.start",
        payload={"campaign_id": campaign_id, "run_id": run["id"]},
        status="running",
        attempts=1,
        max_attempts=3,
        run_at=datetime.now(UTC),
    )
    outcome = await campaign_worker.start_campaign(job)

    assert outcome == {"skipped": "run is paused"}
    # start_run already materialised the pending set; a paused start must leave it alone
    # rather than enqueueing the roots.
    statuses = await db.fetch("SELECT status FROM node_runs WHERE run_id = $1", run["id"])
    assert {r["status"] for r in statuses} == {"pending"}
    assert await db.fetchval("SELECT count(*) FROM jobs WHERE kind = 'campaign.node'") == 0


async def test_node_job_is_a_noop_when_the_run_is_paused(clean_db: None, workspace: dict) -> None:
    """A node job that was queued before the pause must not run once claimed after it."""
    from core import db
    from core.queue.queue import Job
    from core.repositories import campaigns as campaigns_repo
    from worker.handlers import campaign as campaign_worker

    campaign_id = await make_campaign(workspace)
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    run = await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])
    await db.execute("UPDATE campaign_runs SET status = 'paused' WHERE id = $1", run["id"])

    job = Job(
        id="00000000-0000-0000-0000-000000000003",
        workspace_id=workspace["id"],
        kind="campaign.node",
        payload={"campaign_id": campaign_id, "run_id": run["id"], "node_id": "seed"},
        status="running",
        attempts=1,
        max_attempts=3,
        run_at=datetime.now(UTC),
    )
    outcome = await campaign_worker.run_node(job)

    assert outcome == {"skipped": "run is paused"}
    # The pre-materialised "seed" node_run must stay pending -- claiming it while paused
    # must not run the handler or mark it started.
    assert (
        await db.fetchval(
            "SELECT status FROM node_runs WHERE run_id = $1 AND node_id = 'seed'", run["id"]
        )
        == "pending"
    )
    assert await db.fetchval("SELECT count(*) FROM leads WHERE campaign_id = $1", campaign_id) == 0


async def test_run_does_not_report_completed_when_paused_mid_execution(
    clean_db: None, workspace: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A node can finish after the campaign was paused while it was running.

    The job's claim-time check ran before the node's handler, so pausing mid-execution
    cannot stop it -- but the run itself must not flip to "completed" out from under a
    pause the user set while it was mid-flight.
    """
    from core import db
    from core.nodes import blueprint as bp
    from core.nodes.handlers import HANDLERS
    from core.queue.queue import Job
    from core.repositories import campaigns as campaigns_repo
    from worker.handlers import campaign as campaign_worker

    campaign_id = await make_campaign(workspace)
    blueprint = await campaigns_repo.save_blueprint(
        campaign_id,
        {
            "nodes": [
                {"id": "seed", "kind": "seed_input", "config": {"values": ["a.com"]}, "inputs": []},
                {
                    "id": "seq",
                    "kind": "enroll_sequence",
                    "config": {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                    "inputs": ["seed"],
                },
            ]
        },
    )
    run = await campaigns_repo.start_run(campaign_id, workspace["id"], blueprint["id"])

    seed_job = Job(
        id="00000000-0000-0000-0000-000000000004",
        workspace_id=workspace["id"],
        kind="campaign.node",
        payload={"campaign_id": campaign_id, "run_id": run["id"], "node_id": "seed"},
        status="running",
        attempts=1,
        max_attempts=3,
        run_at=datetime.now(UTC),
    )
    await campaign_worker.run_node(seed_job)

    real_enroll_sequence = HANDLERS["enroll_sequence"]

    async def pause_then_run(ctx):  # noqa: ANN001, ANN202
        # Simulates a pause request landing while this node's handler is still running.
        await db.execute("UPDATE campaign_runs SET status = 'paused' WHERE id = $1", run["id"])
        await db.execute("UPDATE campaigns SET status = 'paused' WHERE id = $1", campaign_id)
        return await real_enroll_sequence(ctx)

    monkeypatch.setitem(HANDLERS, "enroll_sequence", pause_then_run)

    seq_job = Job(
        id="00000000-0000-0000-0000-000000000005",
        workspace_id=workspace["id"],
        kind="campaign.node",
        payload={"campaign_id": campaign_id, "run_id": run["id"], "node_id": "seq"},
        status="running",
        attempts=1,
        max_attempts=3,
        run_at=datetime.now(UTC),
    )
    await campaign_worker.run_node(seq_job)

    assert (
        await db.fetchval(
            "SELECT status FROM node_runs WHERE run_id = $1 AND node_id = 'seq'", run["id"]
        )
        == "completed"
    )
    assert await db.fetchval("SELECT status FROM campaign_runs WHERE id = $1", run["id"]) == (
        "paused"
    )
    assert await db.fetchval("SELECT status FROM campaigns WHERE id = $1", campaign_id) == "paused"

    # Resuming re-walks the graph: every node is already settled, so nothing is
    # restarted, but the run must still close out instead of staying "running" forever.
    graph = bp.validate(blueprint["graph"])
    await db.execute("UPDATE campaign_runs SET status = 'running' WHERE id = $1", run["id"])
    await campaign_worker.finish_if_done(run["id"], graph)

    assert await db.fetchval("SELECT status FROM campaign_runs WHERE id = $1", run["id"]) == (
        "completed"
    )
    assert (
        await db.fetchval("SELECT status FROM campaigns WHERE id = $1", campaign_id) == "completed"
    )


async def test_enroll_populates_canonical_email_from_configured_field(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {
                "external_key": "lead-1",
                "contact_address": "sam@example.com",
                "email_status": "valid",
            }
        ],
    )
    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {
            "email_field": "contact_address",
            "steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}],
        },
        lead_ids,
    )

    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 1
    assert await db.fetchval("SELECT email FROM leads WHERE id = $1", lead_ids[0]) == (
        "sam@example.com"
    )


async def test_enroll_does_not_overwrite_existing_canonical_email(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [
            {
                "external_key": "lead-1",
                "email": "canonical@example.com",
                "contact_address": "alternate@example.com",
                "email_status": "valid",
            }
        ],
    )
    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {
            "email_field": "contact_address",
            "steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}],
        },
        lead_ids,
    )

    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 1
    assert await db.fetchval("SELECT email FROM leads WHERE id = $1", lead_ids[0]) == (
        "canonical@example.com"
    )


async def test_enroll_still_skips_invalid_configured_address(
    clean_db: None, workspace: dict
) -> None:
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [{"external_key": "lead-1", "contact_address": "not-an-email"}],
    )
    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {
            "email_field": "contact_address",
            "steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}],
        },
        lead_ids,
    )

    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 0
    assert outcome.stats["skipped_no_email"] == 1
    assert await db.fetchval("SELECT email FROM leads WHERE id = $1", lead_ids[0]) == ""
    assert await db.fetchval("SELECT count(*) FROM enrollments") == 0


async def test_enroll_sends_to_an_unverified_address_by_default(
    clean_db: None, workspace: dict
) -> None:
    """No verify_email node ran (or no vendor configured): enrolled anyway.

    A bounce is caught and suppressed by the inbox; an address held forever is a contact
    the customer paid to find and never wrote to.
    """
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "lead-1", "email": "sam@example.com"}]
    )
    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {"steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}]},
        lead_ids,
    )

    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 1
    assert outcome.stats["held_unverified_email"] == 0


async def test_enroll_allow_unverified_off_holds_unchecked_addresses(
    clean_db: None, workspace: dict
) -> None:
    """The opt-out: held with the reason on the lead, and recorded as a drop for the run."""
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "lead-1", "email": "sam@example.com"}]
    )
    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {
            "steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}],
            "allow_unverified": False,
        },
        lead_ids,
    )

    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 0
    assert outcome.stats["held_unverified_email"] == 1
    assert await db.fetchval("SELECT count(*) FROM enrollments") == 0
    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["stage"] == "awaiting_verification"
    events = await db.fetch(
        "SELECT event_type, payload FROM lead_events WHERE lead_id = $1 ORDER BY event_type",
        lead_ids[0],
    )
    assert [dict(e) for e in events] == [
        {
            "event_type": "dropped",
            "payload": {
                "reason": "unverified_email",
                "detail": "sam@example.com",
                "run_id": ctx.run_id,
            },
        },
        {"event_type": "sequence_held", "payload": {"reason": "unverified_email"}},
    ]


@pytest.mark.parametrize("status", ["invalid", "risky", "missing"])
async def test_enroll_holds_a_failed_verification_even_with_the_toggle_on(
    clean_db: None, workspace: dict, status: str
) -> None:
    """allow_unverified only covers addresses nobody checked, not ones a vendor rejected."""
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [{"external_key": "lead-1", "email": "sam@example.com", "email_status": status}],
    )
    ctx = context(
        workspace,
        campaign_id,
        "enroll_sequence",
        {
            "steps": [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}],
            "allow_unverified": True,
        },
        lead_ids,
    )

    outcome = await handlers.enroll_sequence(ctx)

    assert outcome.stats["enrolled"] == 0
    assert outcome.stats["held_failed_verification"] == 1
    assert await db.fetchval("SELECT count(*) FROM enrollments") == 0


async def test_enroll_rewrites_steps_on_reblueprint(clean_db: None, workspace: dict) -> None:
    """Editing the blueprint must not leave the old steps behind alongside the new."""
    from core import db
    from core.repositories import sequences as sequences_repo

    campaign_id = await make_campaign(workspace)

    await sequences_repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        node_id="seq",
        steps=[{"label": "A", "delay_days": 0, "prompt": "one"}],
    )
    sequence_id = await sequences_repo.upsert_sequence(
        workspace_id=workspace["id"],
        campaign_id=campaign_id,
        node_id="seq",
        steps=[
            {"label": "A2", "delay_days": 0, "prompt": "one"},
            {"label": "B2", "delay_days": 3, "prompt": "two"},
        ],
    )

    steps = await db.fetch(
        "SELECT label FROM sequence_steps WHERE sequence_id = $1 ORDER BY step_number", sequence_id
    )
    assert [s["label"] for s in steps] == ["A2", "B2"]


async def test_find_contact_keeps_a_learned_pattern_person_as_probable(
    clean_db: None, workspace: dict
) -> None:
    """On an accept-all domain the server confirms nothing; when the domain's own
    deliveries taught the pattern the person is kept as probable, and the gate decides."""
    await fund_for_contacts(workspace)
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [{"external_key": "acme.com", "domain": "acme.com", "organisation_name": "Acme Labs"}],
    )
    ctx = context(workspace, campaign_id, "find_contact", {"prefer_roles": ["Founder"]}, lead_ids)
    ctx.fetch_provider = FakeFetcher(
        Page(url="https://acme.com/contact", status=404, title="", text="", links=[])
    )
    ctx.search_provider = FakeSearch(
        [result("https://www.linkedin.com/in/priya", "Priya Sharma - Founder - Acme Labs")]
    )
    ctx.llm_provider = FakeLLM({"email": ""})
    ctx.verify_provider = FakeVerifier(
        patterns={
            "priya.sharma@acme.com": Verification(
                "psharma@acme.com",
                "probable",
                "learned_pattern",
                "smtp",
                catch_all=True,
                mx="mx.acme.com",
                pattern="flast",
            )
        }
    )

    outcome = await handlers.find_contact(ctx)

    lead = (await leads_repo.get_many(lead_ids))[0]
    assert lead["email"] == "psharma@acme.com"
    assert lead["data"]["contact_provenance"] == "pattern_probable"
    assert lead["data"]["email_status"] == "probable"
    assert lead["data"]["email_pattern"] == "flast"
    assert outcome.stats["by_pattern"] == 1


async def test_verify_email_reports_an_accept_all_domain_as_probable(
    clean_db: None, workspace: dict
) -> None:
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"], campaign_id, [{"external_key": "a.com", "email": "anyone@a.com"}]
    )
    ctx = context(workspace, campaign_id, "verify_email", {}, lead_ids)
    ctx.verify_provider = FakeVerifier(
        {
            "anyone@a.com": Verification(
                "anyone@a.com", "probable", "accept_all_domain", "smtp", catch_all=True
            )
        }
    )
    outcome = await handlers.verify_email(ctx)
    lead = (await leads_repo.get_many(outcome.lead_ids))[0]
    assert lead["data"]["email_status"] == "probable"
    assert lead["data"]["email_catch_all"] is True
    assert outcome.stats == {"probable": 1}


async def test_enroll_holds_a_probable_address_unless_the_campaign_opted_in(
    clean_db: None, workspace: dict
) -> None:
    """Probable is an accept-all domain's yes: better than nothing, weaker than valid,
    and governed by the same toggle as unverified."""
    from core import db
    from core.repositories import leads as leads_repo

    campaign_id = await make_campaign(workspace)
    lead_ids = await leads_repo.upsert_many(
        workspace["id"],
        campaign_id,
        [{"external_key": "lead-1", "email": "sam@example.com", "email_status": "probable"}],
    )
    steps = [{"label": "Intro", "delay_days": 0, "prompt": "say hello"}]
    held = await handlers.enroll_sequence(
        context(
            workspace,
            campaign_id,
            "enroll_sequence",
            {"steps": steps, "allow_unverified": False},
            lead_ids,
        )
    )
    assert held.stats["enrolled"] == 0 and held.stats["held_unverified_email"] == 1
    event = await db.fetchrow(
        "SELECT payload FROM lead_events WHERE lead_id = $1 AND event_type = 'sequence_held'",
        lead_ids[0],
    )
    assert event["payload"] == {"reason": "probable_email"}

    let_through = await handlers.enroll_sequence(
        context(
            workspace,
            campaign_id,
            "enroll_sequence",
            {"steps": steps, "allow_unverified": True},
            lead_ids,
        )
    )
    assert let_through.stats["enrolled"] == 1
