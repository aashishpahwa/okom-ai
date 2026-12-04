"""SMTP sending and MIME assembly.

Two ways in, one code path. A mailbox authenticates either with an app password or, when
the customer has registered their own Google OAuth client, with an XOAUTH2 access token.
`credentials["access_token"]` decides which; everything after the login handshake, from
MIME assembly to threading to the daily cap, is identical.

App passwords came first deliberately, and they stay: Gmail OAuth needs the restricted
`https://mail.google.com/` scope, which obliges the app owner to pass a CASA security
assessment, and some Workspace admins block third-party OAuth outright.
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import structlog

from core.errors import ProviderError, RecipientRefused
from core.mail import google_oauth

log = structlog.get_logger(__name__)

TIMEOUT_SECONDS = 30


@dataclass(slots=True)
class OutgoingEmail:
    to_email: str
    subject: str
    body_html: str
    from_email: str
    from_name: str = ""
    reply_to: str = ""
    # Threading, so a follow-up appears under the original rather than as new mail.
    in_reply_to: str = ""
    references: str = ""


@dataclass(slots=True)
class SendResult:
    message_id: str
    accepted: bool


def html_to_plain(html: str) -> str:
    """The text that actually goes on the wire.

    Drafts are stored as HTML paragraphs because the app previews them that way, but every
    email Okom sends is text only (see `build_message`). A link's visible words survive;
    the markup, and any URL that lived only in an href, does not.
    """
    import re

    text = re.sub(r"<br\s*/?>", "\n", html, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(?:div|li|h\d)\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
    text = text.replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'")
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(lines).strip()


def build_message(email: OutgoingEmail, domain: str = "") -> EmailMessage:
    """One text/plain part, and nothing else.

    Every email is written for one person, so it goes out the way a person's mail does:
    plain text, no HTML alternative, no tracking, no unsubscribe link or List-Unsubscribe
    header. Those belong on bulk mail, and carrying them is what makes a one-to-one note
    read as a campaign to both the recipient and their spam filter. Someone who wants no
    more mail says so in a reply; the negotiator reads that and suppresses the address.
    """
    message = EmailMessage()
    message["Subject"] = email.subject
    message["From"] = (
        formataddr((email.from_name, email.from_email)) if email.from_name else email.from_email
    )
    message["To"] = email.to_email
    if email.reply_to:
        message["Reply-To"] = email.reply_to

    message["Message-ID"] = make_msgid(domain=domain or email.from_email.split("@")[-1])

    if email.in_reply_to:
        message["In-Reply-To"] = email.in_reply_to
        message["References"] = email.references or email.in_reply_to

    message.set_content(html_to_plain(email.body_html))
    return message


def auth_failure_message(host: str, *, oauth: bool = False) -> str:
    """Why a login was refused, in terms the person connecting can act on.

    Every provider answers a bad app password, a missing one and an administratively
    disabled one with the same bare 535, so the cause cannot be detected here. Naming the
    three things that actually cause it beats one generic sentence: the common case is not
    a typo, it is 2-Step Verification never having been turned on, which leaves the app
    password page empty and looks like a fault in this product rather than a missing step.
    """
    if oauth:
        return (
            "Google refused the stored authorisation for this mailbox. The consent was "
            "revoked, the OAuth client was deleted or its secret rotated in Google Cloud, "
            "or IMAP and SMTP access is switched off for the account. Reconnect the "
            "mailbox to authorise it again."
        )
    hostname = host.lower()
    if "gmail" in hostname or "google" in hostname:
        return (
            "Google rejected that password. Three things cause this: the account has no "
            "2-Step Verification, so no app password exists yet and the app passwords page "
            "shows nothing; the 16 characters were mistyped; or a Workspace admin has "
            "turned app passwords off for the organisation. Create one at "
            "https://myaccount.google.com/apppasswords"
        )
    if "office365" in hostname or "outlook" in hostname:
        return (
            "Microsoft rejected that password. Three things cause this: the account has no "
            "two-step verification, so no app password can be created; the password was "
            "mistyped; or authenticated SMTP is off for this mailbox, which an admin turns "
            "on per user in the Microsoft 365 admin centre."
        )
    return (
        "The server rejected those credentials. Most providers need an app password "
        "generated for this purpose rather than the account password."
    )


def _authenticate(server: smtplib.SMTP, *, username: str, password: str, access_token: str) -> None:
    """Log in with an OAuth access token when there is one, otherwise an app password.

    smtplib base64-encodes whatever the authobject returns, so it is handed the raw SASL
    string; core.mail.google_oauth owns that format for both SMTP and IMAP.
    """
    if access_token:
        server.auth(
            "XOAUTH2",
            lambda challenge=None: google_oauth.xoauth2(username, access_token),
            initial_response_ok=True,
        )
        return
    server.login(username, password)


def _send_blocking(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    access_token: str,
    message: EmailMessage,
) -> None:
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context) as server:
            _authenticate(server, username=username, password=password, access_token=access_token)
            server.send_message(message)
        return

    with smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS) as server:
        server.ehlo()
        if use_tls:
            server.starttls(context=context)
            server.ehlo()
        _authenticate(server, username=username, password=password, access_token=access_token)
        server.send_message(message)


async def send(credentials: dict, email: OutgoingEmail) -> SendResult:
    """Send one email. Raises ProviderError with a retryable flag the worker can act on."""
    message = build_message(email)

    try:
        # smtplib is blocking; a thread keeps one slow SMTP server from stalling the loop.
        await asyncio.to_thread(
            _send_blocking,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password", ""),
            use_tls=bool(credentials.get("use_tls", True)),
            access_token=str(credentials.get("access_token") or ""),
            message=message,
        )
    except smtplib.SMTPAuthenticationError as exc:
        # Wrong credentials will not fix themselves; the mailbox needs reconnecting. This
        # message is what the mailbox card shows, so it has to say what to go and do.
        raise ProviderError(
            "smtp",
            auth_failure_message(
                str(credentials["host"]), oauth=bool(credentials.get("access_token"))
            ),
            retryable=False,
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        refused = {
            str(addr): (
                int(code),
                msg.decode("utf-8", "replace") if isinstance(msg, bytes) else str(msg),
            )
            for addr, (code, msg) in exc.recipients.items()
        }
        raise RecipientRefused(refused) from exc
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        raise ProviderError("smtp", f"send failed: {exc}", retryable=True) from exc

    return SendResult(message_id=message["Message-ID"], accepted=True)


async def verify_credentials(credentials: dict) -> None:
    """Log in and disconnect, so a mailbox is proven before a campaign depends on it."""

    def check() -> None:
        context = ssl.create_default_context()
        host, port = credentials["host"], int(credentials["port"])
        login = {
            "username": credentials["username"],
            "password": credentials.get("password", ""),
            "access_token": str(credentials.get("access_token") or ""),
        }
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context) as server:
                _authenticate(server, **login)
            return
        with smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS) as server:
            server.ehlo()
            if credentials.get("use_tls", True):
                server.starttls(context=context)
                server.ehlo()
            _authenticate(server, **login)

    try:
        await asyncio.to_thread(check)
    except smtplib.SMTPAuthenticationError as exc:
        raise ProviderError(
            "smtp",
            auth_failure_message(
                str(credentials["host"]), oauth=bool(credentials.get("access_token"))
            ),
            retryable=False,
        ) from exc
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        raise ProviderError("smtp", f"could not reach the server: {exc}", retryable=False) from exc
