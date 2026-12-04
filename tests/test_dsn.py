"""Reading bounces: which address, and whether the mailbox is gone or merely busy."""

from __future__ import annotations

from core.mail.dsn import parse_bounce

GMAIL_NOTICE = """
<p>Address not found</p>
<p>Your message wasn't delivered to <b>priya.sharma@acme.test</b> because the address
couldn't be found, or is unable to receive mail.</p>
<p>The response from the remote server was:</p>
<p>550 5.1.1 The email account that you tried to reach does not exist. Please try
double-checking the recipient's email address for typos or unnecessary spaces.</p>
"""

RFC3464_REPORT = """
Reporting-MTA: dns; mx.acme.test
Final-Recipient: rfc822; gone@acme.test
Action: failed
Status: 5.1.1
Diagnostic-Code: smtp; 550 5.1.1 <gone@acme.test>: Recipient address rejected: User unknown
"""

MICROSOFT_NOTICE = """
Delivery has failed to these recipients or groups:
sam@contoso.test
The email address you entered couldn't be found. Please check the recipient's email
address and try to resend the message.
Remote Server returned '550 5.1.10 RESOLVER.ADR.RecipientNotFound; Recipient not found by
SMTP address lookup'
"""

MAILBOX_FULL = """
Final-Recipient: rfc822; busy@acme.test
Status: 5.2.2
Diagnostic-Code: smtp; 552 5.2.2 Mailbox full
"""

POLICY = """
Final-Recipient: rfc822; sam@acme.test
Status: 5.7.1
Diagnostic-Code: smtp; 550 5.7.1 Message rejected due to content restrictions
"""

TRANSIENT = """
Final-Recipient: rfc822; sam@acme.test
Action: delayed
Status: 4.4.1
Diagnostic-Code: smtp; 421 4.4.1 Connection timed out
"""


def test_a_gmail_notice_names_the_mailbox_and_calls_it_gone() -> None:
    bounce = parse_bounce(GMAIL_NOTICE)
    assert bounce is not None
    assert bounce.recipient == "priya.sharma@acme.test"
    assert (bounce.status, bounce.code, bounce.hard) == ("5.1.1", 550, True)
    assert bounce.reason == "mailbox_does_not_exist"


def test_a_delivery_status_report_reads_the_final_recipient() -> None:
    bounce = parse_bounce(RFC3464_REPORT)
    assert bounce is not None
    assert bounce.recipient == "gone@acme.test"
    assert bounce.hard and bounce.smtp_code == 550


def test_microsoft_recipient_not_found_is_hard() -> None:
    bounce = parse_bounce(MICROSOFT_NOTICE)
    assert bounce is not None
    assert bounce.recipient == "sam@contoso.test"
    assert bounce.status == "5.1.10" and bounce.hard


def test_a_full_mailbox_a_policy_refusal_and_a_delay_do_not_condemn_the_address() -> None:
    full = parse_bounce(MAILBOX_FULL)
    assert full is not None and not full.hard and full.reason == "mailbox_full_or_disabled"
    policy = parse_bounce(POLICY)
    assert policy is not None and not policy.hard and policy.reason == "policy_rejection"
    delayed = parse_bounce(TRANSIENT)
    assert delayed is not None and not delayed.hard and delayed.reason == "transient_failure"


def test_the_expected_recipient_wins_over_other_addresses_in_the_notice() -> None:
    notice = (
        "postmaster@acme.test could not deliver your message from hello@okom.ai to "
        "priya@acme.test: user unknown"
    )
    bounce = parse_bounce(notice, expected_recipient="priya@acme.test")
    assert bounce is not None and bounce.recipient == "priya@acme.test"
    assert bounce.hard, "wording alone is enough when no status code is given"


def test_a_notice_without_an_address_is_nothing() -> None:
    assert parse_bounce("") is None
    assert parse_bounce("<p>Delivery failed.</p>") is None


def test_a_refusal_at_send_time_is_read_like_a_notice() -> None:
    at_send = parse_bounce("550 5.1.1 User unknown", expected_recipient="gone@acme.test")
    assert at_send is not None and at_send.hard and at_send.recipient == "gone@acme.test"
    relay = parse_bounce("554 5.7.1 Relay access denied", expected_recipient="sam@acme.test")
    assert relay is not None and not relay.hard
