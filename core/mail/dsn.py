"""Reading a bounce: which address failed, and whether the mailbox is gone for good.

A delivery status notification (RFC 3464) is the receiving system telling us, after the
fact, what a `RCPT TO` probe would have said: the mailbox exists or it does not. It is
the one answer a catch-all domain ever gives, so it is worth reading properly rather than
treating every bounce as the same event.

Not every bounce means the address is dead. A full mailbox (x.2.2), a policy refusal
(5.7.x, our message or our IP was the problem) and a transient failure (4.x.x) say
nothing about whether the person exists, and marking the address invalid on those would
throw away a real contact because of a bad day. Only `hard` bounces do that.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t]+")
_STATUS = re.compile(r"\b([245])\.(\d{1,3})\.(\d{1,3})\b")
_CODE = re.compile(r"\b([245]\d{2})\b")
_EMAIL = re.compile(r"[\w.+\-']+@[\w\-]+\.[\w.\-]+")
_FINAL = re.compile(
    r"(?:Final|Original)-Recipient:\s*(?:rfc822;)?\s*<?([^\s>]+@[^\s>]+)", re.IGNORECASE
)

# Phrases that mean "no such mailbox" when a server does not bother with a status code,
# or files it under a code that does not say so on its own.
_GONE = re.compile(
    r"user unknown|unknown user|no such user|does not exist|doesn't exist|"
    r"address not found|recipient not found|mailbox not found|mailbox unavailable|"
    r"invalid recipient|recipient address rejected|unknown recipient|no mailbox|"
    r"unrouteable address|not a valid mailbox|recipient rejected",
    re.IGNORECASE,
)

# Enhanced status codes whose class says the mailbox itself is the problem.
_HARD_STATUS = {
    (5, 1, 1),  # bad destination mailbox address
    (5, 1, 2),  # bad destination system address
    (5, 1, 3),  # bad destination mailbox address syntax
    (5, 1, 6),  # destination mailbox has moved, no forwarding address
    (5, 1, 10),  # recipient not found (Microsoft)
}


@dataclass(slots=True)
class Bounce:
    recipient: str
    # The enhanced status, "5.1.1", or "" when the notice carried none.
    status: str
    code: int
    # True when the receiving system said the mailbox does not exist.
    hard: bool
    reason: str

    @property
    def smtp_code(self) -> int:
        if self.code:
            return self.code
        return 550 if self.hard else 0


def parse_bounce(body: str, *, expected_recipient: str = "") -> Bounce | None:
    """Read a delivery failure out of a notice's text or HTML.

    Returns None when the text names no recipient at all, since an outcome without an
    address cannot be recorded against anything. `expected_recipient` is the address we
    wrote to; when the notice mentions it, that is the answer regardless of what other
    addresses (postmaster, the sender, an abuse contact) appear.
    """
    text = _WS.sub(" ", _TAG.sub(" ", body or ""))
    if not text.strip():
        return None

    recipient = ""
    wanted = expected_recipient.strip().lower()
    if wanted and wanted in text.lower():
        recipient = wanted
    if not recipient:
        named = _FINAL.search(text)
        if named:
            recipient = named.group(1).strip().lower()
    if not recipient:
        for candidate in _EMAIL.findall(text):
            lowered = candidate.lower().strip(".,;:")
            if lowered.startswith(("mailer-daemon@", "postmaster@")):
                continue
            recipient = lowered
            break
    if not recipient:
        # A bare server reply ("550 5.1.1 User unknown") names nobody; the caller does.
        recipient = wanted
    if not recipient:
        return None

    status = ""
    status_tuple: tuple[int, int, int] | None = None
    for match in _STATUS.finditer(text):
        klass, subject, detail = (int(match.group(i)) for i in (1, 2, 3))
        # The first 5.x.x wins over a 2.x.x that a multi-recipient notice may also carry.
        if status_tuple is None or (klass == 5 and status_tuple[0] != 5):
            status_tuple = (klass, subject, detail)
            status = f"{klass}.{subject}.{detail}"
            if klass == 5:
                break

    code = 0
    code_match = _CODE.search(text)
    if code_match:
        code = int(code_match.group(1))

    gone = bool(_GONE.search(text))
    if status_tuple is not None:
        klass, subject, _ = status_tuple
        if status_tuple in _HARD_STATUS:
            return Bounce(recipient, status, code, True, "mailbox_does_not_exist")
        if klass == 5 and subject == 7:
            return Bounce(recipient, status, code, False, "policy_rejection")
        if klass == 4:
            return Bounce(recipient, status, code, False, "transient_failure")
        if subject == 2:
            return Bounce(recipient, status, code, False, "mailbox_full_or_disabled")
        # A 5.x.x we do not list: trust the wording, and default to not dead.
        if klass == 5 and gone:
            return Bounce(recipient, status, code, True, "mailbox_does_not_exist")
        return Bounce(recipient, status, code, False, "delivery_failed")

    if gone and (code == 0 or code >= 500):
        return Bounce(recipient, status, code, True, "mailbox_does_not_exist")
    return Bounce(recipient, status, code, False, "delivery_failed")


__all__ = ["Bounce", "parse_bounce"]
