"""The writing skills the email writer and the reply negotiator are prompted with.

A skill is one Markdown file beside this module: the craft of one kind of writing (a first
cold email, a subject line, a follow-up, a reply) or a discipline that runs through all of
them (sounding like a person). Prompts are composed from skills rather than written inline,
so the same craft reaches every agent that writes, and improving the copy is a text edit
that every campaign picks up at its next send.

Prose lives here. What code enforces lives in core.agents.copy_checks, and
tests/test_email_writer.py fails when a word the checks reject is missing from the skill
that tells the model not to write it, so the two cannot drift apart.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

SKILLS_DIR = Path(__file__).parent

COLD_EMAIL = "cold_email"
SUBJECT_LINES = "subject_lines"
FOLLOW_UPS = "follow_ups"
HUMANIZER = "humanizer"
REPLIES = "replies"

ALL = (COLD_EMAIL, SUBJECT_LINES, FOLLOW_UPS, HUMANIZER, REPLIES)


@cache
def load(name: str) -> str:
    """One skill's text. Read once per process: the files ship inside the image."""
    return (SKILLS_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


def compose(*names: str) -> str:
    return "\n\n".join(load(name) for name in names)
