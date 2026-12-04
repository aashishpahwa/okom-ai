"""Prompt composition, the brand toggle, the writing skills and the draft checks.

No database or LLM needed: these assert what goes *into* the model, which is where the
brand switch either works or silently does nothing, and what a draft is sent back for,
which is where "every subject is the same" either gets caught or ships.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from core.agents import skills
from core.agents.copy_checks import AI_PHRASES, AI_WORDS, find_ai_tells, find_placeholders
from core.agents.email_writer import (
    Brand,
    DraftRequest,
    build_brand_block,
    build_system_prompt,
    build_user_message,
    check_email,
    draft_email,
    first_name_of,
    recipient_fields,
    subject_problems,
)
from core.agents.prompts import EMAIL_RULES, humanize_html, humanize_subject, word_count
from core.errors import ProviderError
from core.providers.base import UsageContext
from core.providers.llm import LLMResponse

ACME = Brand(
    company_name="Acme Analytics",
    summary="Acme sells a product analytics tool for B2B SaaS teams.",
    what_we_sell="Self-serve product analytics with session replay.",
    icp="Heads of Product at Series A to C B2B SaaS companies.",
    tone_notes="Plain and technical. No hype.",
    proof_points=["Used by 400 SaaS teams", "SOC 2 Type II certified"],
)

FIRST_EMAIL_SKILL = "Skill: the first cold email"

# The real campaign that prompted this: the architect wrote a template, the writer filled it.
TEMPLATE_HINT = "A useful AI resource for {{domain}}"

CLEAN_BODY = (
    "<p>Hi Dana,</p>"
    "<p>Your post on cutting churn made me wonder how Acme handles the first week of "
    "onboarding.</p>"
    "<p>We help product teams see where new accounts stall. Worth a look?</p>"
    "<p>Sam</p>"
)


# ─── The brand layer ─────────────────────────────────────────────────────────


def test_brand_block_includes_positioning_and_proof() -> None:
    block = build_brand_block(ACME)

    assert "Acme Analytics" in block
    assert "product analytics tool for B2B SaaS teams" in block
    assert "Heads of Product" in block
    assert "Used by 400 SaaS teams" in block
    assert "SOC 2 Type II certified" in block


def test_toggle_off_removes_brand_entirely() -> None:
    """The Settings switch. Off must mean genuinely absent, not merely de-emphasised."""
    off = replace(ACME, use_in_emails=False)

    assert build_brand_block(off) == ""

    prompt = build_system_prompt(off, sender_name="Sam")
    assert "Acme Analytics" not in prompt
    assert "400 SaaS teams" not in prompt
    # The writing skills are unaffected by the toggle.
    assert FIRST_EMAIL_SKILL in prompt


def test_toggle_on_and_off_produce_different_prompts() -> None:
    on = build_system_prompt(ACME, sender_name="Sam")
    off = build_system_prompt(replace(ACME, use_in_emails=False), sender_name="Sam")
    assert on != off
    assert len(on) > len(off)


def test_no_brand_at_all_is_handled() -> None:
    """A workspace that skipped onboarding must still be able to send."""
    assert build_brand_block(None) == ""
    prompt = build_system_prompt(None, sender_name="Sam")
    assert FIRST_EMAIL_SKILL in prompt
    assert "Sender sign-off: Sam" in prompt


def test_empty_brand_row_contributes_nothing() -> None:
    """A brand row exists but research failed and nothing was filled in."""
    assert build_brand_block(Brand()) == ""


def test_brand_from_row_reads_the_toggle() -> None:
    brand = Brand.from_row(
        {"company_name": "Koso", "summary": "s", "use_in_emails": False, "proof_points": ["x"]}
    )
    assert brand is not None
    assert brand.use_in_emails is False
    assert brand.proof_points == ["x"]
    assert Brand.from_row(None) is None


def test_system_prompt_layers_in_order() -> None:
    prompt = build_system_prompt(ACME, sender_name="Sam", custom_prompt="Be extremely brief.")

    assert prompt.index("Be extremely brief.") < prompt.index("ABOUT THE SENDER")
    assert prompt.index("ABOUT THE SENDER") < prompt.index(FIRST_EMAIL_SKILL)
    assert prompt.endswith("Sender sign-off: Sam")


# ─── The skills ──────────────────────────────────────────────────────────────


def test_writer_prompt_carries_every_writing_skill() -> None:
    prompt = build_system_prompt(None, sender_name="Sam")
    for name in (skills.COLD_EMAIL, skills.SUBJECT_LINES, skills.FOLLOW_UPS, skills.HUMANIZER):
        assert skills.load(name) in prompt, f"{name} is not in the writer's prompt"
    assert EMAIL_RULES in prompt


@pytest.mark.parametrize("name", skills.ALL)
def test_skills_follow_their_own_rules(name: str) -> None:
    """A prompt with dashes in it gets dashes back: the model writes the way it is written to."""
    text = skills.load(name)
    assert text.startswith("# Skill: ")
    for dash in ("—", "–", " -- "):
        assert dash not in text, f"{name} contains {dash!r}"
    assert "“" not in text and "”" not in text


def test_every_checked_word_is_named_in_the_humanizer_skill() -> None:
    """The model is told about every word a draft can be sent back for."""
    # Markdown wraps lines, so a phrase may break across two of them.
    skill = " ".join(skills.load(skills.HUMANIZER).lower().split())
    missing = [term for term in (*AI_WORDS, *AI_PHRASES) if term not in skill]
    assert missing == [], f"checked but never taught: {missing}"


# ─── What the writer is told about the recipient ─────────────────────────────


def test_user_message_carries_agent_defined_lead_fields() -> None:
    """Lead columns are invented per campaign, so the writer must pass through whatever exists."""
    message = build_user_message(
        DraftRequest(
            step_number=1,
            total_steps=3,
            step_label="Initial outreach",
            sender_name="Sam",
            lead={
                "name": "Dana Reed",
                "domain": "example.com",
                "recent_post": "How we cut churn 30%",
                "dr": 62,
                "empty_field": "",
            },
        )
    )

    assert "Dana Reed" in message
    assert "recent_post: How we cut churn 30%" in message
    assert "dr: 62" in message
    assert "empty_field" not in message, "blank fields are noise in the prompt"
    assert "Hi Dana," in message
    assert "50 to 125 words" in message


def test_bookkeeping_and_page_dumps_are_kept_out_of_the_prompt() -> None:
    """A real lead carried 4,000 characters of site navigation in page_text and snippet,
    and every field about how its address was found. None of it is worth writing from."""
    lead = {
        "domain": "datacamp.com",
        "site_focus": "Educational platform for data and AI.",
        "page_text": "Skip to main content Solutions Roles Marketing " * 200,
        "snippet": "Company Learn For Business Plans " * 50,
        "url": "https://www.datacamp.com/blog/best-ai-agents",
        "external_key": "datacamp.com",
        "email": "support@datacamp.com",
        "email_status": "unverified",
        "email_verification_reason": "accept_all",
        "contact_source": "Google Play listing",
        "fit_score": 84,
        "identity_evidence": "DataCamp is an online learning platform",
        "outreach_angle": "x " * 800,
        "topics": ["agents", "", "evaluation"],
    }
    fields = recipient_fields(lead)

    assert set(fields) == {"domain", "site_focus", "outreach_angle", "topics"}
    assert fields["topics"] == "agents; evaluation"
    assert len(fields["outreach_angle"]) <= 510
    assert fields["outreach_angle"].endswith(" ...")

    message = build_user_message(DraftRequest(lead=lead, sender_name="Sam"))
    assert "Skip to main content" not in message
    assert "unverified" not in message
    assert "support@datacamp.com" not in message


def test_greeting_reads_whichever_field_names_the_person() -> None:
    assert first_name_of({"contact_name": "dana reed"}) == "Dana"
    assert first_name_of({"full_name": "Dr. Priya Shah"}) == "Priya"
    assert first_name_of({"first_name": "Jean-Luc", "name": "Someone Else"}) == "Jean-Luc"
    # A name field holding the company, an address or nothing is not a person.
    assert first_name_of({"name": "Acme", "company": "Acme"}) == ""
    assert first_name_of({"contact_name": "info@acme.com"}) == ""
    assert first_name_of({"contact_name": ""}) == ""

    message = build_user_message(
        DraftRequest(lead={"contact_name": "dana reed", "company": "Acme"}, sender_name="Sam")
    )
    assert 'Greeting: "Hi Dana,"' in message


def test_no_known_name_never_asks_for_a_placeholder() -> None:
    """The old prompt said: open with "Hi {{first name}},". Some drafts did exactly that."""
    message = build_user_message(
        DraftRequest(lead={"company": "DataCamp", "domain": "datacamp.com"}, sender_name="Sam")
    )
    assert "{{" not in message
    assert '"Hi there,"' in message
    assert '"Hi DataCamp team,"' in message


def test_follow_ups_see_what_was_already_said() -> None:
    previous = [
        {
            "step": 1,
            "subject": "your churn post",
            "sent_at": "2026-08-01",
            "body": "Hi Dana, your post on churn made me wonder about onboarding.",
        }
    ]
    message = build_user_message(
        DraftRequest(step_number=2, total_steps=3, lead={}, previous_steps=previous)
    )
    assert "your post on churn made me wonder about onboarding" in message
    assert "Do not repeat" in message
    # The step's own guidance still applies alongside the history. It used to be replaced
    # by it, so in production no follow-up was ever told to be shorter or to change angle.
    assert "follow-up 1" in message
    assert "30 to 75 words" in message


def test_each_position_in_the_sequence_asks_for_something_different() -> None:
    def message_for(step: int, total: int = 4) -> str:
        return build_user_message(DraftRequest(step_number=step, total_steps=total, lead={}))

    assert "This is the first email." in message_for(1)
    assert "follow-up 1" in message_for(2)
    assert "change the angle entirely" in message_for(3)
    assert "easy out" in message_for(4)
    # A two-step sequence's second email is a follow-up, not a goodbye.
    assert "easy out" not in message_for(2, total=2)


def test_subject_direction_is_a_topic_and_sent_subjects_are_shown() -> None:
    request = DraftRequest(
        step_number=1,
        total_steps=3,
        lead={"domain": "datacamp.com"},
        subject_hint="their agents list",
        recent_subjects=["A useful AI resource for lindy.ai"],
        campaign_brief="Get Koso listed on best-AI-agency articles.",
    )
    message = build_user_message(request)
    assert "not words to copy or fill in): their agents list" in message
    assert "- A useful AI resource for lindy.ai" in message
    assert "Get Koso listed" in message

    # A template is a subject line to fill in, not a direction. Shown to the model, it
    # pulled every subject back towards its fixed words, so it is not shown at all.
    templated = build_user_message(replace(request, subject_hint=TEMPLATE_HINT))
    assert "Subject direction" not in templated
    assert "{{domain}}" not in templated

    follow_up = build_user_message(replace(request, step_number=2))
    assert "Subject direction" not in follow_up
    assert "lindy.ai" not in follow_up


# ─── The checks ──────────────────────────────────────────────────────────────


def test_a_subject_filled_in_from_a_template_is_caught() -> None:
    problems = subject_problems("A useful AI resource for datacamp.com", hint=TEMPLATE_HINT)
    assert any("copies the subject direction" in p for p in problems)


def test_a_subject_already_sent_with_the_name_swapped_is_caught() -> None:
    problems = subject_problems(
        "a useful ai resource for datacamp.com",
        recent=["the ops hire at Lindy", "A useful AI resource for lindy.ai"],
    )
    assert any("A useful AI resource for lindy.ai" in p for p in problems)


def test_a_subject_written_for_its_recipient_passes() -> None:
    assert (
        subject_problems(
            "your best ai agents list",
            hint=TEMPLATE_HINT,
            recent=["the ops hire at Lindy", "question about node6's comparison"],
        )
        == []
    )


@pytest.mark.parametrize(
    "subject",
    [
        "Quick question",
        "Partnership opportunity for DataCamp",
        "Re: your post",
        "Loved it!",
        "A very long subject line that goes on and on about everything",
    ],
)
def test_cold_email_subjects_are_caught(subject: str) -> None:
    assert subject_problems(subject) != []


def test_clean_draft_passes_every_check() -> None:
    request = DraftRequest(step_number=1, total_steps=3, subject_hint=TEMPLATE_HINT)
    assert check_email("your churn post", CLEAN_BODY, request) == []


def test_check_names_each_problem() -> None:
    body = (
        "<p>Hi {{first_name}},</p><p>I came across your site; we leverage AI to streamline "
        "outreach. See https://koso.ai for more!!</p><p>Sam</p>"
    )
    problems = " ".join(check_email("{{company}} idea", body, DraftRequest(step_number=1)))
    assert "{{first_name}}" in problems
    assert "{{company}}" in problems
    assert '"leverage"' in problems and '"streamline"' in problems
    assert '"i came across"' in problems
    assert "link" in problems
    assert "semicolon" in problems
    assert "exclamation" in problems


async def test_a_missing_greeting_is_written_in_not_sent_back() -> None:
    """Told to greet "the team by name", half the real drafts dropped the greeting, and
    one kept dropping it through the repair. One right answer, so code writes it in."""
    body = "<p>Your post on churn made me think of onboarding.</p><p>Worth a look?</p><p>Sam</p>"
    draft, llm = await _draft(
        [{"subject": "your churn post", "body_html": body}], lead={"contact_name": "Dana Reed"}
    )
    assert draft.body_html.startswith("<p>Hi Dana,</p><p>Your post")
    assert len(llm.prompts) == 1

    teamed, _ = await _draft(
        [{"subject": "your churn post", "body_html": body}], lead={"company": "DataCamp"}
    )
    assert teamed.body_html.startswith("<p>Hi DataCamp team,</p>")


def test_wording_lifted_from_the_instructions_is_caught() -> None:
    """Step prompts are written to brief the writer. Real drafts quoted them to the
    recipient: "an editorially appropriate mention", an anchor-text instruction."""
    request = DraftRequest(
        step_prompt=(
            "Propose adding Koso as an editorially appropriate resource in an existing article."
        ),
        campaign_brief="Get Koso listed on best AI agency roundups.",
    )
    body = (
        "<p>Hi there,</p><p>Would you consider adding Koso as an editorially appropriate "
        "resource in your agents list?</p><p>Aashish</p>"
    )
    problems = " ".join(check_email("your agents list", body, request))
    assert '"adding koso as an editorially appropriate resource in"' in problems

    # A title or a name the email shares with its instructions is under the threshold.
    fine = "<p>Hi there,</p><p>Your best AI agency roundup caught my eye. Open to it?</p>"
    assert check_email("your roundup", fine, request) == []


def test_word_limit_follows_the_position_in_the_sequence() -> None:
    body = "<p>" + "word " * 100 + "</p>"
    assert not any("words" in p for p in check_email("x", body, DraftRequest(step_number=1)))
    follow_up = DraftRequest(step_number=2, total_steps=3)
    assert any("Cut it to 75" in p for p in check_email("x", body, follow_up))


def test_ai_tells_are_whole_words_not_fragments() -> None:
    assert find_ai_tells("<p>Our robust tooling</p>") == ["robust"]
    # "Leverage" as part of another word, and names that contain a tell, are not tells.
    assert find_ai_tells("<p>Ask the Realmsoft team about unlocked doors.</p>") == []
    assert find_ai_tells("<p>I'm reaching out</p>") == ["i'm reaching out"]
    assert find_ai_tells("<p>I’m reaching out</p>") == ["i'm reaching out"], "curly apostrophe"


def test_placeholders_in_every_spelling_are_found() -> None:
    assert find_placeholders("Hi {{first name}}") == ["{{first name}}"]
    assert find_placeholders("Hi [First Name], about [Company]") == ["[First Name]", "[Company]"]
    assert find_placeholders("Hi {first_name}") == ["{first_name}"]
    assert find_placeholders("Hi Dana, about [the report]") == []


def test_humanizer_strips_ai_tells() -> None:
    """Models emit em dashes and curly quotes regardless of the prompt ban."""
    dirty = "<p>Hi Dana — I loved your post.</p><br><p>“Really” good stuff</p>"
    clean = humanize_html(dirty)

    assert "—" not in clean
    assert "“" not in clean and "”" not in clean
    assert "<br>" not in clean
    assert '"Really"' in clean


def test_humanize_subject_strips_dashes() -> None:
    assert "—" not in humanize_subject("Quick question — about your blog")


def test_word_count_ignores_markup() -> None:
    assert word_count("<p>one two three</p><p>four</p>") == 4


# ─── The bounded drafting loop ───────────────────────────────────────────────


class ScriptedLLM:
    """Returns canned structured outputs in order, recording each prompt."""

    def __init__(self, outputs: list[dict[str, Any]]) -> None:
        self.outputs = list(outputs)
        self.prompts: list[str] = []
        self.max_tokens = 0

    async def json_object(self, _ctx: Any, **kwargs: Any) -> tuple[dict[str, Any], LLMResponse]:
        self.prompts.append(kwargs["instruction"])
        self.max_tokens = kwargs["max_tokens"]
        return self.outputs.pop(0), LLMResponse(text="", input_tokens=1, output_tokens=1, credits=2)


async def _draft(outputs: list[dict[str, Any]], **request: Any) -> tuple[Any, ScriptedLLM]:
    llm = ScriptedLLM(outputs)
    draft = await draft_email(
        UsageContext(workspace_id="ws"),
        DraftRequest(step_number=1, total_steps=3, sender_name="Sam", **request),
        llm=llm,  # type: ignore[arg-type]
    )
    return draft, llm


async def test_draft_uses_configured_token_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.agents import email_writer

    monkeypatch.setattr(
        email_writer,
        "get_settings",
        lambda: type("Settings", (), {"email_draft_max_tokens": 5000})(),
    )
    draft, llm = await _draft([{"subject": "Hello", "body_html": "<p>Hello there.</p>"}])

    assert llm.max_tokens == 5000
    assert draft.attempts == 1


async def test_a_template_subject_goes_back_once_with_the_problem_named() -> None:
    draft, llm = await _draft(
        [
            {
                "hook": "none",
                "subject": "A useful AI resource for datacamp.com",
                "body_html": CLEAN_BODY,
            },
            {"hook": "agents list", "subject": "your best ai agents list", "body_html": CLEAN_BODY},
        ],
        lead={"domain": "datacamp.com"},
        subject_hint=TEMPLATE_HINT,
    )

    assert draft.subject == "your best ai agents list"
    assert draft.hook == "agents list"
    assert draft.attempts == 2
    assert draft.credits == 4
    assert draft.problems == []
    assert "copies the subject direction" in llm.prompts[1]
    assert "A useful AI resource for datacamp.com" in llm.prompts[1], "the retry sees the draft"


async def test_a_clean_first_draft_costs_one_call() -> None:
    draft, llm = await _draft(
        [{"hook": "churn post", "subject": "your churn post", "body_html": CLEAN_BODY}]
    )
    assert draft.attempts == 1
    assert len(llm.prompts) == 1


async def test_a_placeholder_that_survives_the_repair_is_never_sent() -> None:
    bad = {"subject": "your post", "body_html": "<p>Hi Dana,</p><p>About {{recent_post}}?</p>"}
    with pytest.raises(ProviderError) as raised:
        await _draft([bad, bad])
    assert raised.value.retryable is False
    assert "{{recent_post}}" in str(raised.value)


async def test_a_greeting_placeholder_is_filled_rather_than_refused() -> None:
    bad = {"subject": "your post", "body_html": "<p>Hi {{first name}},</p><p>Worth a look?</p>"}
    draft, llm = await _draft([bad, bad])
    assert draft.body_html.startswith("<p>Hi there,</p>")
    assert len(llm.prompts) == 2, "bounded: never a third attempt"


async def test_softer_problems_still_send_with_the_problems_kept() -> None:
    """A slightly machine-sounding email is still an email. A held one reaches nobody."""
    meh = {
        "subject": "your post",
        "body_html": "<p>Hi Dana,</p><p>We leverage data. Open to it?</p>",
    }
    draft, _ = await _draft([meh, meh])
    assert draft.attempts == 2
    assert any('"leverage"' in p for p in draft.problems)
