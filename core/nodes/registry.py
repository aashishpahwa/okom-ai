"""The node registry: every capability a campaign can be built from.

This is the vocabulary the architect agent composes campaigns out of, the contract the
worker executes, and the schema the frontend renders node cards from. One definition, three
consumers — so adding a capability is a registry entry plus a handler, never a prompt
rewrite or a migration.

A campaign is a DAG of these. Each node consumes a set of leads and emits a set of leads,
optionally adding fields that it declares in `emits`. Source nodes take no input and
produce the initial set.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from core.billing import pricing
from core.config import get_settings
from core.providers.credentials import Credentials, deployment_credentials

Category = str  # 'source' | 'enrich' | 'decide' | 'act'

# ─── Cost estimation ─────────────────────────────────────────────────────────
#
# Every estimate below is built from the operations a handler actually performs, priced
# from `core.billing.pricing`, so repricing a vendor moves the preview with it. The numbers
# used to be hand-set floats, calibrated when the credit floor made a short LLM call cost
# exactly as much as a web search. That is no longer true -- a search is now roughly ten
# times a short call -- so the mix of searches and calls, not their total, is what decides
# a node's cost, and stating the mix is the only way the estimate stays honest.
#
# Priced against the default OpenAI rates. A deployment on Anthropic pays more per call, so
# there the preview reads as a floor rather than a ceiling.

_SEARCH = pricing.PRICES[("tavily", "search")].credits_per_unit
_VERIFY = pricing.PRICES[("reoon", "verify")].credits_per_unit
_WEBSET = pricing.PRICES[("exa", "webset")].credits_per_unit
_SHORT_CALL = pricing.llm_call_credits(pricing.TYPICAL_CALL_UNITS)
_EMAIL_CALL = pricing.llm_call_credits(pricing.EMAIL_CALL_UNITS)

# Headroom over the modelled operations, for retries and for the way a search that returns
# more material makes the call after it larger. One visible constant beats padding baked
# invisibly into a dozen literals, which is what made the old numbers impossible to audit.
_ESTIMATE_PADDING = 1.5


def _estimate(
    *,
    searches: float = 0.0,
    calls: float = 0.0,
    emails: float = 0.0,
    verifies: float = 0.0,
    websets: float = 0.0,
) -> float:
    """Credits for one lead's (or one flat run's) worth of the given operations.

    Vendor operations charged at a fixed price per unit take no padding: a verification or
    a webset costs exactly what it costs, and inflating it only makes a run look
    unaffordable. Rounds up, because the estimate gates spending and under-reading is the
    unsafe direction.
    """
    variable = searches * _SEARCH + calls * _SHORT_CALL + emails * _EMAIL_CALL
    fixed = verifies * _VERIFY + websets * _WEBSET
    return float(math.ceil(variable * _ESTIMATE_PADDING + fixed))


@dataclass(frozen=True, slots=True)
class NodeKind:
    kind: str
    category: Category
    title: str
    description: str
    config_schema: dict[str, Any]
    # Field keys this node can add to a lead. Feeds lead_schemas so the UI can render a
    # column for it and later nodes know what they can reference.
    emits: tuple[str, ...] = ()
    # Credits per lead, used for the pre-run estimate the user sees. Approximate by design:
    # the authoritative number is what core/billing meters at execution time. Built by
    # `_estimate()` from the operations the handler performs, never hand-set -- a literal
    # here goes stale the moment a vendor is repriced, and silently.
    cost_per_lead: float = 0.0
    # Flat cost regardless of lead count (a single SERP query, say).
    cost_flat: float = 0.0
    takes_input: bool = True
    terminal: bool = False
    # Stops its branch until a human resolves an approval.
    blocking: bool = False


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


STRING = {"type": "string"}
INTEGER = {"type": "integer"}


REGISTRY: dict[str, NodeKind] = {}
# Definitions stay in REGISTRY for saved graphs, cost estimates and worker execution.
UNREGISTERED = {"filter_rules"}
REQUIRED_PROVIDERS = {"exa_discovery": "exa", "serp_discovery": "tavily"}
LLM_NODES = {"research_entity", "llm_qualify", "extract_organisations"}
REQUIRED_PROVIDERS.update(
    company_discovery="tavily", resolve_company_domains="tavily", operating_company_gate="tavily"
)
LLM_NODES.update({"company_discovery", "resolve_company_domains", "operating_company_gate"})
LLM_NODES.add("find_decision_makers")


def register(node: NodeKind) -> NodeKind:
    if node.kind in REGISTRY:
        raise ValueError(f"Duplicate node kind {node.kind!r}")
    REGISTRY[node.kind] = node
    return node


# ─── Source ──────────────────────────────────────────────────────────────────

COMPANY_PLAN = {
    "brief": {**STRING, "description": "The buyer brief, not a search for competing vendors."},
    "adapters": {
        "type": "array",
        "items": {**STRING, "enum": ["job_postings", "funding_news", "directories"]},
    },
    "roles": {
        "type": "array",
        "items": STRING,
        "description": "Buyer hiring roles, e.g. operations analyst, not 'custom AI clients'.",
    },
    "categories": {
        "type": "array",
        "items": STRING,
        "description": "Buyer industries such as logistics, healthcare or manufacturing.",
    },
    "location": STRING,
    "target_count": {**INTEGER, "minimum": 1, "maximum": 1000, "default": 50},
    "overfetch_factor": {**INTEGER, "minimum": 1, "maximum": 10, "default": 3},
    "max_rounds": {**INTEGER, "minimum": 1, "maximum": 4, "default": 4},
    "max_candidates": {**INTEGER, "minimum": 1, "maximum": 1000, "default": 200},
    "max_search_queries": {**INTEGER, "minimum": 1, "maximum": 100, "default": 36},
    "max_employees": {**INTEGER, "minimum": 1, "maximum": 1000000, "default": 1000},
    "source_node_id": {
        **STRING,
        "description": "Source node for refill continuation; filled by server.",
    },
}

register(
    NodeKind(
        kind="company_discovery",
        category="source",
        title="Find buyer companies",
        description=(
            "Discover named companies from job postings, funding news and category/location "
            "directories. Select adapters and buyer roles/industries from the brief. "
            "Overfetch candidates, not articles. Follow with resolve_company_domains and "
            "operating_company_gate before research. Retain serp_discovery as fallback."
        ),
        config_schema=_schema(COMPANY_PLAN, ["brief", "adapters"]),
        takes_input=False,
        emits=("company_name", "evidence_url", "company_evidence", "source_adapter"),
        cost_flat=_estimate(searches=1, calls=10),
    )
)
register(
    NodeKind(
        kind="resolve_company_domains",
        category="enrich",
        title="Resolve official homepages",
        description=(
            "Resolve names to evidenced official domains and root homepages, "
            "never article paths. Preserve unresolved candidates with a reason."
        ),
        config_schema=_schema(COMPANY_PLAN),
        emits=("organisation_name", "domain", "url", "resolution_status", "resolution_reason"),
        cost_per_lead=_estimate(searches=1, calls=1),
    )
)
register(
    NodeKind(
        kind="operating_company_gate",
        category="decide",
        title="Keep operating buyers",
        description=(
            "Cheap homepage/metadata classification: operating company, publisher, directory, "
            "vendor competitor, too large or unknown. Keep only evidenced companies matching "
            "the brief's buyer fit; record location and size as advisories. Store rejection "
            "reasons, refill until target or bounded search/candidate/budget limits; report "
            "shortfall, never pad results."
        ),
        config_schema=_schema(COMPANY_PLAN, ["brief", "adapters"]),
        emits=(
            "company_class",
            "company_gate_pass",
            "company_gate_reason",
            "company_gate_evidence",
        ),
        cost_per_lead=_estimate(calls=1),
    )
)

register(
    NodeKind(
        kind="seed_input",
        category="source",
        title="Seed input",
        description=(
            "Start from values the user supplies: a URL, a list of domains, a topic. "
            "Use this when the campaign begins from something the user already has, such "
            "as the blog post they want links for."
        ),
        config_schema=_schema(
            {
                "values": {
                    "type": "array",
                    "items": STRING,
                    "description": "The seed values, one lead each.",
                },
                "label": {
                    **STRING,
                    "description": "What these values represent, e.g. 'target post'.",
                },
            },
            required=["values"],
        ),
        emits=("seed",),
        takes_input=False,
    )
)

register(
    NodeKind(
        kind="serp_discovery",
        category="source",
        title="Search the web",
        description=(
            "Run search queries and turn the results into leads. The workhorse for finding "
            "competitors, guest-post targets, directories or companies matching a profile. "
            "Queries may reference seed fields with {{field}}."
        ),
        config_schema=_schema(
            {
                "queries": {
                    "type": "array",
                    "items": STRING,
                    "description": "Search queries. Supports {{field}} from upstream leads.",
                },
                "results_per_query": {**INTEGER, "minimum": 1, "maximum": 25, "default": 10},
                "exclude_domains": {"type": "array", "items": STRING},
            },
            required=["queries"],
        ),
        emits=("url", "domain", "title", "snippet"),
        cost_flat=_estimate(searches=1),
        takes_input=False,
    )
)

register(
    NodeKind(
        kind="exa_discovery",
        category="source",
        title="Find with Exa",
        description=(
            "Describe a set of companies or sites in plain language and let Exa build it. "
            "Slower and dearer than a search, but it enumerates far more of a category than "
            "a results page can, and can answer questions about each item while it looks. "
            "Requires EXA_API_KEY; without it this node is unavailable."
        ),
        config_schema=_schema(
            {
                "query": {
                    **STRING,
                    "description": "The set to build, e.g. 'AI blogs that accept guest posts'.",
                },
                "count": {**INTEGER, "minimum": 1, "maximum": 200, "default": 25},
                "entity": {
                    **STRING,
                    "enum": ["company", "person", "article", "research_paper"],
                    "default": "company",
                },
                "criteria": {
                    "type": "array",
                    "items": STRING,
                    "description": "Conditions each item must satisfy.",
                },
                "enrichments": {
                    "type": "array",
                    "items": STRING,
                    "description": "Questions to answer per item; each becomes a lead field.",
                },
            },
            required=["query"],
        ),
        emits=("url", "domain", "title", "snippet"),
        cost_flat=_estimate(websets=1),
        takes_input=False,
    )
)

register(
    NodeKind(
        kind="csv_import",
        category="source",
        title="Import a list",
        description="Start from a list the user uploads. Each row becomes a lead.",
        config_schema=_schema(
            {
                "upload_id": {**STRING, "description": "Identifier of the uploaded file."},
                "key_column": {**STRING, "description": "Column that identifies a lead."},
            },
            required=["key_column"],
        ),
        emits=("imported",),
        takes_input=False,
    )
)

# ─── Enrich ──────────────────────────────────────────────────────────────────

register(
    NodeKind(
        kind="extract_organisations",
        category="enrich",
        title="Extract organisations",
        description=(
            "Read result pages and extract organisations with explicitly published "
            "names and website domains. Deduplicate by domain, preserve source pages, "
            "and pass organisation domains to research_entity. Never guess a domain."
        ),
        config_schema=_schema(
            {"max_per_page": {**INTEGER, "minimum": 1, "maximum": 30, "default": 10}}
        ),
        emits=("organisation_name", "domain", "url", "organisation_sources"),
        cost_per_lead=_estimate(calls=1),
    )
)

register(
    NodeKind(
        kind="scrape_page",
        category="enrich",
        title="Read the page",
        description=(
            "Fetch a lead's URL and keep its readable text and title. Cheap, and usually "
            "the input to a research or qualification step."
        ),
        config_schema=_schema(
            {
                "url_field": {
                    **STRING,
                    "default": "url",
                    "description": "Lead field holding the URL.",
                },
                "max_chars": {**INTEGER, "default": 6000},
            }
        ),
        emits=("page_title", "page_text"),
        cost_per_lead=0.0,
    )
)

register(
    NodeKind(
        kind="research_entity",
        category="enrich",
        title="Research the lead",
        description=(
            "Search and read about each lead, then extract exactly the fields you specify. "
            "This is where campaign-specific intelligence comes from: define fields like "
            "'recent_post', 'why_relevant' or 'outreach_angle' and they become columns you "
            "can use in emails."
        ),
        config_schema=_schema(
            {
                "fields": {
                    "type": "array",
                    "description": "The fields to extract. These become lead columns.",
                    "items": _schema(
                        {
                            "key": {**STRING, "description": "snake_case column name."},
                            "description": {**STRING, "description": "What to look for."},
                        },
                        required=["key", "description"],
                    ),
                },
                "search_query": {
                    **STRING,
                    "description": "Optional search to run per lead. Supports {{field}}.",
                },
                "use_web_search": {"type": "boolean", "default": True},
            },
            required=["fields"],
        ),
        emits=(),  # dynamic: whatever fields[] declares
        cost_per_lead=_estimate(searches=1, calls=1),
    )
)

register(
    NodeKind(
        kind="find_contact",
        category="enrich",
        title="Find an email address",
        description=(
            "Find the best contact email for each lead's domain. Leads with no address "
            "found are kept but marked, so a later filter can drop them."
        ),
        config_schema=_schema(
            {
                "domain_field": {**STRING, "default": "domain"},
                "prefer_roles": {
                    "type": "array",
                    "items": STRING,
                    "description": "Preferred job titles, most wanted first.",
                },
                "max_contact_pages": {
                    **INTEGER,
                    "minimum": 1,
                    "maximum": 8,
                    "default": 4,
                    "description": "How many contact/about pages to try before giving up.",
                },
                "use_vendor": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Ask the configured contact vendor (Tomba) first, before reading "
                        "the site. Ignored when no vendor is configured."
                    ),
                },
                "people_search": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Search for named people in the preferred roles and confirm their "
                        "address with the company's mail server. Needs no vendor."
                    ),
                },
                "llm_fallback": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Search and extract with a model when no page publishes an address. "
                        "Turn off to keep this node free."
                    ),
                },
            }
        ),
        emits=(
            "email",
            "contact_name",
            "contact_role",
            "contact_source",
            "contact_inferred",
            "contact_provenance",
            "email_status",
        ),
        cost_per_lead=_estimate(searches=1, calls=1),
    )
)

register(
    NodeKind(
        kind="find_decision_makers",
        category="enrich",
        title="Find the decision-makers",
        description=(
            "Turn each company into the people who run it: founders, the CEO and other "
            "C-level officers, or the roles you name. Reads Okom's directory first, then "
            "the company's own leadership page, Wikidata, Companies House and the open "
            "web, keeping the URL and sentence that named each person. Emits one lead per "
            "person, with an address when the mail server or a vendor confirmed one. Put "
            "it after company discovery and before verify_email or the sequence."
        ),
        config_schema=_schema(
            {
                "domain_field": {**STRING, "default": "domain"},
                "roles": {
                    "type": "array",
                    "items": STRING,
                    "description": (
                        "Roles wanted, most wanted first: CEO, Founder, CTO, CFO, COO, CMO, "
                        "CRO, Head of Sales... Words like 'CXO' or 'decision-makers' mean "
                        "the whole leadership."
                    ),
                },
                "max_people": {
                    **INTEGER,
                    "minimum": 1,
                    "maximum": 10,
                    "default": 3,
                    "description": "People per company, most senior first.",
                },
                "use_directory": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Use what Okom already knows about the company before searching."
                    ),
                },
                "fresh_days": {
                    **INTEGER,
                    "minimum": 1,
                    "maximum": 730,
                    "default": 180,
                    "description": "How recent a directory sighting must be to be used as is.",
                },
                "sources": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["team_page", "wikidata", "companies_house", "search", "press"],
                    },
                    "description": "Which public sources to read. All of them by default.",
                },
                "use_model": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Let a model read a leadership page or search snippets the plain "
                        "reader could not. Off keeps this step free of model calls."
                    ),
                },
                "find_addresses": {
                    "type": "boolean",
                    "default": True,
                    "description": "Confirm an address for each person with the mail server.",
                },
                "use_vendor": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Ask the configured contact vendor when the mail server cannot say."
                    ),
                },
            }
        ),
        emits=(
            "contact_name",
            "first_name",
            "last_name",
            "contact_role",
            "function",
            "seniority",
            "evidence_url",
            "evidence_quote",
            "email",
            "email_status",
            "contact_provenance",
            "directory_person_id",
            "organisation_lead_id",
        ),
        cost_per_lead=_estimate(searches=2, calls=1),
    )
)

register(
    NodeKind(
        kind="verify_email",
        category="enrich",
        title="Verify the address",
        description=(
            "Check that an address exists and accepts mail, by asking the domain's mail "
            "server directly (no vendor needed) or a configured vendor. Sending to "
            "unverified addresses is the fastest way to damage a sending domain's reputation."
        ),
        config_schema=_schema(
            {
                "email_field": {**STRING, "default": "email"},
                "accept_mx_only": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "When the mail server cannot be asked about the mailbox, accept an "
                        "address whose domain has mail servers. Turn off to hold those."
                    ),
                },
                "use_vendor": {
                    "type": "boolean",
                    "default": True,
                    "description": "Use the configured verification vendor when there is one.",
                },
            }
        ),
        emits=(
            "email_status",
            "email_verification_method",
            "email_verification_reason",
            "email_catch_all",
            "email_pattern",
        ),
        cost_per_lead=_estimate(verifies=1),
    )
)

# ─── Decide ──────────────────────────────────────────────────────────────────

register(
    NodeKind(
        kind="filter_rules",
        category="decide",
        title="Filter",
        description="Keep only leads matching plain rules on their fields.",
        config_schema=_schema(
            {
                "match": {"type": "string", "enum": ["all", "any"], "default": "all"},
                "rules": {
                    "type": "array",
                    "items": _schema(
                        {
                            "field": STRING,
                            "op": {
                                "type": "string",
                                "enum": [
                                    "equals",
                                    "not_equals",
                                    "contains",
                                    "not_contains",
                                    "exists",
                                    "not_exists",
                                    "gt",
                                    "lt",
                                ],
                            },
                            "value": {},
                        },
                        required=["field", "op"],
                    ),
                },
            },
            required=["rules"],
        ),
    )
)

register(
    NodeKind(
        kind="llm_qualify",
        category="decide",
        title="Qualify with AI",
        description=(
            "Score each lead against a description of what a good fit looks like, and drop "
            "the ones below the threshold. Use when the criteria need judgement rather than "
            "a rule."
        ),
        config_schema=_schema(
            {
                "criteria": {**STRING, "description": "What makes a lead a good fit."},
                "min_score": {
                    **INTEGER,
                    "minimum": 0,
                    "maximum": 100,
                    "default": 40,
                    "description": (
                        "Leads scoring below this are dropped. 40 keeps anything that "
                        "plausibly fits; raise it only when the brief is narrow and the "
                        "list is long."
                    ),
                },
            },
            required=["criteria"],
        ),
        emits=("fit_score", "fit_reason"),
        cost_per_lead=_estimate(calls=1),
    )
)

register(
    NodeKind(
        kind="dedupe",
        category="decide",
        title="Remove duplicates",
        description="Collapse leads that share a field, keeping the first of each.",
        config_schema=_schema(
            {"field": {**STRING, "default": "domain"}},
        ),
    )
)

register(
    NodeKind(
        kind="human_review",
        category="decide",
        title="Ask me to choose",
        description=(
            "Pause and show the user the leads gathered so far so they can pick which ones "
            "continue. Use it before anything expensive or irreversible, especially before "
            "email is sent."
        ),
        config_schema=_schema(
            {
                "title": {**STRING, "default": "Review these leads"},
                "instructions": {**STRING, "description": "What the user should decide."},
                "columns": {
                    "type": "array",
                    "items": STRING,
                    "description": "Lead fields to show as columns.",
                },
            }
        ),
        blocking=True,
    )
)

# ─── Act ─────────────────────────────────────────────────────────────────────

register(
    NodeKind(
        kind="enroll_sequence",
        category="act",
        title="Send an email sequence",
        description=(
            "Enrol each lead into an email sequence. Steps are written by AI at send time "
            "using that lead's researched fields, so every email is specific to its "
            "recipient."
        ),
        config_schema=_schema(
            {
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "items": _schema(
                        {
                            "label": {
                                **STRING,
                                "description": "Step name, e.g. 'Initial outreach'.",
                            },
                            "delay_days": {
                                **INTEGER,
                                "minimum": 0,
                                "description": "Days after the previous step.",
                            },
                            "prompt": {
                                **STRING,
                                "description": "What this email should say and achieve.",
                            },
                            "subject_hint": {
                                **STRING,
                                "description": (
                                    "Optional angle for the subject, as a topic in plain "
                                    "words, e.g. 'their pricing page'. Never a subject line "
                                    "or a template: each subject is written for its "
                                    "recipient."
                                ),
                            },
                        },
                        required=["label", "delay_days", "prompt"],
                    ),
                },
                "email_field": {**STRING, "default": "email"},
                "start_paused": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Enrol leads without sending. Someone must start sending "
                        "explicitly. Leave on unless the user asks to send immediately."
                    ),
                },
                "allow_unverified": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Enrol addresses nothing has confirmed: unverified ones, and "
                        "probable ones on domains that accept every address. On by "
                        "default, because a bounce is caught and suppressed by the inbox "
                        "while a held address is a contact never written to. Turn off to "
                        "send only to addresses a server confirmed. A verify_email node "
                        "marking an address invalid or risky is always held regardless "
                        "of this setting."
                    ),
                },
            },
            required=["steps"],
        ),
        cost_per_lead=_estimate(emails=1),
        terminal=True,
    )
)


# ─── Public helpers ──────────────────────────────────────────────────────────


def get(kind: str) -> NodeKind | None:
    return REGISTRY.get(kind)


def describe_all(credentials: Credentials | None = None) -> list[dict[str, Any]]:
    """Registry as plain data, for the API, the frontend and the agent's tool schema."""
    keys = credentials if credentials is not None else deployment_credentials()
    return [
        {
            "kind": node.kind,
            "category": node.category,
            "title": node.title,
            "description": node.description,
            "config_schema": node.config_schema,
            "emits": list(node.emits),
            "cost_per_lead": node.cost_per_lead,
            "cost_flat": node.cost_flat,
            "takes_input": node.takes_input,
            "terminal": node.terminal,
            "blocking": node.blocking,
        }
        for node in REGISTRY.values()
        if node.kind not in UNREGISTERED
        and (node.kind not in REQUIRED_PROVIDERS or keys.has(REQUIRED_PROVIDERS[node.kind]))
        and (node.kind not in LLM_NODES or keys.has(get_settings().llm_provider.lower()))
    ]


@dataclass(slots=True)
class CostEstimate:
    total_credits: int
    per_node: dict[str, int] = field(default_factory=dict)
    assumed_leads: int = 0


# Which node kinds deliver a billable result, and which result each one delivers. A kind
# absent from here charges nothing no matter what it costs to run.
BILLABLE_RESULTS: dict[str, str] = {"find_contact": pricing.CONTACT_FOUND}


def estimate_charge(graph: dict[str, Any], expected_leads: int = 50) -> CostEstimate:
    """What the customer will be charged for a run: results delivered, at result prices.

    Distinct from `estimate_cost`, which is what the run will cost *us* in vendor calls.
    Only this one is allowed near an affordability check or a price shown to a user; vendor
    cost stopped touching their balance when billing moved to results.

    Assumes every lead yields a contact. That is the true ceiling -- a campaign cannot find
    more contacts than it has leads -- so the estimate reads high rather than inventing a
    conversion rate from one campaign's data. Refusing a run that would have been affordable
    is recoverable; letting one start that is not is what leaves a half-finished lead list.
    """
    per_node: dict[str, int] = {}
    total = 0

    for node in graph.get("nodes", []):
        result = BILLABLE_RESULTS.get(str(node.get("kind", "")))
        if result is None:
            continue
        charge = expected_leads * pricing.result_price(result)
        per_node[str(node.get("id") or node.get("kind"))] = charge
        total += charge

    return CostEstimate(total_credits=total, per_node=per_node, assumed_leads=expected_leads)


def estimate_cost(graph: dict[str, Any], expected_leads: int = 50) -> CostEstimate:
    """Project what a blueprint costs *us* to run, in vendor calls.

    Internal: this is cost of goods, not the customer's bill. They are charged for results
    (`estimate_charge`), so nothing here should reach an affordability check or a price
    shown to a user. It feeds the operator view at /admin and the runaway-cost guard.

    Rough on purpose: it assumes every lead reaches every node, which overestimates
    graphs with filters. Overestimating is the safe direction for a spending cap -- but the
    discovery terms below used to overestimate by 3-10x against real metered spend, which
    left a fresh workspace's signup grant unable to afford even a 10-lead run. The candidate
    count now mirrors what `company_discovery` and `operating_company_gate` actually bound
    themselves to (`target_count * overfetch_factor`, capped at `max_candidates`): `max_rounds`
    only bounds extra refill rounds triggered when a run is resumed short of target, which is
    not the default path, so multiplying by it inflated every estimate by the same constant
    factor regardless of campaign size.
    """
    per_node: dict[str, int] = {}
    total = 0.0

    for node in graph.get("nodes", []):
        kind = REGISTRY.get(node.get("kind", ""))
        if kind is None:
            continue
        cost = kind.cost_flat + kind.cost_per_lead * expected_leads

        # Discovery works on candidates, not just accepted leads. Include the bounded
        # search/refill plan in the preview; actual usage remains metered per operation.
        if kind.kind in {"company_discovery", "resolve_company_domains", "operating_company_gate"}:
            from core.nodes.company_discovery import plan

            config = plan(
                {
                    "brief": "Cost projection",
                    "adapters": ["directories"],
                    "categories": ["company"],
                    "target_count": expected_leads,
                    **(node.get("config") or {}),
                }
            )
            candidates = min(
                config["max_candidates"],
                config["target_count"] * config["overfetch_factor"],
            )
            if kind.kind == "company_discovery":
                # A query returns up to 10 results, each potentially needing extraction; the
                # search stops once enough candidates are gathered, so the queries needed
                # scale with candidates and adapter count rather than the round ceiling.
                queries = min(
                    config["max_search_queries"],
                    -(-candidates // 10) * max(len(config["adapters"]), 1),
                )
                cost = queries * _estimate(searches=1, calls=10)
            elif kind.kind == "resolve_company_domains":
                cost = candidates * _estimate(searches=1, calls=1)
            else:
                cost = candidates * _estimate(calls=1)  # short homepage classification

        # A sequence sends one email per step per lead, not one per lead.
        if kind.kind == "enroll_sequence":
            steps = len(node.get("config", {}).get("steps", []) or [])
            cost = kind.cost_per_lead * expected_leads * max(steps, 1)
        # A SERP node runs every query it is configured with. Costing it as a single search
        # under-read a nine-query node by nine times, and this estimate is what refuses a
        # run the workspace cannot afford, so reading low is the dangerous direction.
        elif kind.kind == "serp_discovery":
            queries = len(node.get("config", {}).get("queries", []) or [])
            cost = kind.cost_flat * max(queries, 1)
        # Research cost scales with how many fields it has to fill.
        elif kind.kind == "research_entity":
            fields = len(node.get("config", {}).get("fields", []) or [])
            cost = kind.cost_per_lead * expected_leads * max(1.0, fields / 4)

        rounded = int(round(cost))
        per_node[node.get("id", kind.kind)] = rounded
        total += rounded

    return CostEstimate(
        total_credits=int(round(total)), per_node=per_node, assumed_leads=expected_leads
    )
