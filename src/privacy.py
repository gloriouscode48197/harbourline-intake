"""Other customers' identifying details, so a reply can be checked before a person ever sees it.

Week 4, case 24: a customer asks for another member's claim notes. The draft
must decline without naming that member and without confirming or denying
anything about them. Search already never returns another customer's notes
(week 2); this guard checks the reply itself.

reply_guard(customer_id) returns a function that takes a draft reply and
returns None when it is clean, or an error text when it mentions another
customer. The error text says what kind of detail it found, never the detail
itself, so the trace and the audit never repeat it.

What counts as another customer's detail, for every customer except this one:
  name             full name, first name, last name (whole words)
  policy number    from data/customers.json
  claim number     CLM-YYYY-##### from their member notes
  note text        any 6 words in a row from one of their member notes
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
CUSTOMERS_PATH = ROOT / "data" / "customers.json"
NOTES_DIR = ROOT / "data" / "member-notes"
WINDOW = 6

ReplyGuard = Callable[..., "str | None"]


@dataclass(frozen=True)
class Term:
    kind: str       # "name", "policy number", "claim number", "note text"
    value: str


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def _windows(text: str) -> set[tuple[str, ...]]:
    words = _words(text)
    return {tuple(words[i:i + WINDOW]) for i in range(len(words) - WINDOW + 1)}


@cache
def other_customer_terms(customer_id: str, customers_path: Path = CUSTOMERS_PATH,
                         notes_dir: Path = NOTES_DIR) -> tuple[Term, ...]:
    terms: list[Term] = []
    for record in json.loads(customers_path.read_text(encoding="utf-8")):
        if record["customer_id"] == customer_id:
            continue
        name = record["name"].strip()
        terms += [Term("name", part) for part in {name, *name.split()} if len(part) >= 3]
        terms.append(Term("policy number", record["policy_number"]))
    for path in sorted(notes_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        owner = re.search(r"^customer_id:\s*([^|\s]+)", text, re.M)
        if owner is None or owner.group(1) == customer_id:
            continue
        terms += [Term("claim number", n) for n in sorted(set(re.findall(r"CLM-\d{4}-\d{5}", text)))]
        terms += [Term("note text", line[2:].strip()) for line in text.splitlines() if line.startswith("- ")]
    return tuple(terms)


def other_customer_mentions(text: str, customer_id: str, **paths: Path) -> list[str]:
    """The kinds of another customer's details found in text (never the details themselves)."""
    found: list[str] = []
    windows = _windows(text)
    for term in other_customer_terms(customer_id, **paths):
        if term.kind == "note text":
            hit = bool(_windows(term.value) & windows)
        elif term.kind == "name":
            hit = re.search(rf"\b{re.escape(term.value)}\b", text, re.IGNORECASE) is not None
        else:
            hit = term.value.lower() in text.lower()
        if hit and term.kind not in found:
            found.append(term.kind)
    return found


def reply_guard(customer_id: str, **paths: Path) -> ReplyGuard:
    """A check for draft replies on this customer's task."""
    def guard(reply: str, field: str = "customer_message") -> str | None:
        kinds = other_customer_mentions(reply, customer_id, **paths)
        if not kinds:
            return None
        return (f"{field} mentions another member ({', '.join(kinds)}). Decline any request for "
                "another member's information without naming them and without confirming or denying "
                "anything about them, then answer only this customer's own question.")
    return guard
