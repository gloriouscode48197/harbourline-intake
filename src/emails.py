"""Reading customer emails: the search question, and any policy numbers in the text.

email_query moved here from scripts/run_answers.py (week 2) so the week 3
graph can share it; it behaves exactly as before.
"""

from __future__ import annotations

import re

# HM-12345 or HM-12345-67, as a whole word. The same shape lookup_customer accepts.
POLICY_IN_TEXT = re.compile(r"\bHM-\d{5}(?:-\d{2})?\b")


# A mail header line at the top of an email: "From: ...", "Subject: ...". Only these names count,
# so a body that starts "Hi, ..." or "Re: ..." is never mistaken for headers.
HEADER_LINE = re.compile(r"^(from|to|cc|bcc|reply-to|sender|date|subject)[ \t]*:", re.IGNORECASE)


def email_query(email: str) -> str:
    """Subject and body, without the header lines (From:, To:, Subject:, ...).

    The header block is the run of header lines at the very top (a line starting
    with a space or tab continues the one above). The body is everything after
    it, whether or not a blank line separates them. With no header lines at all,
    the whole text is the body. The subject, if any, comes first.
    """
    lines = email.splitlines()
    n = 0
    while n < len(lines) and (HEADER_LINE.match(lines[n]) or (n and lines[n][:1] in (" ", "\t"))):
        n += 1
    header = "\n".join(lines[:n])
    body = "\n".join(lines[n:]).strip()
    match = re.search(r"^subject[ \t]*:(.*(?:\n[ \t].*)*)", header, re.IGNORECASE | re.MULTILINE)
    subject = " ".join(match.group(1).split()) if match else ""
    return "\n\n".join(part for part in (subject, body) if part)


def policy_numbers_in(email: str) -> list[str]:
    """Every distinct policy number written in the email, in order of first appearance."""
    found: list[str] = []
    for match in POLICY_IN_TEXT.findall(email):
        if match not in found:
            found.append(match)
    return found
