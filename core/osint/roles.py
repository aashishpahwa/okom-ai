"""What a job title means: which function a person holds and how senior they are.

One table, read everywhere a title is compared: the directory stores its output, the
`find_decision_makers` node filters on it, and a campaign's free-text `prefer_roles`
("CEO", "Head of Sales") is matched through it rather than by substring, so "Chief
Executive Officer" satisfies a campaign that asked for a CEO and "Assistant to the CEO"
does not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# The seniority ladder, most senior first. `rank()` orders people by it.
SENIORITY_ORDER = ("founder", "c_level", "board", "vp", "head", "director", "other")

# Functions a campaign can name. The order is the default preference when a brief says
# "decision-makers" and nothing more: the person who can say yes, then the people who
# run money, product, revenue and operations.
DECISION_MAKER_FUNCTIONS = (
    "ceo",
    "founder",
    "owner",
    "managing_director",
    "president",
    "coo",
    "cfo",
    "cto",
    "cmo",
    "cro",
    "cpo",
    "chro",
    "cio",
    "ciso",
    "partner",
    "chair",
    "general_manager",
    "vp",
    "head",
    "director",
)


@dataclass(frozen=True, slots=True)
class Role:
    function: str
    seniority: str


# Assistants, deputies and "office of the CEO" carry the title's words without the
# authority; they are classified as `other` before any pattern below is tried.
_NOT_THE_ROLE = re.compile(
    r"\b(assistant|secretary|deputy|associate|intern|advisor|adviser|analyst|coordinator|"
    r"office of|to the|former|ex-|retired|emeritus|interim assistant)\b",
    re.IGNORECASE,
)

# Order matters: the first pattern that matches wins, so the specific C-suite titles come
# before the generic "chief ... officer", and "vice president" before "president".
_PATTERNS: tuple[tuple[re.Pattern[str], Role], ...] = (
    (
        re.compile(r"\b(co-?founder|founder|founding partner|founding director)\b", re.I),
        Role("founder", "founder"),
    ),
    (re.compile(r"\b(chief executive( officer)?|c\.?e\.?o\.?)\b", re.I), Role("ceo", "c_level")),
    (
        re.compile(r"\b(chief financial( officer)?|c\.?f\.?o\.?|finance director)\b", re.I),
        Role("cfo", "c_level"),
    ),
    (
        re.compile(
            r"\b(chief technology( officer)?|chief technical( officer)?|c\.?t\.?o\.?)\b", re.I
        ),
        Role("cto", "c_level"),
    ),
    (
        re.compile(
            r"\b(chief operating( officer)?|chief operations( officer)?|c\.?o\.?o\.?)\b", re.I
        ),
        Role("coo", "c_level"),
    ),
    (re.compile(r"\b(chief marketing( officer)?|c\.?m\.?o\.?)\b", re.I), Role("cmo", "c_level")),
    (
        re.compile(
            r"\b(chief revenue( officer)?|chief sales( officer)?|chief commercial( officer)?|"
            r"c\.?r\.?o\.?|c\.?c\.?o\.?)\b",
            re.I,
        ),
        Role("cro", "c_level"),
    ),
    (re.compile(r"\b(chief product( officer)?|c\.?p\.?o\.?)\b", re.I), Role("cpo", "c_level")),
    (
        re.compile(
            r"\b(chief (people|human resources?|talent)( officer)?|c\.?h\.?r\.?o\.?)\b", re.I
        ),
        Role("chro", "c_level"),
    ),
    (
        re.compile(r"\b(chief information security( officer)?|c\.?i\.?s\.?o\.?)\b", re.I),
        Role("ciso", "c_level"),
    ),
    (
        re.compile(
            r"\b(chief information( officer)?|chief digital( officer)?|c\.?i\.?o\.?|"
            r"c\.?d\.?o\.?)\b",
            re.I,
        ),
        Role("cio", "c_level"),
    ),
    (
        re.compile(r"\bchief\b.*\bofficer\b|\bchief [a-z]+ officer\b|\bc[a-z]o\b", re.I),
        Role("other_c_level", "c_level"),
    ),
    (re.compile(r"\b(managing director|m\.?d\.?)\b", re.I), Role("managing_director", "c_level")),
    (re.compile(r"\b(owner|proprietor)\b", re.I), Role("owner", "founder")),
    (
        re.compile(r"\b(managing partner|senior partner|general partner|partner)\b", re.I),
        Role("partner", "c_level"),
    ),
    (
        re.compile(
            r"\b(chair(man|woman|person)?|chairman of the board|board member|"
            r"non-executive director|trustee)\b",
            re.I,
        ),
        Role("chair", "board"),
    ),
    (
        re.compile(
            r"\b(executive vice president|senior vice president|vice president|"
            r"e\.?v\.?p\.?|s\.?v\.?p\.?|v\.?p\.?)\b",
            re.I,
        ),
        Role("vp", "vp"),
    ),
    (re.compile(r"\bpresident\b", re.I), Role("president", "c_level")),
    (
        re.compile(r"\b(general manager|g\.?m\.?|country manager|site lead)\b", re.I),
        Role("general_manager", "head"),
    ),
    (
        re.compile(r"\b(head of|global head|group head|head,)\b|\bhead\b", re.I),
        Role("head", "head"),
    ),
    (re.compile(r"\bdirector\b", re.I), Role("director", "director")),
)


def classify_title(title: str) -> Role:
    """The function and seniority a title implies, or ("other", "other")."""
    clean = " ".join(title.split())
    if not clean:
        return Role("other", "other")
    if _NOT_THE_ROLE.search(clean):
        return Role("other", "other")
    for pattern, role in _PATTERNS:
        if pattern.search(clean):
            return role
    return Role("other", "other")


def is_decision_maker(title: str) -> bool:
    """Can the person with this title commit their company to something?"""
    role = classify_title(title)
    return role.seniority in ("founder", "c_level", "board", "vp", "head")


def rank(title: str) -> int:
    """Lower is more senior. Founders and the CEO first, then the rest of the C-suite."""
    role = classify_title(title)
    if role.function in ("ceo", "founder", "owner", "managing_director"):
        return 0
    try:
        return 1 + SENIORITY_ORDER.index(role.seniority)
    except ValueError:
        return len(SENIORITY_ORDER) + 1


C_SUITE = (
    "ceo",
    "cfo",
    "cto",
    "coo",
    "cmo",
    "cro",
    "cpo",
    "chro",
    "cio",
    "ciso",
    "other_c_level",
    "president",
    "managing_director",
)

# Things a campaign writes in `prefer_roles` and what they mean. Words not listed are
# matched against the title text on word boundaries, so "Head of Sales" still works.
_ROLE_WORDS: dict[str, tuple[str, ...]] = {
    "ceo": ("ceo",),
    "chief executive": ("ceo",),
    "chief executive officer": ("ceo",),
    "founder": ("founder", "owner"),
    "co-founder": ("founder",),
    "cofounder": ("founder",),
    "owner": ("owner", "founder"),
    "cfo": ("cfo",),
    "cto": ("cto",),
    "coo": ("coo",),
    "cmo": ("cmo",),
    "cro": ("cro",),
    "cpo": ("cpo",),
    "chro": ("chro",),
    "cio": ("cio",),
    "ciso": ("ciso",),
    "president": ("president",),
    "managing director": ("managing_director",),
    "md": ("managing_director",),
    "partner": ("partner",),
    "chair": ("chair",),
    "chairman": ("chair",),
    "vp": ("vp",),
    "vice president": ("vp",),
    "head": ("head",),
    "director": ("director",),
    "general manager": ("general_manager",),
    "c-level": C_SUITE,
    "c-suite": C_SUITE,
    "cxo": C_SUITE,
    "cxos": C_SUITE,
    "leadership": DECISION_MAKER_FUNCTIONS,
    "decision maker": DECISION_MAKER_FUNCTIONS,
    "decision-maker": DECISION_MAKER_FUNCTIONS,
    "decision makers": DECISION_MAKER_FUNCTIONS,
    "decision-makers": DECISION_MAKER_FUNCTIONS,
    "executive": DECISION_MAKER_FUNCTIONS,
    "executives": DECISION_MAKER_FUNCTIONS,
}


def functions_for(wanted: str) -> tuple[str, ...]:
    """The functions a campaign's role word names, or () when it is free text."""
    return _ROLE_WORDS.get(" ".join(wanted.lower().split()), ())


def matches_roles(title: str, wanted: list[str] | tuple[str, ...]) -> bool:
    """Does a title satisfy any of the roles a campaign asked for?

    A role word the table knows ("CEO", "founder", "CXO") is matched on the classified
    function, so wording differences do not matter. Anything else is matched as words
    inside the title ("Head of Sales" against "Head of Sales, EMEA"), never as a bare
    substring, so "CEO" does not match "Assistant to the CEO" through the table and
    "VP" does not match "Development".
    """
    if not wanted:
        return True
    role = classify_title(title)
    folded = " ".join(title.lower().split())
    for item in wanted:
        word = " ".join(str(item).lower().split())
        if not word:
            continue
        functions = functions_for(word)
        if functions:
            if role.function in functions:
                return True
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", folded):
            return True
    return False


__all__ = [
    "DECISION_MAKER_FUNCTIONS",
    "SENIORITY_ORDER",
    "Role",
    "classify_title",
    "functions_for",
    "is_decision_maker",
    "matches_roles",
    "rank",
]
