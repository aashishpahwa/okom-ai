"""Strip quoted history and signatures from an inbound reply.

Gmail's default "Reply" wraps the entire quoted original message, footer and all, right
back into the body of the new reply. Nothing separates it from the sender's own words for
a plain-text reader: it is one HTML blob. Feed that blob whole to the classifier and the
model reads whatever the quoted original said too -- including our own outreach email's
compliance footer, which routinely contains the literal word "Unsubscribe". That alone
was enough to get every Gmail reply mislabeled, whatever the sender actually wrote.

The fix is to never let the classifier, the escalation check or the negotiator see
anything but the newest text: strip the quoted history and signature out at ingestion,
once, and store the result alongside the raw body.

No third-party reply-parsing library is used here. Two maintained-looking candidates
were checked and both fail on inspection:

- `talon` (Mailgun): the GitHub repo is active, but the PyPI package has not been
  published since 1.4.4 in August 2017 -- nine years of unreleased fixes, and even current
  `master` has no dedicated handling for Outlook's `divRplyFwdMsg`, which this bug report
  names explicitly.
- `email-reply-parser` (Zapier): last published in October 2020, and plain-text only, so
  it would not touch the HTML case that caused the bug in the first place.

The four patterns this module targets (gmail_quote/blockquote containers, Outlook's
divRplyFwdMsg and its classic inline-style separator, "On ... wrote:", and RFC 3676
signature delimiters) are well-established and small enough to own directly, using
`selectolax` -- already a dependency (`core/providers/fetch.py`) and in active release.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from selectolax.parser import Node

# ─── HTML quote containers ───────────────────────────────────────────────────

# Gmail (and several other webmail clients that copy its convention) wraps the entire
# quoted original -- attribution line and all -- in one container carrying this class.
_GMAIL_QUOTE_SELECTOR = ".gmail_quote, .yahoo_quoted, .protonmail_quote"

# Outlook's reply/forward header ("From: ... Sent: ... To: ... Subject: ...") sits in a
# div with this exact id; the quoted body itself is not inside it, but always a sibling
# immediately after it within the same parent.
_OUTLOOK_HEADER_ID = "divRplyFwdMsg"

# Outlook (2007-2013, several locales) and Windows Mail instead draw a plain horizontal
# separator with one of a small fixed set of inline styles above the quoted body, with no
# id to key on. These exact strings are stable across those clients' HTML export.
_OUTLOOK_SEPARATOR_STYLES = {
    "border:none;border-top:solid #b5c4df 1.0pt;padding:3.0pt 0cm 0cm 0cm",
    "border:none;border-top:solid #b5c4df 1.0pt;padding:3.0pt 0in 0in 0in",
    "border:none;border-top:solid #e1e1e1 1.0pt;padding:3.0pt 0cm 0cm 0cm",
    "border:none;border-top:solid #e1e1e1 1.0pt;padding:3.0pt 0in 0in 0in",
}


def _decompose_from_here(node: Node) -> None:
    """Remove this node and every element after it within its parent.

    Outlook's reply header has no wrapper around "everything below it": the header div,
    the separator rule and the quoted body are all plain siblings. Once the header is
    found, nothing after it in that parent can be the new reply.
    """
    sibling: Node | None = node
    while sibling is not None:
        following = sibling.next
        sibling.decompose()
        sibling = following


def strip_html_quotes(html: str) -> str:
    """Remove known quote containers from an HTML body, returning plain text."""
    if not html.strip():
        return ""

    try:
        from selectolax.parser import HTMLParser
    except ImportError as exc:  # pragma: no cover - depends on the agents extra
        raise ImportError(
            "selectolax is required for reply parsing (pip install '.[agents]')"
        ) from exc

    tree = HTMLParser(html)
    for node in tree.css(_GMAIL_QUOTE_SELECTOR):
        node.decompose()

    header = tree.css_first(f"#{_OUTLOOK_HEADER_ID}")
    if header is not None:
        _decompose_from_here(header)

    for div in tree.css("div[style]"):
        style = re.sub(r"\s+", " ", (div.attributes.get("style") or "")).strip().lower()
        if style in _OUTLOOK_SEPARATOR_STYLES:
            _decompose_from_here(div)

    # Bare <blockquote> (Apple Mail, Thunderbird's plain reply, mailto clients) with no
    # class of its own -- whatever container it sits in, it is always the quoted original.
    for node in tree.css("blockquote"):
        node.decompose()

    body = tree.body or tree.root
    return body.text(separator="\n", strip=True) if body is not None else ""


# ─── Plain-text quote and signature markers ──────────────────────────────────

# Tolerant of the attribution line wrapping across two or three lines, which several
# clients do for a long name or date -- DOTALL lets "." cross a newline, MULTILINE keeps
# "^"/"$" anchored to individual lines so the match still ends at the "wrote:" line.
_ATTRIBUTION_RE = re.compile(
    r"^[ \t]*On\b.{0,200}?wrote:[ \t]*$", re.IGNORECASE | re.MULTILINE | re.DOTALL
)
_ORIGINAL_MESSAGE_RE = re.compile(
    r"^[ \t]*-{2,}[ \t]*(original message|forwarded message|reply message)[ \t]*-{2,}[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_QUOTE_LINE_RE = re.compile(r"^[ \t]*>", re.MULTILINE)
# RFC 3676 signature delimiter: a line that is exactly "-- " (or, in practice, "--").
_SIGNATURE_RE = re.compile(r"^-- ?$", re.MULTILINE)


def strip_plain_quotes(text: str) -> str:
    """Cut a plain-text body at the first sign of quoted history or a signature."""
    if not text.strip():
        return ""

    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    cut_points = [
        match.start()
        for match in (
            _ATTRIBUTION_RE.search(normalised),
            _ORIGINAL_MESSAGE_RE.search(normalised),
            _QUOTE_LINE_RE.search(normalised),
            _SIGNATURE_RE.search(normalised),
        )
        if match is not None
    ]
    if not cut_points:
        return normalised.strip()
    return normalised[: min(cut_points)].strip()


def strip_quoted_history(body_html: str) -> str:
    """The newest reply only, as plain text -- quoted history and signature removed.

    `body_html` is what `imap.parse_message` stores: real HTML when the sender's client
    sent it, or plain text escaped and wrapped one `<p>` per paragraph otherwise. Both
    shapes go through the same HTML-container pass first, then a second plain-text pass
    catches an attribution line or quote marker no container wrapped -- true whenever the
    quoted history is plain text on its own with no wrapper.
    """
    return strip_plain_quotes(strip_html_quotes(body_html))
