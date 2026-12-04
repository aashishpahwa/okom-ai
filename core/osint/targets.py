"""What the directory builds when nobody has told it anything.

A fresh deployment has an empty `directory_targets` table and a tick that would idle
forever. These are seeded on the worker's first boot (`seed_default_targets`), once: an
operator who later disables or deletes one is not overruled on the next restart.

The industries are the ones Okom's own customers sell into, and the ones a cold email
about outreach, software or services lands in: businesses with a sales motion and a
leadership page. Each pairs with the markets the pilot's workspaces work in. The names
are Wikidata labels on purpose; discovery resolves each to an item and walks its
subclasses, so "software as a service" also finds companies filed under narrower kinds.
"""

from __future__ import annotations

from dataclasses import dataclass

# Roles asked for everywhere a target does not say otherwise: the people who can say yes
# to a vendor, then the ones who run money, product, revenue and operations.
DEFAULT_ROLES = ("CEO", "Founder", "COO", "CFO", "CTO", "CMO", "CRO")

LOCATIONS = ("India", "United Kingdom", "United States", "United Arab Emirates", "Singapore")


@dataclass(frozen=True, slots=True)
class Target:
    industry: str
    location: str
    roles: tuple[str, ...] = DEFAULT_ROLES
    max_companies: int = 500


INDUSTRIES = (
    "software as a service",
    "financial technology",
    "information technology consulting",
    "digital marketing",
    "advertising agency",
    "e-commerce",
    "logistics",
    "supply chain management",
    "manufacturing",
    "health technology",
    "educational technology",
    "real estate development",
    "renewable energy",
    "management consulting",
    "staffing agency",
    "business process outsourcing",
    "cybersecurity",
    "artificial intelligence",
)


def default_targets() -> list[Target]:
    return [Target(industry, location) for industry in INDUSTRIES for location in LOCATIONS]


__all__ = ["DEFAULT_ROLES", "INDUSTRIES", "LOCATIONS", "Target", "default_targets"]
