"""Email writing rules and output cleanup.

The rules themselves are the writing skills in core/agents/skills: the first cold email,
subject lines, follow-ups, and sounding like a person. EMAIL_RULES is those skills composed
in the order the writer reads them. They began as a port of the old `draft-email` edge
function's rules; every email on the platform is written from them, so treat an edit to a
skill as a product change, and read a few drafts before and after.

What is *not* carried over from the old codebase is ODYS_CONTEXT, the hardcoded paragraph
about Odys Global. That is exactly what made the old app single-tenant. Its replacement is
the per-workspace brand profile, composed in email_writer.py.
"""

from __future__ import annotations

import re

from core.agents import skills

DEFAULT_SYSTEM_PROMPT = (
    "You write cold emails from one sender to one recipient at a time. Each email is written "
    "for its recipient alone, from the facts you are given about them, and reads like a short "
    "note from a busy, competent person. Follow the writing skills below."
)

EMAIL_RULES = skills.compose(
    skills.COLD_EMAIL, skills.SUBJECT_LINES, skills.FOLLOW_UPS, skills.HUMANIZER
)


def humanize_html(html: str) -> str:
    """Strip the AI tells a model emits regardless of instructions.

    The prompt bans em dashes and curly quotes; models produce them anyway. Enforcing it in
    post-processing is what makes the ban actually hold. Ported from humanizeHtml() in the
    original edge function.
    """
    replacements = [
        (r"\s*—\s*", ", "),  # em dash
        (r"\s*–\s*", ", "),  # en dash
        (r"\s*&mdash;\s*", ", "),
        (r"\s*&ndash;\s*", ", "),
        (r"\s*--\s*", ", "),  # double hyphen used as a dash
        (r"[“”]", '"'),  # curly double quotes
        (r"[‘’]", "'"),  # curly single quotes
    ]
    out = html
    for pattern, replacement in replacements:
        out = re.sub(pattern, replacement, out)

    out = re.sub(r"<br\s*/?>", "</p><p>", out, flags=re.IGNORECASE)
    out = re.sub(r"<p>\s*</p>", "", out, flags=re.IGNORECASE)
    out = re.sub(r" {2,}", " ", out)
    return out.strip()


def humanize_subject(subject: str) -> str:
    out = subject
    for pattern, replacement in [
        (r"\s*—\s*", ", "),
        (r"\s*–\s*", ", "),
        (r"&mdash;", ", "),
        (r"&ndash;", ", "),
        (r"[“”]", '"'),
        (r"[‘’]", "'"),
    ]:
        out = re.sub(pattern, replacement, out)
    return out.strip()


def word_count(html: str) -> int:
    """Body word count, used to check the model actually respected the limit."""
    text = re.sub(r"<[^>]+>", " ", html)
    return len([w for w in text.split() if w.strip()])
