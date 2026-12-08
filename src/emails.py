"""Reading customer emails: the search question, and any policy numbers in the text.

email_query moved here from scripts/run_answers.py (week 2) so the week 3
graph can share it; it behaves exactly as before.
"""

from __future__ import annotations

import re

# HM-12345 or HM-12345-67, as a whole word. The same shape lookup_customer accepts.
POLICY_IN_TEXT = re.compile(r"\bHM-\d{5}(?:-\d{2})?\b")


def email_query(email: str) -> str:
    """Subject and body, without the From:/Subject: header lines."""
    head, _, body = email.partition("\n\n")
    subject = next((line.split(":", 1)[1].strip() for line in head.splitlines()
                    if line.lower().startswith("subject:")), "")
    return "\n\n".join(part for part in (subject, body.strip()) if part)


def policy_numbers_in(email: str) -> list[str]:
    """Every distinct policy number written in the email, in order of first appearance."""
    found: list[str] = []
    for match in POLICY_IN_TEXT.findall(email):
        if match not in found:
            found.append(match)
    return found
