"""Quote and signature stripping. Pure functions, no DB, no model.

The case that matters: a Gmail reply is one HTML blob with the sender's new words and the
entire quoted original -- including our own outreach email's compliance footer -- glued
together with nothing to tell a reader (or a model) apart. These prove the split works for
each quoting convention on its own, and that a message with nothing quoted is untouched.
"""

from __future__ import annotations

from core.mail.quoting import strip_html_quotes, strip_plain_quotes, strip_quoted_history

GMAIL_REPLY = (
    '<div dir="ltr">Sounds interesting, let&#39;s set up a call next week.'
    " What times work for you?</div><br>"
    '<div class="gmail_quote">'
    '<div dir="ltr" class="gmail_attr">On Tue, Sep 2, 2026 at 10:03 AM Sam from Acme'
    " &lt;sam@acme.test&gt; wrote:<br></div>"
    '<blockquote class="gmail_quote" style="margin:0px 0px 0px 0.8ex;'
    'border-left:1px solid rgb(204,204,204);padding-left:1ex">'
    "<div>Hi there, wanted to reach out about our product.</div>"
    "<div><br></div>"
    "<div>Best,<br>Sam</div>"
    "<div><br></div>"
    '<div style="font-size:11px;color:#888">You are receiving this because you opted in. '
    '<a href="https://okom.ai/u/xyz">Unsubscribe</a></div>'
    "</blockquote>"
    "</div>"
)

OUTLOOK_REPLY = (
    "<div>Not right now, maybe check back in a quarter.</div>"
    '<div id="divRplyFwdMsg" dir="ltr"><font size="2" face="Calibri">'
    "<b>From:</b> Sam &lt;sam@acme.test&gt;<br><b>Sent:</b> Monday<br>"
    "<b>To:</b> lead@corp.test<br><b>Subject:</b> quick question</font></div>"
    '<div style="border:none;border-top:solid #E1E1E1 1.0pt;padding:3.0pt 0in 0in 0in">'
    "</div>"
    '<div>Hi, wanted to reach out. Unsubscribe here: <a href="x">link</a></div>'
)


def test_gmail_quote_and_its_footer_are_removed() -> None:
    text = strip_quoted_history(GMAIL_REPLY)
    assert text == "Sounds interesting, let's set up a call next week. What times work for you?"
    assert "unsubscribe" not in text.lower()
    assert "wrote:" not in text.lower()


def test_outlook_reply_header_and_everything_after_it_is_removed() -> None:
    text = strip_quoted_history(OUTLOOK_REPLY)
    assert text == "Not right now, maybe check back in a quarter."
    assert "unsubscribe" not in text.lower()


def test_bare_blockquote_with_no_class_is_removed() -> None:
    html = (
        "<div>Works for me.</div>"
        '<blockquote type="cite"><div>Original pitch with an unsubscribe link.</div></blockquote>'
    )
    assert strip_quoted_history(html) == "Works for me."


def test_message_with_nothing_quoted_is_left_alone() -> None:
    html = "<div>Yes, send me a link and I will take a look this week.</div>"
    assert strip_quoted_history(html) == "Yes, send me a link and I will take a look this week."


def test_attribution_line_wrapped_across_lines_is_cut() -> None:
    text = (
        "Sure, send me a link.\n\n"
        "On Tue, Sep 2, 2026 at 3:14 PM, Sam from Acme <sam@acme.test>\n"
        "wrote:\n"
        "> Hi there, wanted to reach out about our product.\n"
        "> Unsubscribe: https://okom.ai/u/xyz\n"
    )
    assert strip_plain_quotes(text) == "Sure, send me a link."


def test_quote_marker_lines_are_cut() -> None:
    text = "Yes let's talk.\n> Original message\n> Unsubscribe here"
    assert strip_plain_quotes(text) == "Yes let's talk."


def test_original_message_separator_is_cut() -> None:
    text = "Let's talk.\n\n-----Original Message-----\nFrom: Sam\nUnsubscribe: link"
    assert strip_plain_quotes(text) == "Let's talk."


def test_signature_delimiter_is_cut() -> None:
    text = "Not interested right now, thanks.\n-- \nJohn Doe\nUnsubscribe: https://x.test/u"
    assert strip_plain_quotes(text) == "Not interested right now, thanks."


def test_plain_text_with_no_signature_delimiter_is_untouched() -> None:
    text = "Thanks, that works for me. See you then."
    assert strip_plain_quotes(text) == text


def test_html_wrapped_plain_text_paragraphs_go_through_the_same_pipeline() -> None:
    """imap.parse_message wraps a plain-text-only email as one <p> per paragraph."""
    html = "<p>Sounds good.</p><p>On Mon, Sep 1, 2026, Sam wrote:</p><p>&gt; Unsubscribe here</p>"
    assert strip_quoted_history(html) == "Sounds good."


def test_empty_body_strips_to_empty() -> None:
    assert strip_html_quotes("") == ""
    assert strip_plain_quotes("") == ""
    assert strip_quoted_history("") == ""
