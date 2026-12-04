"""What a draft is checked against after it is written.

The skills (core/agents/skills) tell the model how to write. A prompt alone does not hold,
so the rules a reader would notice are checked here, and a draft that breaks one goes back
to the model once with the problem named. The email writer and the reply negotiator share
these, so a phrase that is banned in a first email is banned in a reply too.

Dashes and curly quotes are not in here: `humanize_html` rewrites those, because there is
only one right answer. What is here needs the sentence rewritten, which only the model can
do.
"""

from __future__ import annotations

import html
import re

# Vocabulary a person does not use in a short note to a stranger, and that readers have
# learnt to read as machine-written. Every entry is also named in skills/humanizer.md, and
# a test fails if one is not. Only unambiguous words belong here: "key" and "landscape"
# are tells too, but a lead can sell keys or landscaping, and a check that fires on the
# recipient's own trade is noise.
AI_WORDS: tuple[str, ...] = (
    "additionally",
    "furthermore",
    "moreover",
    "delve",
    "delving",
    "crucial",
    "pivotal",
    "vibrant",
    "tapestry",
    "testament",
    "underscore",
    "underscores",
    "intricate",
    "interplay",
    "fostering",
    "garner",
    "showcase",
    "showcasing",
    "seamless",
    "seamlessly",
    "robust",
    "transformative",
    "innovative",
    "cutting-edge",
    "game-changer",
    "game-changing",
    "leverage",
    "leveraging",
    "utilize",
    "utilizing",
    "synergy",
    "synergies",
    "elevate",
    "empower",
    "empowering",
    "streamline",
    "streamlining",
    "unlock",
    "revolutionize",
    "supercharge",
    "holistic",
    "paramount",
    "meticulous",
    "embark",
    "realm",
    "enhance",
    "valuable",
    "ever-evolving",
)

AI_PHRASES: tuple[str, ...] = (
    "hope this email finds you",
    "hope this finds you",
    "hope you're doing well",
    "hope you are doing well",
    "hope all is well",
    "i wanted to reach out",
    "i'm reaching out",
    "i am reaching out",
    "i came across",
    "my name is",
    "allow me to introduce",
    "just checking in",
    "following up on my",
    "circle back",
    "circling back",
    "touch base",
    "bumping this",
    "did you get a chance",
    "a testament to",
    "in today's",
    "fast-paced",
    "it's not just",
    "not only",
    "at its core",
    "i hope this helps",
    "feel free to",
    "don't hesitate",
    "let me know your thoughts",
    "let me know if you have any questions",
    "looking forward to hearing from you",
    "excited to connect",
    "great question",
)

# Subject words every cold email uses, which is exactly what makes them read as cold email.
SUBJECT_CLICHES: tuple[str, ...] = (
    "quick question",
    "following up",
    "follow up",
    "checking in",
    "touching base",
    "partnership",
    "collaboration",
    "opportunity",
    "introduction",
)

# Two subjects sharing this share of their words are one subject with the name swapped.
# "a useful ai resource for datacamp.com" and "... for lindy.ai" share 5 of 7 (0.71);
# "your agents post" and "your pricing page" share 1 of 5.
SIMILAR = 0.6

LINK = re.compile(r"https?://|www\.", re.IGNORECASE)

# Template syntax in any spelling a model has been seen to emit: {{first_name}},
# [First Name], {company}. A mail-merge token reaching a recipient is the one mistake that
# tells them, beyond argument, that nobody wrote to them.
PLACEHOLDER = re.compile(
    r"\{\{[^{}]*\}\}|\{\{|\}\}"
    r"|\[\s*(?:first|last|full|your|contact|company|recipient)?[ _]?"
    r"(?:name|company|title)\s*\]"
    r"|\{\s*(?:first_?name|last_?name|name|company)\s*\}",
    re.IGNORECASE,
)

_WORD_PATTERNS = {
    word: re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])", re.IGNORECASE) for word in AI_WORDS
}
_PHRASE_PATTERNS = {
    phrase: re.compile(rf"(?<!\w){re.escape(phrase)}(?!\w)", re.IGNORECASE) for phrase in AI_PHRASES
}
_TOKEN = re.compile(r"[a-z0-9']+(?:[.-][a-z0-9']+)*")


def plain_text(body: str) -> str:
    """The words of an HTML draft, the way the recipient's client will show them."""
    text = re.sub(r"<[^>]+>", " ", body or "")
    text = html.unescape(text).replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip()


def find_ai_tells(text: str) -> list[str]:
    """The machine-sounding words and phrases in `text`, in the order the lists name them."""
    plain = plain_text(text)
    found = [word for word, pattern in _WORD_PATTERNS.items() if pattern.search(plain)]
    found += [phrase for phrase, pattern in _PHRASE_PATTERNS.items() if pattern.search(plain)]
    return found


def find_placeholders(text: str) -> list[str]:
    return [match.group(0) for match in PLACEHOLDER.finditer(text or "")]


def similarity(a: str, b: str) -> float:
    """Shared words over all words, 0 to 1. Crude, and enough to see a template."""
    left = set(_TOKEN.findall(a.lower()))
    right = set(_TOKEN.findall(b.lower()))
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def without_placeholders(text: str) -> str:
    """A template's fixed words: what every email filled from it would have in common."""
    return re.sub(r"\s+", " ", PLACEHOLDER.sub(" ", text or "")).strip()


GREETING = re.compile(r"^(?:hi|hey|hello|dear|good (?:morning|afternoon|evening))\b", re.I)

# Six words in a row is past any title or product name an email may fairly share with its
# brief, and short of the stock phrases a brief is written in ("an editorially appropriate
# mention of", "a genuinely useful guest article on").
COPIED_RUN = 6


def copied_runs(text: str, source: str, *, n: int = COPIED_RUN) -> list[str]:
    """Runs of `n` or more words that `text` shares, word for word, with `source`."""
    words = _TOKEN.findall(plain_text(text).lower())
    source_words = _TOKEN.findall(plain_text(source).lower())
    grams = {tuple(source_words[i : i + n]) for i in range(len(source_words) - n + 1)}
    runs: list[str] = []
    i = 0
    while i <= len(words) - n:
        if tuple(words[i : i + n]) not in grams:
            i += 1
            continue
        end = i + n
        while end < len(words) and tuple(words[end - n + 1 : end + 1]) in grams:
            end += 1
        runs.append(" ".join(words[i:end]))
        i = end
    return runs
