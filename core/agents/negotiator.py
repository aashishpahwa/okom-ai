"""The reply negotiator: classify an inbound reply, then draft the answer.

Two bounded steps, in the shape of the other agents in this package:

  classify_reply   one structured call. Seven labels, one reason.
  draft_reply      at most two structured calls. The first draft is checked against the
                   hard rules below; a draft that breaks one is sent back once with the
                   violation named, exactly as the architect hands validation errors back
                   to itself. A second failure is not sent, it goes to a human.

What the draft is built from is the whole point: the lead's researched fields, the campaign
brief, the brand profile and the full thread. The model may only use those. Everything a
reply could get wrong in a way that costs the customer money or trust is a hard rule in
the prompt AND a check in code, because a prompt alone does not hold.

Escalation is code, not model judgement. A reply that mentions legal action, a refund, or
is plainly angry is flagged for a person before any model sees it, so the outcome does not
depend on how a model read the tone that day.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import structlog

from core.agents import skills
from core.agents.copy_checks import find_ai_tells, find_placeholders, plain_text
from core.agents.email_writer import Brand, build_brand_block
from core.agents.prompts import humanize_html, humanize_subject, word_count
from core.config import get_settings
from core.errors import ProviderError
from core.mail import window
from core.providers.base import UsageContext
from core.providers.llm import LLMProvider, workspace_llm
from core.repositories.replies import LABELS

log = structlog.get_logger(__name__)

MAX_DRAFT_ATTEMPTS = 2
MEETING_SLOTS = 3
MAX_REPLY_WORDS = 120
# The labels whose answer proposes a call. "Not now" is answered by asking when to come
# back: offering three slots to someone who just said the timing is wrong is what made the
# replies read as a machine that had not listened.
TIMES_OFFERED_FOR = frozenset({"interested", "objection"})

# ─── Escalation ──────────────────────────────────────────────────────────────

ESCALATION_PATTERNS: dict[str, re.Pattern[str]] = {
    "legal": re.compile(
        r"\b(legal( action| team| department| counsel)?|lawyer|attorney|solicitor|lawsuit|"
        r"litigation|sue you|suing|cease and desist|gdpr|can-spam|data protection|"
        r"regulator|complaint to)\b",
        re.IGNORECASE,
    ),
    "refund": re.compile(
        r"\b(refund(s|ed)?|chargeback|money back|reimburse(ment)?|dispute the charge)\b",
        re.IGNORECASE,
    ),
    "anger": re.compile(
        r"\b(furious|angry|outraged|disgusted|disgusting|unacceptable|harass(ing|ment)?|"
        r"scam(mer)?|spammer|f\*+k|fuck|shit|pissed|how dare you|leave me alone|"
        r"stop harassing)\b",
        re.IGNORECASE,
    ),
}


def detect_escalation(text: str) -> str:
    """The reason a human must answer this reply, or "" when the agent may proceed."""
    plain = re.sub(r"<[^>]+>", " ", text or "")
    for reason, pattern in ESCALATION_PATTERNS.items():
        if pattern.search(plain):
            return reason
    return ""


# ─── Heuristics that need no model ───────────────────────────────────────────

BOUNCE_SENDERS = re.compile(r"^(mailer-daemon|postmaster|no-?reply\+bounces?)@", re.IGNORECASE)
BOUNCE_SUBJECTS = re.compile(
    r"(undeliver|delivery (status|failure)|mail delivery failed|returned mail|"
    r"failure notice|not delivered)",
    re.IGNORECASE,
)


def looks_like_bounce(from_email: str, subject: str) -> bool:
    """Bounces are machine mail with a fixed vocabulary. No credits need be spent on them."""
    return bool(BOUNCE_SENDERS.search(from_email or "")) or bool(
        BOUNCE_SUBJECTS.search(subject or "")
    )


# A reply is quoted history stripped by the time it reaches here (see core.mail.quoting),
# so this is a second, independent gate on top of the model's own label: the bare word
# "unsubscribe" surviving into the fresh text is not enough on its own to end a
# conversation and suppress an address, which is not undoable. The match requires an
# actual first-person directive -- "unsubscribe me", "stop emailing me", "opt out" -- not
# just the word appearing somewhere in what they wrote.
UNSUBSCRIBE_INTENT = re.compile(
    r"\bunsubscribe\b[^.!?\n]{0,25}\bme\b|\bme\b[^.!?\n]{0,25}\bunsubscribe\b|"
    r"\bopt(?:[\s-]?out)\b|\bopt me out\b|\bremove me\b|\btake me off\b|"
    r"\bstop (?:emailing|sending|contacting|messaging|texting) me\b|"
    r"\b(?:do not|don'?t) (?:email|contact|message) me\b",
    re.IGNORECASE,
)

# A negation governing "unsubscribe" or "opt" flips the request on its head: "don't
# unsubscribe me" and "please don't opt me out" ask to stay on the list, not leave it. This
# is not applied to the "don't email/contact/message me" alternative above -- there the
# negation phrasing *is* the request, not a negation of one.
_NEGATION_BEFORE = re.compile(
    r"\b(?:don'?t|do not|doesn'?t|does not|won'?t|will not|never|no need to|not)\s*$",
    re.IGNORECASE,
)
_STOP_WORD = re.compile(r"\bunsubscrib\w*\b|\bopt\b", re.IGNORECASE)
KEEP_ME = re.compile(r"\bkeep me\b", re.IGNORECASE)


def _negated(plain: str, pos: int) -> bool:
    return bool(_NEGATION_BEFORE.search(plain[:pos]))


def has_unsubscribe_intent(text: str) -> bool:
    """A directive to stop, not merely the word "unsubscribe" appearing in the text.

    A reply that asks to stay on the list -- "don't unsubscribe me", "not unsubscribing",
    "keep me on the list" -- must not trip the same gate as an actual request to leave it.
    """
    plain = re.sub(r"<[^>]+>", " ", text or "")

    keep = KEEP_ME.search(plain)
    if keep and not _negated(plain, keep.start()):
        return False

    for match in UNSUBSCRIBE_INTENT.finditer(plain):
        stop = _STOP_WORD.search(plain, match.start(), match.end())
        if stop and _negated(plain, stop.start()):
            continue
        return True
    return False


# ─── Classification ──────────────────────────────────────────────────────────

CLASSIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": list(LABELS)},
        "reason": {
            "type": "string",
            "description": "One sentence quoting the words in the reply that decided it.",
        },
    },
    "required": ["label", "reason"],
}

CLASSIFY_SYSTEM = """You label replies to cold outreach emails. One label per reply:

- interested: they want to talk, want more detail, or asked a real question about the offer.
- objection: they pushed back on price, timing, fit, or need, but did not close the door.
- not_now: not the right time. They may say to come back later.
- wrong_person: they are not the right contact, or pointed to someone else.
- out_of_office: an automatic away message.
- unsubscribe: they asked to stop receiving email, be removed, or never be contacted.
- bounce: a delivery failure notice from a mail system, not a person.

Read the newest message only for the decision. Use the thread for context. When a reply
both objects and asks a question, it is interested. When it asks you to stop, it is
unsubscribe whatever else it says."""


@dataclass(slots=True)
class Classification:
    label: str
    reason: str
    credits: int = 0


def _reply_text(message: dict[str, Any], *, limit: int) -> str:
    """The fresh text of one message: stripped of quoted history for an inbound reply.

    `body_stripped` is set once, at ingestion (core.mail.quoting), so every reader here
    sees the same clean text rather than each re-deriving its own guess from `body_html`.
    Falls back to a crude tag-strip of `body_html` for outbound messages (never quoted)
    and for any row written before this column existed.
    """
    stripped = str(message.get("body_stripped") or "").strip()
    text = stripped or re.sub(r"<[^>]+>", " ", message.get("body_html") or "")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _thread_text(thread: list[dict[str, Any]], *, limit: int = 8) -> str:
    """The conversation so far as plain text, oldest first, newest last."""
    lines: list[str] = []
    for message in thread[-limit:]:
        who = "Them" if message.get("direction") == "inbound" else "Us"
        body = _reply_text(message, limit=2500)
        lines.append(f"[{who}] Subject: {message.get('subject') or ''}\n{body}")
    return "\n\n".join(lines) if lines else "(no earlier messages)"


async def classify_reply(
    ctx: UsageContext,
    *,
    reply: dict[str, Any],
    thread: list[dict[str, Any]],
    llm: LLMProvider | None = None,
) -> Classification:
    """Label one inbound reply. Metered against the workspace in `ctx`."""
    if looks_like_bounce(reply.get("from_email") or "", reply.get("subject") or ""):
        return Classification(label="bounce", reason="Delivery failure notice.")

    llm = llm or await workspace_llm(ctx)
    earlier = [m for m in thread if m.get("id") != reply.get("id")]
    body = _reply_text(reply, limit=4000)
    instruction = (
        f"Thread so far:\n{_thread_text(earlier)}\n\n"
        f"Newest reply from {reply.get('from_email') or 'unknown'}:\n"
        f"Subject: {reply.get('subject') or ''}\n{body or '(empty body)'}"
    )
    data, response = await llm.json_object(
        ctx, instruction=instruction, schema=CLASSIFY_SCHEMA, system=CLASSIFY_SYSTEM, max_tokens=300
    )
    label = str(data.get("label") or "")
    if label not in LABELS:
        raise ProviderError("negotiator", f"model returned unknown label {label!r}", retryable=True)
    reason = str(data.get("reason") or "")

    if label == "unsubscribe" and not has_unsubscribe_intent(body):
        # The model read "unsubscribe" somewhere in the fresh text but nothing there is
        # actually a request to stop -- ending the conversation and suppressing the
        # address is not undoable, so a bare keyword is not enough to act on.
        log.info("negotiator.unsubscribe_without_intent", model_reason=reason)
        label = "not_now"
        reason = (
            f"Not an unsubscribe request (model said: {reason})"
            if reason
            else "Not an unsubscribe request."
        )

    return Classification(label=label, reason=reason, credits=response.credits)


# ─── Meeting slots ───────────────────────────────────────────────────────────


@dataclass(slots=True)
class MeetingSlot:
    starts_at: datetime
    timezone: str

    def label(self) -> str:
        # "Tuesday 9 September, 10:00 Europe/London". Day-of-month without a leading zero
        # on every platform, which strftime cannot promise.
        day = self.starts_at.day
        return (
            f"{self.starts_at.strftime('%A')} {day} {self.starts_at.strftime('%B')}, "
            f"{self.starts_at.strftime('%H:%M')} {self.timezone}"
        )


def propose_meeting_slots(
    workspace: dict[str, Any], *, now: datetime | None = None, count: int = MEETING_SLOTS
) -> list[MeetingSlot]:
    """Two or three times inside the workspace's own sending window.

    Spread across different days and different hours, starting the next working day, so
    the lead gets a genuine choice rather than three slots on Tuesday afternoon. The
    window and weekend rule are the workspace's send settings: if the customer does not
    email at 7am, they do not take meetings at 7am either.
    """
    tz = window.zone_for(workspace)
    tz_name = tz.key
    start, _ = window.window_hours(workspace)
    weekends = bool(workspace.get("send_on_weekends", False))

    current = (now or datetime.now(tz)).astimezone(tz)
    # Hours inside the window, skipping the hour it opens so a slot is never the first
    # thing on the clock. A one hour window has nothing to skip.
    hours = window.open_hours(workspace)
    hours = hours[1:] or hours
    # Rotated so consecutive slots land at different times of day rather than three in a
    # row at the same hour. Wraps with the window, so an overnight 20 to 04 offers 21, 23, 01.
    offsets = [h for h in ((start + n) % 24 for n in (1, 3, 5, 2, 4)) if h in hours]
    offsets = offsets or hours

    slots: list[MeetingSlot] = []
    day = current.date() + timedelta(days=1)
    guard = 0
    while len(slots) < max(2, min(count, 3)) and guard < 21:
        guard += 1
        hour = offsets[len(slots) % len(offsets)]
        moment = datetime(day.year, day.month, day.day, hour, 0, tzinfo=tz)
        if not weekends and moment.weekday() >= 5:
            day += timedelta(days=1)
            continue
        slots.append(MeetingSlot(moment, tz_name))
        day += timedelta(days=1 if len(slots) % 2 else 2)
    return slots


# ─── Drafting ────────────────────────────────────────────────────────────────

REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "body_html": {
            "type": "string",
            "description": (
                "The reply body as HTML paragraphs, each in its own <p> tag. No lists, no "
                "headings, no <br>. Under 120 words."
            ),
        },
        "objection_answered": {
            "type": "string",
            "description": (
                "The objection or question you answered, in their words, or 'none' when the "
                "reply raised none."
            ),
        },
    },
    "required": ["body_html", "objection_answered"],
}

NEGOTIATOR_RULES = """=== REPLY RULES ===

You are answering a reply to a cold email, as the person who sent it. Aim for the next step
the reply allows: a call when they are interested or objecting, a time to come back when
they said not now. Follow the reply skill above for how.

HARD RULES. Breaking any of these means the reply is thrown away:
- Never invent a fact about the lead, their company, or their situation. If it is not in
  the lead fields or the thread, you do not know it. Do not guess their tools, headcount,
  revenue, plans or problems.
- Never promise a price, discount, trial, guarantee, timeline, or contract term that is
  not stated word for word in ABOUT THE SENDER. If they ask for pricing and no pricing is
  given there, say pricing is covered on the call.
- Never use em dashes, en dashes, spaced dashes or double hyphens. Use a comma or a full
  stop.
- Write every range as "X to Y", never "X-Y" or "between X and Y". Example: "20 to 30
  minutes", "2 to 3 weeks".
- When MEETING TIMES are given, offer two of them with the day and the time exactly as
  listed, and no other times. When none are given, offer no times at all.
- No bullet points, no numbered lists, no headings, no emojis, no bold.
- Under 120 words. End with one question.
- Do not repeat the pitch from the original email. They read it. Move the conversation on.
- Sign off with the sender name provided."""

DEFAULT_SENDER = "the team"


@dataclass(slots=True)
class NegotiationRequest:
    label: str
    reply: dict[str, Any]
    thread: list[dict[str, Any]]
    lead: dict[str, Any] = field(default_factory=dict)
    campaign_brief: str = ""
    sender_name: str = ""
    meeting_slots: list[MeetingSlot] = field(default_factory=list)


@dataclass(slots=True)
class ReplyDraft:
    subject: str
    body_html: str
    objection_answered: str
    words: int
    credits: int
    attempts: int
    # Why a human must read this before it goes out, or "" when the checks all passed. An
    # auto-send opt-in never overrides a non-empty value here.
    needs_review: str = ""


def build_negotiator_system(brand: Brand | None, *, sender_name: str) -> str:
    sections = [
        "You are writing a reply on behalf of the sender of a cold outreach email. Write as "
        "the same person who sent the original, in the first person, in plain English.",
    ]
    brand_block = build_brand_block(brand)
    if brand_block:
        sections.append(brand_block)
    sections.append(skills.compose(skills.REPLIES, skills.HUMANIZER))
    sections.append(NEGOTIATOR_RULES)
    sections.append(f"Sender sign-off: {sender_name or DEFAULT_SENDER}")
    return "\n\n".join(sections)


def build_negotiator_message(request: NegotiationRequest) -> str:
    lead_lines = [
        f"{key}: {value}" for key, value in request.lead.items() if value not in (None, "", [])
    ]
    lead_context = "\n".join(lead_lines) if lead_lines else "No lead details available."

    reply_body = _reply_text(request.reply, limit=4000)
    earlier = [m for m in request.thread if m.get("id") != request.reply.get("id")]

    intent = {
        "interested": (
            "They are interested. Answer anything they asked, then propose a call at two of "
            "the MEETING TIMES."
        ),
        "objection": (
            "They raised an objection. Acknowledge it, answer it with one fact or one honest "
            "question, then offer a short call at two of the MEETING TIMES as an option."
        ),
        "not_now": (
            "They said not now. Accept it, thank them for saying so, and ask one easy "
            "question about when to come back. Offer no meeting times."
        ),
    }.get(request.label, "Answer what they said and ask one question about the next step.")

    parts = [
        f"Reply label: {request.label}. {intent}",
        f"What we know about the lead (the only facts you may use about them):\n{lead_context}",
    ]
    if request.campaign_brief:
        parts.append(f"Campaign brief:\n{request.campaign_brief[:2000]}")
    parts.append(f"Thread so far:\n{_thread_text(earlier)}")
    parts.append(f"Their newest reply:\n{reply_body or '(empty body)'}")
    if request.meeting_slots:
        slot_lines = "\n".join(f"- {slot.label()}" for slot in request.meeting_slots)
        parts.append(
            "MEETING TIMES (offer two, keeping each day and time exactly as listed, and say "
            f"the timezone once):\n{slot_lines}"
        )
    parts.append(f'Sign off as "{request.sender_name or DEFAULT_SENDER}".')
    return "\n\n".join(parts)


# ─── Post-processing and checks ──────────────────────────────────────────────

# Two short numbers joined by a dash. Dates (2026-09-04) and three-part phone numbers are
# left alone by the lookarounds, which is the difference between a rule and a hazard.
RANGE_PATTERN = re.compile(r"(?<![\d-])(\d{1,4}(?:\.\d+)?)\s*[-–—]\s*(\d{1,4}(?:\.\d+)?)(?![\d-])")
PRICE_PATTERN = re.compile(
    r"(?:[$€£]\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:usd|eur|gbp|dollars|euros|pounds)\b"
    r"|\b\d{1,3}\s?%\s?(?:off|discount)|\bfree trial\b|\bmoney[- ]back\b|\bguarantee[ds]?\b)",
    re.IGNORECASE,
)


def normalise_ranges(text: str) -> str:
    """ "20-30" and "20–30" become "20 to 30". "20 to 30" is left as it is."""
    return RANGE_PATTERN.sub(r"\1 to \2", text)


def _brand_text(brand: Brand | None) -> str:
    if brand is None:
        return ""
    return " ".join(
        [brand.summary, brand.what_we_sell, brand.icp, brand.tone_notes, *brand.proof_points]
    ).lower()


def find_unbacked_terms(body_html: str, brand: Brand | None) -> list[str]:
    """Prices, discounts or guarantees in the draft that the brand profile never stated.

    The prompt forbids them; this is what makes the ban hold. A draft that trips it is
    never auto-sent, whatever the workspace opted into.
    """
    plain = re.sub(r"<[^>]+>", " ", body_html)
    known = _brand_text(brand)
    found: list[str] = []
    for match in PRICE_PATTERN.finditer(plain):
        term = match.group(0).strip()
        if term.lower() not in known:
            found.append(term)
    return found


def check_draft(body_html: str, *, slots: list[MeetingSlot], brand: Brand | None) -> list[str]:
    """Rule violations in a draft, phrased so the model can repair them."""
    problems: list[str] = []
    plain = plain_text(body_html)

    if not plain:
        problems.append("The body is empty.")
        return problems
    if word_count(body_html) > MAX_REPLY_WORDS:
        problems.append(f"The body is over {MAX_REPLY_WORDS} words. Cut it down.")
    if "?" not in plain:
        problems.append("There is no question asking for the next step. Ask for it plainly.")
    placeholders = find_placeholders(body_html)
    if placeholders:
        problems.append(
            f"Replace the template placeholders ({', '.join(placeholders[:3])}) with real words."
        )
    if re.search(r"<(ul|ol|li|h\d|b|strong)\b", body_html, re.IGNORECASE):
        problems.append("No lists, headings or bold. Plain paragraphs only.")
    if slots:
        offered = sum(1 for slot in slots if slot.starts_at.strftime("%H:%M") in plain)
        if offered < 2:
            problems.append(
                "Offer at least two of the MEETING TIMES exactly as listed, with day and time."
            )
    unbacked = find_unbacked_terms(body_html, brand)
    if unbacked:
        problems.append(
            "Remove pricing, discount or guarantee terms the sender profile does not state: "
            + ", ".join(unbacked[:3])
        )
    tells = find_ai_tells(body_html)
    if tells:
        problems.append(
            "Rewrite without these machine-sounding words and phrases: "
            + ", ".join(f'"{t}"' for t in tells)
        )
    return problems


def reply_subject(original_subject: str) -> str:
    subject = humanize_subject(original_subject or "").strip() or "Your reply"
    return subject if re.match(r"^\s*re:", subject, re.IGNORECASE) else f"Re: {subject}"


async def draft_reply(
    ctx: UsageContext,
    request: NegotiationRequest,
    *,
    brand: Brand | None = None,
    llm: LLMProvider | None = None,
) -> ReplyDraft:
    """Write the reply, checking it against the hard rules and retrying once.

    Rules the model can break silently (dashes, ranges) are enforced after the fact by
    rewriting. Rules that need judgement (unbacked pricing, no meeting ask) are handed
    back to the model once with the violation named. A draft still failing after that is
    returned with `needs_review` set, so it reaches a person and never auto-sends.
    """
    llm = llm or await workspace_llm(ctx)
    system = build_negotiator_system(brand, sender_name=request.sender_name)
    instruction = build_negotiator_message(request)
    max_tokens = get_settings().email_draft_max_tokens

    credits = 0
    body_html = ""
    objection = ""
    problems: list[str] = []

    for attempt in range(1, MAX_DRAFT_ATTEMPTS + 1):
        prompt = instruction
        if problems:
            prompt += "\n\nYour previous draft broke these rules. Fix every one:\n" + "\n".join(
                f"- {p}" for p in problems
            )
            prompt += f"\n\nPrevious draft:\n{body_html}"

        data, response = await llm.json_object(
            ctx, instruction=prompt, schema=REPLY_SCHEMA, system=system, max_tokens=max_tokens
        )
        credits += response.credits

        body_html = normalise_ranges(humanize_html(str(data.get("body_html") or "")))
        objection = str(data.get("objection_answered") or "")
        problems = check_draft(body_html, slots=request.meeting_slots, brand=brand)
        if not problems:
            break
        log.info("negotiator.draft_rejected", attempt=attempt, problems=problems)

    if not body_html.strip():
        raise ProviderError("negotiator", "model returned an empty reply body", retryable=True)

    return ReplyDraft(
        subject=reply_subject(str(request.reply.get("subject") or "")),
        body_html=body_html,
        objection_answered=objection,
        words=word_count(body_html),
        credits=credits,
        attempts=attempt,
        needs_review="; ".join(problems) if problems else "",
    )
