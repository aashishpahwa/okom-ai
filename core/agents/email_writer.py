"""Compose the prompts for one cold email, draft it, and check it before it goes out.

The system prompt is assembled in layers, most general to most specific:

    writing skills     how to write a cold email at all (core/agents/skills/*.md)
  + brand block        who the sender is           <- per workspace, toggleable
  + step instruction   what this email should do   <- per sequence step
  + recipient fields   who is receiving it         <- per recipient

The brand layer is the generalisation of the old hardcoded ODYS_CONTEXT, and it is included
only when the workspace's `use_in_emails` is true. With it off, emails are written from the
campaign prompt and lead research alone, which is what an agency running outreach on a
client's behalf actually wants.

A draft is then checked in code (`check_email`), because a prompt alone does not hold: a
template placeholder, a machine-sounding phrase, a link, a subject copied from the step's
subject direction or already sent to someone else in the campaign. A draft that fails goes
back to the model once with every problem named, the negotiator's loop. A placeholder that
survives that is never sent. Anything softer is sent with the problems logged, because a
slightly long email is still an email and a held one is a lead never written to.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import structlog

from core.agents.copy_checks import (
    GREETING,
    LINK,
    SIMILAR,
    SUBJECT_CLICHES,
    copied_runs,
    find_ai_tells,
    find_placeholders,
    plain_text,
    similarity,
    without_placeholders,
)
from core.agents.prompts import (
    DEFAULT_SYSTEM_PROMPT,
    EMAIL_RULES,
    humanize_html,
    humanize_subject,
    word_count,
)
from core.config import get_settings
from core.errors import ProviderError
from core.providers.base import UsageContext
from core.providers.llm import LLMProvider, workspace_llm

log = structlog.get_logger(__name__)

MAX_DRAFT_ATTEMPTS = 2
MAX_SUBJECT_WORDS = 8
MAX_SUBJECT_CHARS = 60
# The greeting and the sign-off are in the body a word count sees, and not in the range
# the model is given, so the check allows for them rather than punishing a sign-off.
GREETING_ALLOWANCE = 10
FIELD_CHARS = 500

EMAIL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        # First, so the model commits to a detail before it writes a word of the email.
        "hook": {
            "type": "string",
            "description": (
                "The one specific fact from the recipient fields this email is built on, "
                "in a few words. 'none' when the fields give nothing specific."
            ),
        },
        "subject": {
            "type": "string",
            "description": (
                "Subject for this recipient: 2 to 6 words, lowercase or sentence case, "
                "naming something specific to them. No template syntax, no dashes."
            ),
        },
        "body_html": {
            "type": "string",
            "description": (
                "Email body as HTML paragraphs. Each paragraph in its own <p> tag. "
                "No <br>, no lists, no headings, no links: it is sent as plain text."
            ),
        },
    },
    "required": ["hook", "subject", "body_html"],
}

# Fields a node writes for its own bookkeeping: how a lead was found, checked or scored.
# None of it is something a person would mention, and the page dumps among them run to
# thousands of characters of site navigation, which buried the research fields an email
# is written from.
HIDDEN_FIELDS = frozenset(
    {
        "external_key",
        "email",
        "url",
        "page_text",
        "snippet",
        "found_for",
        "contact_source",
        "contact_provenance",
        "contact_inferred",
        "llm_inferred",
        "resolution_status",
        "resolution_reason",
        "resolution_method",
        "upstream_status",
        "company_gate_reason",
        "company_gate_advisory",
        "buyer_fit",
        "size_fit",
        "insufficient_evidence",
        "organisation_sources",
    }
)
HIDDEN_PREFIXES = ("email_", "_")
HIDDEN_SUFFIXES = ("_score", "_evidence", "_grounded", "_url")

# Where a lead keeps the person's name, most specific first. "name" is last because it is
# the field a hand-imported list uses; a value equal to the company is never a first name.
PERSON_NAME_FIELDS = (
    "first_name",
    "contact_first_name",
    "contact_name",
    "full_name",
    "person_name",
    "name",
)
COMPANY_FIELDS = ("company", "company_name", "organisation_name", "organization_name")
HONORIFICS = frozenset({"dr", "mr", "mrs", "ms", "mx", "prof", "sir"})

GREETING_PLACEHOLDER = re.compile(
    r"\b(Hi|Hey|Hello)\s+(?:\{\{[^{}]*\}\}|\[[^\]]*\])", re.IGNORECASE
)


@dataclass(slots=True)
class Brand:
    """The workspace (or campaign) brand, as email generation sees it."""

    company_name: str = ""
    summary: str = ""
    what_we_sell: str = ""
    icp: str = ""
    tone_notes: str = ""
    proof_points: list[str] = field(default_factory=list)
    use_in_emails: bool = True

    @classmethod
    def from_row(cls, row: dict[str, Any] | None) -> Brand | None:
        if not row:
            return None
        return cls(
            company_name=row.get("company_name") or "",
            summary=row.get("summary") or "",
            what_we_sell=row.get("what_we_sell") or "",
            icp=row.get("icp") or "",
            tone_notes=row.get("tone_notes") or "",
            proof_points=list(row.get("proof_points") or []),
            use_in_emails=bool(row.get("use_in_emails", True)),
        )


@dataclass(slots=True)
class DraftRequest:
    step_number: int = 1
    total_steps: int = 1
    step_label: str = ""
    step_prompt: str = ""
    sender_name: str = ""
    lead: dict[str, Any] = field(default_factory=dict)
    # Earlier emails in this send cycle: {"step", "subject", "sent_at", "body"}.
    previous_steps: list[dict[str, Any]] = field(default_factory=list)
    subject_hint: str = ""
    # What the campaign is for, in the user's own words. With the brand toggle off it is
    # the only place the writer learns what is being offered.
    campaign_brief: str = ""
    # Opening subjects already sent in this campaign, newest first. Step one only.
    recent_subjects: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Draft:
    subject: str
    body_html: str
    words: int
    credits: int
    hook: str = ""
    attempts: int = 1
    # Rules the final draft still breaks. Empty on a clean draft.
    problems: list[str] = field(default_factory=list)


def build_brand_block(brand: Brand | None) -> str:
    """Render the brand layer, or nothing at all.

    Returns "" when there is no brand or the toggle is off. That empty string is the whole
    mechanism behind the Settings switch: no branch anywhere else needs to know about it.
    """
    if brand is None or not brand.use_in_emails:
        return ""

    lines: list[str] = []
    if brand.company_name:
        lines.append(f"You are writing on behalf of {brand.company_name}.")
    if brand.summary:
        lines.append(brand.summary)
    if brand.what_we_sell:
        lines.append(f"What they sell: {brand.what_we_sell}")
    if brand.icp:
        lines.append(f"Who they sell to: {brand.icp}")
    if brand.tone_notes:
        lines.append(f"House tone: {brand.tone_notes}")
    if brand.proof_points:
        facts = "\n".join(f"- {p}" for p in brand.proof_points)
        lines.append("Facts you may cite (only these, and only when relevant):\n" + facts)

    if not lines:
        return ""
    return "=== ABOUT THE SENDER ===\n" + "\n\n".join(lines)


def build_system_prompt(
    brand: Brand | None,
    *,
    sender_name: str = "",
    custom_prompt: str = "",
) -> str:
    """Assemble the layers into one system prompt."""
    sections = [custom_prompt.strip() or DEFAULT_SYSTEM_PROMPT]

    brand_block = build_brand_block(brand)
    if brand_block:
        sections.append(brand_block)

    sections.append(EMAIL_RULES)

    if sender_name:
        sections.append(f"Sender sign-off: {sender_name}")

    return "\n\n".join(sections)


# ─── What the writer is told about the recipient ─────────────────────────────


def _field_text(value: Any) -> str:
    if value is None or value == "" or value == [] or value == {}:
        return ""
    if isinstance(value, bool):
        text = "yes" if value else "no"
    elif isinstance(value, list | tuple):
        text = "; ".join(t for t in (_field_text(v) for v in value) if t)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= FIELD_CHARS:
        return text
    return text[:FIELD_CHARS].rsplit(" ", 1)[0] + " ..."


def recipient_fields(lead: dict[str, Any]) -> dict[str, str]:
    """The lead as the writer should see it: research, not bookkeeping, and nothing huge.

    Lead columns are defined per campaign by the architect, so this cannot be a list of
    fields to keep. It is a list of fields to drop, and every value is capped.
    """
    out: dict[str, str] = {}
    for key, value in lead.items():
        if key in HIDDEN_FIELDS or key.startswith(HIDDEN_PREFIXES) or key.endswith(HIDDEN_SUFFIXES):
            continue
        text = _field_text(value)
        if text:
            out[key] = text
    return out


def company_of(lead: dict[str, Any]) -> str:
    for key in COMPANY_FIELDS:
        value = str(lead.get(key) or "").strip()
        if value:
            return value
    return ""


def first_name_of(lead: dict[str, Any]) -> str:
    """The recipient's first name, or "" when the lead does not name a person."""
    companies = {str(lead.get(key) or "").strip().casefold() for key in COMPANY_FIELDS}
    for key in PERSON_NAME_FIELDS:
        name = str(lead.get(key) or "").strip()
        if not name or "@" in name or name.casefold() in companies:
            continue
        words = [w.strip(",.") for w in name.split()]
        words = [w for w in words if w and w.casefold().rstrip(".") not in HONORIFICS]
        if words and re.fullmatch(r"[^\W\d_][^\W\d_'.-]*(?:['.-][^\W\d_]+)*", words[0]):
            return words[0][:1].upper() + words[0][1:]
    return ""


def greeting_for(lead: dict[str, Any]) -> str:
    """The greeting code writes in when a draft leaves it out."""
    first_name = first_name_of(lead)
    if first_name:
        return f"Hi {first_name},"
    company = company_of(lead)
    return f"Hi {company} team," if company else "Hi there,"


def step_brief(step: int, total: int) -> tuple[str, int, int]:
    """What this position in the sequence asks of the email, and its body word range."""
    if step <= 1:
        return (
            "This is the first email. Write it with the first cold email skill, and write "
            "its subject for this recipient.",
            50,
            125,
        )
    if total >= 3 and step >= total:
        return (
            "This is the last email in the sequence: a short, polite close. Say it is the "
            "last note, give them an easy out, and leave the door open.",
            20,
            50,
        )
    if step == 2:
        return (
            "This is follow-up 1: one new reason to reply, built on a different detail "
            "than the first email used.",
            30,
            75,
        )
    return (
        f"This is follow-up {step - 1}: change the angle entirely. A different problem, "
        "an observation they can use even if they never reply, or a question about how "
        "they handle it today.",
        30,
        60,
    )


def build_user_message(request: DraftRequest) -> str:
    """Describe this specific email: where it sits in the sequence and who it is going to."""
    step = max(1, request.step_number)
    lead = request.lead
    fields = recipient_fields(lead)
    context = "\n".join(f"{key}: {value}" for key, value in fields.items())

    parts = [
        "Recipient fields (the only facts you may use about them):\n"
        + (context or "No recipient details available.")
    ]
    if request.campaign_brief.strip():
        parts.append(
            "What the sender wants from this campaign, in their words:\n"
            + request.campaign_brief.strip()[:1500]
        )

    position, low, high = step_brief(step, request.total_steps)
    parts.append(
        f"Sequence position: email {step} of {request.total_steps} "
        f'(label: "{request.step_label}"). {position}'
    )

    if request.previous_steps:
        earlier = []
        for sent in request.previous_steps:
            line = (
                f"Email {sent.get('step')}, sent {sent.get('sent_at')}, "
                f'subject "{sent.get("subject") or ""}"'
            )
            body = str(sent.get("body") or "").strip()
            earlier.append(f"{line}:\n{body}" if body else line)
        parts.append(
            "Earlier emails in this thread, oldest first. Do not repeat their hook, their "
            "wording or their ask:\n\n" + "\n\n".join(earlier)
        )

    if request.step_prompt:
        parts.append(
            f"What this email should do:\n{request.step_prompt}\n"
            "(A name in double braces here means that recipient field above. Use its value, "
            "never the braces.)"
        )

    if step == 1:
        # A hint with template syntax in it is a subject line to fill in, not an angle, and
        # shown to the model it pulls every subject back towards its fixed words. Campaigns
        # the architect built before it was told otherwise still carry them.
        if request.subject_hint and not find_placeholders(request.subject_hint):
            parts.append(
                f"Subject direction (a topic to aim at, not words to copy or fill in): "
                f"{request.subject_hint}"
            )
        if request.recent_subjects:
            used = "\n".join(f"- {s}" for s in request.recent_subjects)
            parts.append(
                "Subjects already sent to other recipients in this campaign. Yours must not "
                f"share their wording or their pattern:\n{used}"
            )
    else:
        parts.append(
            "This email goes out as a reply in the first email's thread, so its subject is "
            "not shown. Return a short plain subject anyway; it is used only if the thread "
            "cannot be found."
        )

    first_name = first_name_of(lead)
    if first_name:
        parts.append(f'Greeting: "Hi {first_name}," on its own line.')
    else:
        # A generic inbox read by a team: greeting that team by name is warmer than "there",
        # and a domain ("node6.ai team") is not a name, so the model spells it from the fields.
        company = company_of(lead)
        team = (
            f'"Hi {company} team,"'
            if company
            else "the team by the company's own name, spelled the way the recipient fields spell it"
        )
        parts.append(
            f'No contact name is known. Greeting: "Hi there," or {team}, on its own line. '
            "Prefer the team by name when you know it. Never a placeholder or a made-up name."
        )
    parts.append(f'Sign off with the sender\'s name alone: "{request.sender_name}".')
    parts.append(f"Body length: {low} to {high} words. Count them.")

    return "\n\n".join(parts)


# ─── Checks ──────────────────────────────────────────────────────────────────


def subject_problems(subject: str, *, hint: str = "", recent: list[str] | None = None) -> list[str]:
    """Why a first email's subject would read as a template, phrased for the model."""
    problems: list[str] = []
    if len(subject.split()) > MAX_SUBJECT_WORDS or len(subject) > MAX_SUBJECT_CHARS:
        problems.append(f'The subject "{subject}" is too long. Use 2 to 6 words.')
    lowered = subject.lower()
    cliche = next((c for c in SUBJECT_CLICHES if c in lowered), "")
    if cliche:
        problems.append(
            f'The subject uses "{cliche}", which every cold email uses. Name something '
            "specific to this recipient instead."
        )
    if re.match(r"^\s*(re|fwd?)\s*:", subject, re.IGNORECASE):
        problems.append("The subject pretends to be a reply or a forward. Write a plain one.")
    if "!" in subject:
        problems.append("No exclamation mark in the subject.")
    skeleton = without_placeholders(hint)
    if skeleton and similarity(subject, skeleton) >= SIMILAR:
        problems.append(
            "The subject copies the subject direction. That is a topic to aim at, not words "
            "to reuse. Write a subject that could only be for this recipient."
        )
    close = next((s for s in recent or [] if similarity(subject, s) >= SIMILAR), None)
    if close:
        problems.append(
            f'The subject is too close to "{close}", already sent to someone else in this '
            "campaign. Write one that could only be for this recipient."
        )
    return problems


def check_email(subject: str, body_html: str, request: DraftRequest) -> list[str]:
    """Rule violations in a draft, phrased so the model can repair them."""
    plain = plain_text(body_html)
    if not plain:
        return ["The body is empty."]

    problems: list[str] = []
    for where, text in (("subject", subject), ("body", body_html)):
        found = find_placeholders(text)
        if found:
            problems.append(
                f"The {where} contains template placeholders ({', '.join(found[:3])}). "
                "Write the real words from the recipient fields, or leave the detail out."
            )

    tells = list(dict.fromkeys(find_ai_tells(subject) + find_ai_tells(body_html)))
    if tells:
        problems.append(
            "Rewrite without these machine-sounding words and phrases: "
            + ", ".join(f'"{t}"' for t in tells)
        )

    _, _, high = step_brief(max(1, request.step_number), request.total_steps)
    words = word_count(body_html)
    if words > high + GREETING_ALLOWANCE:
        problems.append(f"The body is {words} words. Cut it to {high} or fewer.")
    if LINK.search(plain):
        problems.append("Remove the link. Name the thing in words instead.")
    if ";" in plain:
        problems.append("Replace every semicolon with a full stop.")
    if plain.count("!") > 1:
        problems.append("Use one exclamation mark at most, and usually none.")
    lifted = copied_runs(body_html, f"{request.step_prompt}\n{request.campaign_brief}")
    if lifted:
        problems.append(
            "These words are lifted from your instructions, which the recipient never sees: "
            + ", ".join(f'"{run}"' for run in lifted[:3])
            + ". Say what they mean in your own plain words."
        )

    if request.step_number <= 1:
        problems += subject_problems(
            subject, hint=request.subject_hint, recent=request.recent_subjects
        )
    return problems


# ─── Drafting ────────────────────────────────────────────────────────────────


async def draft_email(
    ctx: UsageContext,
    request: DraftRequest,
    *,
    brand: Brand | None = None,
    custom_prompt: str = "",
    llm: LLMProvider | None = None,
) -> Draft:
    """Generate one email, checked and repaired once. Metered against the workspace in `ctx`."""
    llm = llm or await workspace_llm(ctx)

    system = build_system_prompt(
        brand, sender_name=request.sender_name, custom_prompt=custom_prompt
    )
    instruction = build_user_message(request)
    max_tokens = get_settings().email_draft_max_tokens

    credits = 0
    subject = body_html = hook = ""
    problems: list[str] = []
    attempt = 0
    for attempt in range(1, MAX_DRAFT_ATTEMPTS + 1):
        prompt = instruction
        if problems:
            prompt += (
                "\n\nYour previous draft broke these rules. Fix every one and keep what was "
                "good:\n"
                + "\n".join(f"- {p}" for p in problems)
                + f"\n\nPrevious subject: {subject}\nPrevious body:\n{body_html}"
            )

        data, response = await llm.json_object(
            ctx, instruction=prompt, schema=EMAIL_SCHEMA, system=system, max_tokens=max_tokens
        )
        credits += response.credits

        hook = str(data.get("hook") or "")
        subject = humanize_subject(str(data.get("subject", "")))
        body_html = humanize_html(str(data.get("body_html", "")))
        if body_html and not GREETING.match(plain_text(body_html)):
            # Half the real drafts told to greet "the team by name" dropped the greeting
            # altogether. There is one right answer, so it is written in, not sent back for.
            body_html = f"<p>{greeting_for(request.lead)}</p>{body_html}"
        if not subject or not body_html:
            problems = ["The subject or the body was empty."]
            continue

        problems = check_email(subject, body_html, request)
        if not problems:
            break
        log.info("email_writer.draft_rejected", attempt=attempt, problems=problems)

    if not subject or not body_html:
        raise ProviderError(
            "email_writer", "model returned an empty subject or body", retryable=True
        )

    # The one placeholder with an obvious right answer is fixed rather than refused.
    body_html = GREETING_PLACEHOLDER.sub(r"\1 there", body_html)
    leftovers = find_placeholders(subject) + find_placeholders(body_html)
    if leftovers:
        # Never sent: a mail-merge token is the one thing that tells a recipient, beyond
        # argument, that nobody wrote to them. Not retryable, because the same fields and
        # the same instruction produce the same draft; the enrolment says why it stopped.
        raise ProviderError(
            "email_writer",
            f"draft still had template placeholders after {attempt} attempts "
            f"({', '.join(leftovers[:3])}), so it was not sent",
            retryable=False,
        )
    if problems:
        log.warning("email_writer.sent_with_problems", problems=problems)

    return Draft(
        subject=subject,
        body_html=body_html,
        words=word_count(body_html),
        credits=credits,
        hook=hook,
        attempts=attempt,
        problems=problems,
    )
