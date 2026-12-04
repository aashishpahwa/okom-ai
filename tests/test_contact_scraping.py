"""Address harvesting, which decides who actually gets pitched.

Ranking is the whole game here. A contact page routinely carries several addresses -- a
support alias, someone else's address quoted in a testimonial, a tracking pixel that looks
like one -- and picking the wrong one wastes the send and can burn the domain. These are
pure functions over page content, so no database and no network.
"""

from __future__ import annotations

from core.nodes.handlers import _contact_urls, _harvest_emails


def test_mailto_beats_body_text() -> None:
    """A published mailto is deliberate; an address in prose may be anyone's."""
    emails = _harvest_emails(
        "Reach our support desk at support@example.test for billing.",
        ["mailto:editor@example.test"],
        "example.test",
    )

    assert emails[0] == "editor@example.test"


def test_editorial_mailbox_outranks_generic_one() -> None:
    """Both are published; the one read by someone who can say yes wins."""
    emails = _harvest_emails(
        "",
        ["mailto:info@blog.com", "mailto:editor@blog.com", "mailto:sales@blog.com"],
        "blog.com",
    )

    assert emails[0] == "editor@blog.com"
    assert emails.index("info@blog.com") < emails.index("sales@blog.com")


def test_same_domain_beats_a_quoted_outsider() -> None:
    """Case studies and testimonials quote other companies' addresses constantly."""
    emails = _harvest_emails(
        'Alice at partner@othercompany.com said: "great". Reach us: hello@blog.com',
        [],
        "blog.com",
    )

    assert emails[0] == "hello@blog.com"


def test_asset_filenames_are_not_addresses() -> None:
    """Sprite and tracking filenames match an email regex and must be dropped."""
    emails = _harvest_emails(
        "logo@2x.png hero@2x.jpg pixel@sentry.io real@blog.com",
        [],
        "blog.com",
    )

    assert emails == ["real@blog.com"]


def test_www_prefix_still_counts_as_the_same_domain() -> None:
    emails = _harvest_emails("", ["mailto:editor@blog.com"], "www.blog.com")

    assert emails == ["editor@blog.com"]


def test_mailto_query_string_is_stripped() -> None:
    """`mailto:` links usually carry a prefilled subject."""
    emails = _harvest_emails("", ["mailto:editor@blog.com?subject=Guest%20post"], "blog.com")

    assert emails == ["editor@blog.com"]


def test_trailing_punctuation_is_trimmed() -> None:
    emails = _harvest_emails("Write to editor@blog.com.", [], "blog.com")

    assert emails == ["editor@blog.com"]


def test_no_addresses_yields_nothing_rather_than_a_guess() -> None:
    """Guessing first.last@ is what this rewrite exists to avoid: guesses bounce."""
    assert _harvest_emails("No contact details on this page.", [], "blog.com") == []


def test_contact_urls_try_guest_post_paths_first() -> None:
    """A link-building target's address is most often on its write-for-us page."""
    urls = _contact_urls("blog.com", [])

    assert urls[0] == "https://blog.com/write-for-us"
    assert "https://blog.com/contact" in urls


def test_contact_urls_follow_site_links_for_custom_slugs() -> None:
    """Plenty of sites use /submit-a-guest-post rather than a conventional path."""
    urls = _contact_urls(
        "blog.com",
        ["https://blog.com/submit-a-guest-post", "https://blog.com/pricing"],
    )

    assert "https://blog.com/submit-a-guest-post" in urls
    assert "https://blog.com/pricing" not in urls


def test_contact_urls_ignore_mailto_links() -> None:
    """A mailto is an address, not a page to fetch."""
    urls = _contact_urls("blog.com", ["mailto:contact@blog.com"])

    assert not any(u.startswith("mailto:") for u in urls)
