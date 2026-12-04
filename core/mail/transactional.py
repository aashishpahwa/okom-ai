"""Transactional mail: the product writing to a person, not a campaign writing to a lead.

Sequence steps and reply drafts leave through the customer's own mailbox (`core.mail.smtp`),
because deliverability and reputation belong to them. Mail Okom itself sends, today only
the invite code, leaves through Brevo from our own address, so a customer's mailbox is
never used for our correspondence and the beta works before anyone has connected one.

Brevo's HTTP API rather than its SMTP relay: one POST, a JSON error we can read, and no
second credential type to store. `Mailer._request` is the one seam the tests stub.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from core.config import get_settings
from core.errors import ProviderError
from core.mail.smtp import html_to_plain

log = structlog.get_logger(__name__)

BREVO_SEND_URL = "https://api.brevo.com/v3/smtp/email"
TIMEOUT_SECONDS = 20


@dataclass(slots=True)
class TransactionalEmail:
    to_email: str
    subject: str
    body_html: str
    to_name: str = ""
    reply_to: str = ""


class Mailer:
    def __init__(self, api_key: str, from_email: str, from_name: str = "") -> None:
        self.api_key = api_key
        self.from_email = from_email
        self.from_name = from_name

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.from_email)

    async def send(self, email: TransactionalEmail) -> str | None:
        """Send one message. Returns Brevo's message id, or None when no key is set.

        Unconfigured is a state, not an error: the caller records that nothing went out
        rather than retrying a job that can never succeed until someone sets the key.
        """
        if not self.configured:
            log.warning("mail.transactional_unconfigured", to=email.to_email, subject=email.subject)
            return None

        sender: dict[str, str] = {"email": self.from_email}
        if self.from_name:
            sender["name"] = self.from_name
        recipient: dict[str, str] = {"email": email.to_email}
        if email.to_name:
            recipient["name"] = email.to_name
        payload: dict[str, Any] = {
            "sender": sender,
            "to": [recipient],
            "subject": email.subject,
            "htmlContent": email.body_html,
            "textContent": html_to_plain(email.body_html),
        }
        if email.reply_to:
            payload["replyTo"] = {"email": email.reply_to}

        data = await self._request(payload)
        message_id = str(data.get("messageId", ""))
        log.info("mail.transactional_sent", to=email.to_email, message_id=message_id)
        return message_id

    async def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"api-key": self.api_key, "accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(BREVO_SEND_URL, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError("brevo", f"unreachable: {exc}") from exc

        if response.status_code >= 400:
            # A rejected sender or a bad key will not fix itself on retry; everything else
            # (rate limit, upstream outage) may.
            detail = _error_detail(response)
            raise ProviderError(
                "brevo",
                f"refused the message ({response.status_code}): {detail}",
                retryable=response.status_code not in {400, 401, 403},
            )
        body: dict[str, Any] = response.json() if response.content else {}
        return body


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict):
        return str(body.get("message") or body.get("code") or body)[:200]
    return str(body)[:200]


def default_mailer() -> Mailer:
    settings = get_settings()
    return Mailer(settings.brevo_api_key, settings.mail_from_email, settings.mail_from_name)
