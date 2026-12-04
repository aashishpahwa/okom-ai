"""Read replies from the customer's mailbox over IMAP.

The same app-password SMTP credentials work for IMAP at Google and Microsoft, which is
why connecting a mailbox asks for one password and gets both directions. A mailbox
connected through Google OAuth instead authenticates with XOAUTH2 on the same access
token its sends use, so one authorisation still covers both directions.

Reads are by UID, never by the \\Seen flag: the customer keeps using their mail client,
and a reply they opened on their phone must still reach the negotiator. `BODY.PEEK[]` is
used for the same reason; nothing here changes a flag in their mailbox.
"""

from __future__ import annotations

import asyncio
import email
import html
import imaplib
import re
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email import policy
from email.utils import parseaddr

from core.errors import ProviderError
from core.mail import google_oauth

TIMEOUT_SECONDS = 30
MAX_PER_SYNC = 50
# On the very first read of a mailbox, only look this far back. Reading years of history
# would classify every old newsletter and spend credits on none of it.
FIRST_SYNC_DAYS = 7


@dataclass(slots=True)
class RawMessage:
    uid: int
    raw: bytes


@dataclass(slots=True)
class InboundEmail:
    message_id: str
    in_reply_to: str
    references: str
    from_email: str
    to_email: str
    subject: str
    body_html: str


def parse_message(raw: bytes) -> InboundEmail:
    """RFC 822 bytes to the fields the reply pipeline stores.

    HTML is preferred when the sender sent both, because that is what they wrote. Plain
    text is wrapped in paragraphs so the inbox and the negotiator see one shape. Nothing
    here is trusted: the frontend renders bodies as text, and the model sees text.
    """
    message = email.message_from_bytes(raw, policy=policy.default)

    body_html = ""
    try:
        part = message.get_body(preferencelist=("html", "plain"))
    except Exception:  # noqa: BLE001 - malformed MIME is still a message worth keeping
        part = None
    if part is not None:
        try:
            content = str(part.get_content())
        except Exception:  # noqa: BLE001
            content = ""
        if part.get_content_type() == "text/html":
            body_html = content
        else:
            body_html = "".join(
                f"<p>{html.escape(paragraph.strip())}</p>"
                for paragraph in re.split(r"\n\s*\n", content)
                if paragraph.strip()
            )

    return InboundEmail(
        message_id=str(message.get("Message-ID") or "").strip(),
        in_reply_to=str(message.get("In-Reply-To") or "").strip(),
        references=" ".join(str(message.get("References") or "").split()),
        from_email=parseaddr(str(message.get("From") or ""))[1].strip().lower(),
        to_email=parseaddr(str(message.get("To") or ""))[1].strip().lower(),
        subject=str(message.get("Subject") or "").strip(),
        body_html=body_html,
    )


def _fetch_blocking(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    access_token: str,
    after_uid: int,
    limit: int,
) -> list[RawMessage]:
    context = ssl.create_default_context()
    with imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=TIMEOUT_SECONDS) as client:
        if access_token:
            # imaplib base64-encodes whatever the authobject returns, so it gets the raw
            # SASL string as bytes. The format lives in core.mail.google_oauth.
            client.authenticate(
                "XOAUTH2",
                lambda _: google_oauth.xoauth2(username, access_token).encode(),
            )
        else:
            client.login(username, password)
        client.select("INBOX", readonly=True)

        if after_uid > 0:
            criteria = f"UID {after_uid + 1}:*"
        else:
            since = (datetime.now(UTC) - timedelta(days=FIRST_SYNC_DAYS)).strftime("%d-%b-%Y")
            criteria = f"SINCE {since}"
        status, data = client.uid("search", criteria)
        if status != "OK" or not data or not data[0]:
            return []

        # "N:*" returns the newest message even when its UID is below N, so filter.
        uids = sorted(int(u) for u in data[0].split() if int(u) > after_uid)[-limit:]
        out: list[RawMessage] = []
        for uid in uids:
            status, parts = client.uid("fetch", str(uid), "(BODY.PEEK[])")
            if status != "OK" or not parts:
                continue
            for part in parts:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                    out.append(RawMessage(uid=uid, raw=part[1]))
                    break
        return out


async def fetch_new(
    credentials: dict, *, after_uid: int, limit: int = MAX_PER_SYNC
) -> list[RawMessage]:
    """Messages with a UID above `after_uid`, oldest first. Raises ProviderError."""
    try:
        return await asyncio.to_thread(
            _fetch_blocking,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password", ""),
            access_token=str(credentials.get("access_token") or ""),
            after_uid=after_uid,
            limit=limit,
        )
    except imaplib.IMAP4.error as exc:
        text = str(exc)
        if "AUTHENTICATIONFAILED" in text.upper() or "LOGIN" in text.upper():
            raise ProviderError(
                "imap",
                (
                    "Google refused the stored authorisation when reading replies. "
                    "Reconnect the mailbox to authorise it again."
                )
                if credentials.get("access_token")
                else (
                    "The mail server rejected the mailbox password for reading replies. "
                    "Reconnect the mailbox with an app password that allows IMAP."
                ),
                retryable=False,
            ) from exc
        raise ProviderError("imap", f"read failed: {text}", retryable=True) from exc
    except (OSError, ssl.SSLError) as exc:
        raise ProviderError("imap", f"could not reach the server: {exc}", retryable=True) from exc
