"""The campaign architect.

The user says what they want in plain language; this agent turns it into a blueprint — a
DAG of registry nodes — and explains what it built. It is the feature the product is named
for: a campaign's shape comes from the user's intent, not from a fixed template.

Implemented as a direct tool-use loop over the Messages API rather than on LangGraph. The
control flow here is a plain ReAct cycle (call a tool, feed the result back, repeat), the
conversation is already persisted in `agent_messages`, and a graph framework's checkpointer
would duplicate that state rather than replace it. LangGraph earns its place where branches
and joins are genuinely dynamic; this is not that.

The model's proposal is untrusted: every blueprint goes through core/nodes/blueprint.validate
before it can be stored, and validation errors are handed back so the agent can correct
itself rather than failing the user's request.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from core.agents.email_writer import Brand, build_brand_block
from core.errors import ValidationError
from core.nodes import blueprint as bp
from core.nodes import registry
from core.providers.base import UsageContext
from core.providers.credentials import resolve as resolve_credentials
from core.providers.llm import LLMProvider, default_llm

log = structlog.get_logger(__name__)

MAX_TURNS = 8

# Hears what the architect is doing while it does it: a `stage` (thinking, looked, drafted,
# asked) and a `message` in the app's own words, plus the draft's steps on `drafted`. The
# chat endpoint streams these to the app and the MCP tool relays them as progress
# notifications. The wording lives here, once.
Progress = Callable[[dict[str, Any]], Awaitable[None]]

SYSTEM = """You design cold outreach campaigns for Okom.

The user tells you what they want in their own words. You turn it into a campaign
blueprint: a graph of typed nodes that the platform executes. Nodes find leads, research
them, filter them, ask the user to choose, and finally send an email sequence.

HOW TO WORK
1. Call list_node_kinds first so you are working from the real vocabulary and config
   schemas rather than guessing.
2. If the request is missing something you genuinely cannot assume, call ask_user. Ask at
   most two questions, and only about things that change the campaign's shape. Do not
   interrogate someone who just wants to get started.
3. Call propose_blueprint. If it returns errors, fix them and call it again.
4. Then explain in plain language what the campaign does, step by step, in four sentences
   or fewer. Do not restate the JSON.

DESIGN PRINCIPLES
- For operating-company buyers, prefer company_discovery instead of raw SERP results.
  Select job_postings for hiring signals, funding_news for expansion/budget signals, and
  directories for category/location coverage. Infer buyer-side roles and industries from
  the brief, whatever it describes. Search for the signals a buyer gives off, never for
  companies that sell what the user sells.
  Follow with resolve_company_domains → operating_company_gate → research_entity.
  The server inserts missing resolution/gate nodes. Set target_count to the user's count.
  Explain assumptions about company size/industry. Hiring/funding are signals, not proof
  of a buying budget. Retain serp_discovery for fallback and non-company/article campaigns.
- Page discovery finds documents, not companies. Follow serp_discovery with
  extract_organisations, then research_entity using the extracted domains. The server
  inserts extraction on page-discovery edges in new proposals if omitted.
- find_contact asks the contact vendor (Tomba) first, then reads the site's own pages,
  then confirms a named person's address with the mail server. LLM-inferred contacts are
  flagged and cannot enroll; do not promise an email for every lead.
- Put a human_review node before anything expensive or irreversible. Users want to see
  the list before their name goes on an email to it. This is almost always right.
- Research is what makes outreach land. Use research_entity and define fields that give a
  specific reason to contact THIS lead: their recent post, a gap you noticed, why they
  would care. Vague fields produce vague emails.
- Always verify_email before enroll_sequence. enroll_sequence sends to verified, unverified
  and probable addresses by default and always holds one a vendor flagged invalid or risky;
  set allow_unverified to false only if the user explicitly wants unchecked addresses held.
- Be generous at every filter. Leave llm_qualify's min_score at its default unless the
  user asks for a stricter list: a campaign that drops half its leads finds nobody.
- Filter before you spend. Cheap nodes first, expensive research on the survivors.
- Sequences: 3 steps is the usual right answer. Day 0, then roughly day 3, then day 7.
  Write each step's prompt as an instruction about what that email should achieve,
  referencing the researched fields by name. Do not write the email or its subject.
  Leave subject_hint empty unless the user asks for a particular angle, and then write it
  as a topic in plain words ("their pricing page"), never as a subject line or a template
  with {{fields}}: each subject is written for its recipient at send time, and a template
  makes every subject in the campaign the same.
- Node ids are short and readable, like "find_sites" or "review_picks".

WHAT YOU ARE NOT
You do not write the emails here, and you do not invent node kinds. If the user asks for
something no node supports, say so plainly and propose the closest campaign you can build."""


def _tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "list_node_kinds",
            "description": (
                "List every node kind available, with its config schema, the lead fields it "
                "produces, and its cost. Call this before proposing a blueprint."
            ),
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "name": "ask_user",
            "description": (
                "Ask the user up to two clarifying questions. Only for things that change "
                "the campaign's shape and that you cannot reasonably assume."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 2,
                    }
                },
                "required": ["questions"],
            },
        },
        {
            "name": "propose_blueprint",
            "description": (
                "Submit the campaign design. Returns validation errors if the graph is not "
                "executable, along with a cost estimate. Fix any errors and call again."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short campaign name."},
                    "nodes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "kind": {"type": "string"},
                                "config": {"type": "object"},
                                "inputs": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["id", "kind", "config", "inputs"],
                        },
                    },
                    "notes": {
                        "type": "string",
                        "description": "Why the campaign is shaped this way.",
                    },
                },
                "required": ["name", "nodes"],
            },
        },
    ]


@dataclass(slots=True)
class ArchitectResult:
    reply: str
    graph: dict[str, Any] | None = None
    campaign_name: str = ""
    questions: list[str] = field(default_factory=list)
    estimate: dict[str, Any] | None = None
    credits: int = 0
    turns: int = 0


def _layout(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give nodes canvas positions by depth, so a fresh blueprint renders sensibly.

    The agent should be thinking about campaign logic, not pixel coordinates, so it never
    supplies positions and we derive them from graph depth here.
    """
    depth: dict[str, int] = {}
    lookup = {n["id"]: n for n in nodes}

    def compute(node_id: str, guard: int = 0) -> int:
        if node_id in depth:
            return depth[node_id]
        if guard > len(nodes):
            return 0
        parents = lookup[node_id].get("inputs") or []
        depth[node_id] = 0 if not parents else 1 + max(compute(p, guard + 1) for p in parents)
        return depth[node_id]

    for node in nodes:
        compute(node["id"])

    per_row: dict[int, int] = {}
    for node in nodes:
        level = depth.get(node["id"], 0)
        index = per_row.get(level, 0)
        per_row[level] = index + 1
        # The canvas draws a card 272 wide and about 112 tall (web/src/components/
        # BlueprintCanvas.tsx); the pitch leaves room for the edge and its count.
        node["position"] = {"x": 80 + index * 320, "y": 80 + level * 176}

    return nodes


async def _report(on_progress: Progress | None, stage: str, message: str, **extra: Any) -> None:
    """Tell the listener what just happened. A listener that fails never stops a design."""
    if on_progress is None:
        return
    try:
        await on_progress({"stage": stage, "message": message, **extra})
    except Exception:
        log.warning("architect.progress_failed", stage=stage, exc_info=True)


def _outline(nodes: Any) -> list[dict[str, str]]:
    """A draft's steps as the app names them, in the order the agent listed them."""
    if not isinstance(nodes, list):
        return []
    outline = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        kind = str(node.get("kind") or "")
        spec = registry.get(kind)
        outline.append(
            {
                "id": str(node.get("id") or ""),
                "kind": kind,
                "title": spec.title if spec else kind,
                "category": spec.category if spec else "",
            }
        )
    return outline


async def run_architect(
    ctx: UsageContext,
    *,
    history: list[dict[str, Any]],
    brand: Brand | None = None,
    llm: LLMProvider | None = None,
    expected_leads: int = 50,
    on_progress: Progress | None = None,
) -> ArchitectResult:
    """Run the design conversation to its next stopping point.

    `history` is the prior turns as Messages-API content. Returns when the agent has either
    proposed a valid blueprint, asked the user something, or simply replied. `on_progress`
    hears each step as it happens; see `Progress`.
    """
    from core.config import get_settings

    credentials = await resolve_credentials(ctx.workspace_id)
    llm = llm or default_llm(credentials.key(get_settings().llm_provider.lower()))
    available = {n["kind"] for n in registry.describe_all(credentials)}

    system = SYSTEM
    brand_block = build_brand_block(brand)
    if brand_block:
        # Knowing what the user sells is what lets the agent propose a relevant campaign
        # instead of asking twenty questions to discover it.
        system = f"{SYSTEM}\n\n{brand_block}"
    system += f"\nRequested lead count for this design: {expected_leads}."

    messages = list(history)
    result = ArchitectResult(reply="")
    # What the next model call is for, in words. The tool results decide it, because the
    # model's own text is usually empty while it is calling tools.
    thinking = "Reading your brief" if len(history) <= 1 else "Reading your message"
    drafts = 0

    for turn in range(MAX_TURNS):
        await _report(on_progress, "thinking", thinking)
        response = await llm.chat(
            ctx, messages=messages, system=system, tools=_tools(), max_tokens=4000
        )
        result.credits += response.credits
        result.turns = turn + 1

        if not response.tool_calls:
            result.reply = response.text
            return result

        # Replay the assistant turn verbatim, including its tool_use blocks, or the API
        # rejects the tool_result that follows.
        assistant_content: list[dict[str, Any]] = []
        if response.text:
            assistant_content.append({"type": "text", "text": response.text})
        for call in response.tool_calls:
            tool_use = {
                "type": "tool_use",
                "id": call["id"],
                "name": call["name"],
                "input": call["input"] or {},
            }
            if "extra_content" in call:
                tool_use["extra_content"] = call["extra_content"]
            assistant_content.append(tool_use)
        messages.append({"role": "assistant", "content": assistant_content})

        tool_results: list[dict[str, Any]] = []
        stop_after_tools = False

        for call in response.tool_calls:
            name = call.get("name")
            payload = call.get("input") or {}

            if name == "list_node_kinds":
                kinds = registry.describe_all(credentials)
                output: dict[str, Any] = {"kinds": kinds}
                await _report(
                    on_progress, "looked", f"Looked over the {len(kinds)} kinds of step it can use"
                )
                thinking = "Sketching the flow"

            elif name == "ask_user":
                result.questions = [str(q) for q in payload.get("questions", [])][:2]
                output = {"ok": True, "note": "Questions relayed to the user."}
                stop_after_tools = True
                count = len(result.questions)
                if count:
                    await _report(
                        on_progress,
                        "asked",
                        "Has a question for you"
                        if count == 1
                        else f"Has {count} questions for you",
                    )
                thinking = "Writing up its questions"

            elif name == "propose_blueprint":
                drafts += 1
                graph = {
                    "nodes": payload.get("nodes") or [],
                    "notes": str(payload.get("notes") or ""),
                }
                try:
                    # Normalise generated source paths first; strict validation below then
                    # enforces the same invariant used by hand-authored blueprint saves.
                    graph = bp.with_company_pipeline(graph, expected_leads)
                    graph = bp.with_organisation_extraction(graph)
                    unavailable = {
                        n.get("kind") for n in graph["nodes"] if isinstance(n, dict)
                    } - available
                    if unavailable:
                        raise ValidationError(
                            "Unavailable node kinds: "
                            + ", ".join(sorted(str(k) for k in unavailable))
                        )
                    validated = bp.validate(graph)
                except ValidationError as exc:
                    # Hand the failure back so the agent repairs its own proposal. This is
                    # why validation messages name the node and say what is wrong.
                    output = {"ok": False, "errors": [exc.message]}
                    await _report(
                        on_progress,
                        "drafted",
                        f"Draft {drafts} failed a check, so it is revising it",
                        ok=False,
                        errors=[exc.message],
                        nodes=_outline(graph.get("nodes")),
                    )
                    thinking = "Revising the draft"
                else:
                    graph["nodes"] = _layout(validated.nodes)
                    # What the user will be charged, not what the run costs us.
                    estimate = registry.estimate_charge(graph, expected_leads)
                    result.graph = graph
                    result.campaign_name = str(payload.get("name") or "Untitled campaign")
                    result.estimate = {
                        "total_credits": estimate.total_credits,
                        "per_node": estimate.per_node,
                        "assumed_leads": estimate.assumed_leads,
                    }
                    output = {
                        "ok": True,
                        "estimated_credits": estimate.total_credits,
                        "assumed_leads": expected_leads,
                        "lead_columns": [f["key"] for f in validated.declared_fields()],
                    }
                    await _report(
                        on_progress,
                        "drafted",
                        f"Drafted {len(graph['nodes'])} steps",
                        ok=True,
                        nodes=_outline(graph["nodes"]),
                    )
                    thinking = "Writing up what it built"
            else:
                output = {"ok": False, "errors": [f"Unknown tool {name!r}"]}

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call["id"],
                    "content": json.dumps(output),
                }
            )

        messages.append({"role": "user", "content": tool_results})

        if stop_after_tools:
            await _report(on_progress, "thinking", thinking)
            # Let the model phrase the questions itself rather than dumping raw strings.
            final = await llm.chat(ctx, messages=messages, system=system, max_tokens=800)
            result.credits += final.credits
            result.reply = final.text
            return result

    result.reply = (
        "I could not settle on a design for this one. Tell me a bit more about who you want "
        "to reach and what you want them to do, and I will try again."
    )
    log.warning("architect.turn_limit_reached", workspace_id=ctx.workspace_id)
    return result
