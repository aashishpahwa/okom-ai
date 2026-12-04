"""The address patterns companies use for a named person, and how to read one back.

Two directions. `candidate_addresses` turns a name into the addresses a person might
have, most common first, so a verifier can try them in the order that most often stops
at the first RCPT. `pattern_of` turns an address that delivered back into the pattern it
followed, so the next person at the same domain starts from what the domain actually
uses rather than from the global prior.

The order of `PATTERNS` is the prior. It follows Sendburg's 336,782-profile study
(first.last 48%, flast 27%, first 8%, the rest under 3% each), which agrees in shape
with Interseller's 5-million-company count; see docs/EMAIL_FINDING.md.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

# Pattern name -> how to build the local part from a first and last name. The names are
# the ones vendors print (Hunter, RocketReach), so a learned pattern reads the same on
# a lead as it would on a vendor's page.
PATTERNS: dict[str, str] = {
    "first.last": "{f}.{l}",
    "flast": "{f0}{l}",
    "first": "{f}",
    "firstlast": "{f}{l}",
    "first_last": "{f}_{l}",
    "f.last": "{f0}.{l}",
    "firstl": "{f}{l0}",
    "last.first": "{l}.{f}",
    "first-last": "{f}-{l}",
    "last": "{l}",
}

_NAME_CLEAN = re.compile(r"[^a-z]")


def slug(part: str) -> str:
    """A name part the way a mail system spells it: ASCII letters only, lowercase.

    Accents fold (José -> jose, Müller -> muller), apostrophes and spaces vanish
    (O'Brien -> obrien, De La Cruz -> delacruz). German companies split on umlauts
    (mueller vs muller); the second spelling is a candidate the caller adds, not a
    default, because only the domain's own samples can say which it uses.
    """
    folded = unicodedata.normalize("NFKD", part).encode("ascii", "ignore").decode()
    return _NAME_CLEAN.sub("", folded.strip().lower())


def local_part(pattern: str, first: str, last: str) -> str:
    """The local part `pattern` produces for this name, or "" when it cannot."""
    template = PATTERNS.get(pattern)
    f, l = slug(first), slug(last)  # noqa: E741 - the templates read better this way
    if not template or not f:
        return ""
    if not l and pattern != "first":
        return ""
    return template.format(f=f, l=l, f0=f[:1], l0=l[:1])


def pattern_of(email: str, first: str, last: str) -> str:
    """Which pattern an address follows for this person, or "" when none does.

    `first@` is checked last: it is a prefix of several other patterns' output and a
    name like "Lee" would otherwise match `last` and `first` at once.
    """
    local = email.strip().lower().partition("@")[0]
    if not local:
        return ""
    for name in PATTERNS:
        if name == "first":
            continue
        if local_part(name, first, last) == local:
            return name
    return "first" if local_part("first", first, last) == local else ""


def candidate_addresses(
    first: str, last: str, domain: str, *, preferred: Sequence[str] = ()
) -> list[str]:
    """Addresses this person might have at the domain, most likely first.

    `preferred` puts the patterns the domain is known to use ahead of the prior, in the
    order given. Everything else follows in prior order, so an unusual domain still
    gets every pattern tried, just later.
    """
    domain = domain.strip().lower()
    f = slug(first)
    if not domain or not f:
        return []
    if not slug(last):
        return [f"{f}@{domain}"]

    order = [p for p in preferred if p in PATTERNS]
    order += [p for p in PATTERNS if p not in order]
    seen: list[str] = []
    for name in order:
        local = local_part(name, first, last)
        address = f"{local}@{domain}"
        if local and address not in seen:
            seen.append(address)
    return seen


_HONORIFICS = frozenset(
    {"mr", "mrs", "ms", "dr", "prof", "sir", "jr", "sr", "ii", "iii", "phd", "mba"}
)


def split_name(full_name: str) -> tuple[str, str]:
    """ "Priya Sharma" -> ("priya", "sharma"); honorifics and suffixes dropped."""
    parts = [
        p
        for p in re.split(r"[\s,]+", full_name.strip())
        if p and slug(p) and slug(p) not in _HONORIFICS
    ]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return slug(parts[0]), ""
    return slug(parts[0]), slug(parts[-1])


__all__ = [
    "PATTERNS",
    "candidate_addresses",
    "local_part",
    "pattern_of",
    "slug",
    "split_name",
]
