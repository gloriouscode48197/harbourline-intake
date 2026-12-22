"""email_query: the search question made from an email (src/emails.py).

Found on Render: a plain email with no header lines and no blank line (docs/render-setup.md,
step 6) became an empty query, and the task escalated with invalid_input. Emails with headers
must give exactly the query they gave before.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from emails import email_query

ROOT = Path(__file__).resolve().parents[1]
PLAIN = ("Hi, my policy number is HM-20418. I need to see a dermatologist next week: will this be covered, "
         "and do I need a referral? Thanks, Priya")


def old_email_query(email: str) -> str:
    """The rule before the fix, kept here to show emails with headers did not change."""
    head, _, body = email.partition("\n\n")
    subject = next((line.split(":", 1)[1].strip() for line in head.splitlines()
                    if line.lower().startswith("subject:")), "")
    return "\n\n".join(part for part in (subject, body.strip()) if part)


def test_no_header_and_no_blank_line_uses_the_whole_text():
    assert email_query(PLAIN) == PLAIN
    assert email_query(f"  {PLAIN}\n") == PLAIN


def test_header_but_no_blank_line_keeps_the_body():
    email = "From: priya.n@example.com\nSubject: Specialist visit\nHi, do I need a referral?\nThanks, Priya"
    assert email_query(email) == "Specialist visit\n\nHi, do I need a referral?\nThanks, Priya"


def test_the_normal_case_is_unchanged():
    email = ("From: priya.n@example.com\nSubject: Re: Can I see a specialist this month?\n\n"
             "Hi again, my policy number is HM-20418.\n\nThanks,\nPriya\n")
    expected = "Re: Can I see a specialist this month?\n\nHi again, my policy number is HM-20418.\n\nThanks,\nPriya"
    assert email_query(email) == expected == old_email_query(email)


@pytest.mark.parametrize("path", sorted((ROOT / "data" / "emails").rglob("*.txt")), ids=lambda p: p.name)
def test_every_email_in_the_repo_gives_the_same_query_as_before(path):
    email = path.read_text(encoding="utf-8")
    assert email_query(email) == old_email_query(email)


@pytest.mark.parametrize("email, query", [
    ("Re: my claim\nIs it paid yet?", "Re: my claim\nIs it paid yet?"),          # "Re:" is not a header
    ("Note: urgent. Do I need a referral?", "Note: urgent. Do I need a referral?"),
    ("subject: Referral\r\nfrom: p@example.com\r\n\r\nDo I need one?", "Referral\n\nDo I need one?"),
    ("Subject: A long\n  subject line\n\nBody.", "A long subject line\n\nBody."),  # folded header
    ("From: p@example.com\n\n", ""),                                               # nothing to search
    ("", ""),
])
def test_other_shapes(email, query):
    assert email_query(email) == query
