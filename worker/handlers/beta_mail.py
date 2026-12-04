"""The invite email.

`beta.invite` mints the code and queues this job in the same transaction; this is the only
place the code is put into words. One job per code, so re-inviting an address sends the
new code and never resends an old one. Unconfigured mail (no Brevo key) completes the job
with `sent: false` rather than failing it: retrying cannot help until someone sets the key,
and the console still shows the code for the operator to send by hand.
"""

from __future__ import annotations

from html import escape

import structlog

from core.config import get_settings
from core.mail.transactional import TransactionalEmail, default_mailer
from core.queue.queue import Job
from core.queue.worker import handler
from core.repositories.beta import INVITE_EMAIL_JOB

log = structlog.get_logger(__name__)


def signup_url(web_url: str, code: str) -> str:
    """The sign-up page with the code already filled in (Login reads `?code=`)."""
    return f"{web_url.rstrip('/')}/login?mode=signup&code={code}"


def build_invite_email(email: str, code: str, *, web_url: str, reply_to: str) -> TransactionalEmail:
    """Short, in the product's voice, and the code is the whole message.

    Plain HTML on purpose: an invite that arrives as a marketing template reads as a
    campaign, and this is a note from a person who read the request.
    """
    link = signup_url(web_url, code)
    body = f"""<p>You asked for access to Okom. Here it is.</p>
<p>Your invite code is <strong style="font-family: monospace">{escape(code)}</strong>.</p>
<p>Create your account and enter the code when it asks:
<a href="{escape(link)}">{escape(link)}</a></p>
<p>One code, one account. The workspace starts with 1,000 credits and no card.</p>
<p>Reply to this email if anything gets in the way.</p>
<p>Okom, by Koso</p>"""
    return TransactionalEmail(
        to_email=email,
        subject="Your Okom invite code",
        body_html=body,
        reply_to=reply_to,
    )


@handler(INVITE_EMAIL_JOB)
async def send_invite_email(job: Job) -> dict[str, object]:
    email = str(job.payload.get("email", "")).strip()
    code = str(job.payload.get("code", "")).strip()
    if not email or not code:
        # A payload this job cannot act on is a bug upstream, not something to retry.
        log.error("beta.invite_email_bad_payload", job_id=job.id, payload=job.payload)
        return {"sent": False, "reason": "bad_payload"}

    settings = get_settings()
    mailer = default_mailer()
    message = build_invite_email(
        email, code, web_url=settings.web_url, reply_to=settings.mail_from_email
    )
    message_id = await mailer.send(message)
    if message_id is None:
        log.warning("beta.invite_email_skipped", email=email, reason="mail unconfigured")
        return {"sent": False, "reason": "unconfigured"}
    log.info("beta.invite_email_sent", email=email, message_id=message_id)
    return {"sent": True, "message_id": message_id}
