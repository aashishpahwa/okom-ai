"""The invite email, with Brevo stubbed at the one HTTP seam. No database, no key."""

from __future__ import annotations

from typing import Any

import pytest

from core.errors import ProviderError
from core.mail.transactional import Mailer, TransactionalEmail
from worker.handlers.beta_mail import build_invite_email, signup_url


def _capture(monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def fake_request(self: Mailer, payload: dict[str, Any]) -> dict[str, Any]:
        sent.append(payload)
        return reply

    monkeypatch.setattr(Mailer, "_request", fake_request)
    return sent


async def test_send_speaks_brevo(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _capture(monkeypatch, {"messageId": "<abc@brevo>"})
    mailer = Mailer("key", "hello@okom.test", "Okom")

    message_id = await mailer.send(
        TransactionalEmail(
            to_email="sam@acme.test",
            subject="Hi",
            body_html="<p>Line one</p><p>Line two</p>",
            reply_to="hello@okom.test",
        )
    )

    assert message_id == "<abc@brevo>"
    [payload] = sent
    assert payload["sender"] == {"email": "hello@okom.test", "name": "Okom"}
    assert payload["to"] == [{"email": "sam@acme.test"}]
    assert payload["replyTo"] == {"email": "hello@okom.test"}
    # A text alternative always rides along: HTML-only mail scores worse with filters.
    assert payload["textContent"] == "Line one\n\nLine two"


async def test_no_key_means_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _capture(monkeypatch, {"messageId": "never"})
    mailer = Mailer("", "hello@okom.test")

    assert not mailer.configured
    result = await mailer.send(TransactionalEmail("sam@acme.test", "Hi", "<p>x</p>"))

    assert result is None
    assert sent == []


async def test_a_refusal_is_a_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(self: Mailer, payload: dict[str, Any]) -> dict[str, Any]:
        raise ProviderError("brevo", "refused the message (401): Key not found", retryable=False)

    monkeypatch.setattr(Mailer, "_request", refuse)
    with pytest.raises(ProviderError) as info:
        await Mailer("bad", "hello@okom.test").send(
            TransactionalEmail("sam@acme.test", "Hi", "<p>x</p>")
        )
    assert info.value.retryable is False


def test_invite_email_carries_the_code_and_the_link() -> None:
    message = build_invite_email(
        "sam@acme.test",
        "OKOM-AAAA-BBBB-CCCC-DDDD",
        web_url="https://okom.ai/",
        reply_to="hello@okom.ai",
    )

    assert message.to_email == "sam@acme.test"
    assert message.reply_to == "hello@okom.ai"
    assert "OKOM-AAAA-BBBB-CCCC-DDDD" in message.body_html
    # The link lands on sign-up with the code already filled in (Login reads ?code=). It is
    # HTML, so the query string's ampersand arrives escaped.
    from html import escape

    link = signup_url("https://okom.ai/", "OKOM-AAAA-BBBB-CCCC-DDDD")
    assert f'href="{escape(link)}"' in message.body_html
    assert signup_url("https://okom.ai", "X") == "https://okom.ai/login?mode=signup&code=X"
    # Voice: no em dashes anywhere in what a person receives.
    assert "—" not in message.body_html and "—" not in message.subject
