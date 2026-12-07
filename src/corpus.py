"""Week 2 corpus: turn the handbook and the member notes into chunks.

One chunk per handbook clause (a "## <clause id> <title>" heading, its metadata
line, and its text), and one chunk per member-note line ("- ..."). Handbook
chunks are shared by everyone (customer_id="shared"); a note chunk belongs to
the one customer named in its file. Superseded clauses (4.2) stay in the
corpus, marked with superseded_by; search decides later whether to drop them.

Only the note lines become chunks. A notes file's header (policy number, plan)
is read for customer_id and nothing else, so customer fields never reach the
index.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict

ROOT = Path(__file__).resolve().parents[1]
HANDBOOK_PATH = ROOT / "data" / "handbook.md"
NOTES_DIR = ROOT / "data" / "member-notes"
SHARED = "shared"

_CLAUSE_HEADING = re.compile(r"^## (?P<id>\d+\.\d+[a-z]?) (?P<title>\S.*)$")
_CLAUSE_META = re.compile(
    r"^effective: (?P<effective>\d{4}-\d{2}-\d{2}) \| superseded_by: (?P<superseded_by>\S+)$"
)
_NOTE_LINE = re.compile(r"^- (?P<text>\S.*)$")


class Chunk(BaseModel):
    """One searchable piece of text, with what search and citations need."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_id: str               # "4.2a" for a clause, "priya/note-1" for a note
    customer_id: str            # "shared" for handbook clauses
    text: str
    source: str                 # repo-relative file the chunk came from
    # Handbook clauses only; None for member notes.
    clause_id: str | None = None
    title: str | None = None
    effective: str | None = None
    superseded_by: str | None = None

    @property
    def is_superseded(self) -> bool:
        return self.superseded_by is not None

    def search_text(self) -> str:
        """What gets embedded and keyword-indexed: id and title, then the text."""
        if self.clause_id is not None:
            return f"{self.clause_id} {self.title}\n{self.text}"
        return self.text


class CorpusError(ValueError):
    """A source file does not have the shape the chunker expects."""


def load_handbook(path: Path = HANDBOOK_PATH) -> list[Chunk]:
    """One chunk per "## <clause id> <title>" section. Text before the first one is skipped."""
    sections: list[tuple[int, re.Match[str], list[str]]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        heading = _CLAUSE_HEADING.match(line)
        if heading:
            sections.append((number, heading, []))
        elif line.startswith("## "):
            raise CorpusError(f"{_rel(path)}:{number}: heading is not '## <clause id> <title>': {line!r}")
        elif sections:
            sections[-1][2].append(line)

    chunks = []
    for number, heading, body in sections:
        lines = [line for line in body if line.strip()]
        if not lines:
            raise CorpusError(f"{_rel(path)}:{number}: clause {heading['id']} has no metadata line")
        meta = _CLAUSE_META.match(lines[0].strip())
        if not meta:
            raise CorpusError(
                f"{_rel(path)}:{number}: clause {heading['id']} metadata must be "
                f"'effective: YYYY-MM-DD | superseded_by: <id or none>', got {lines[0]!r}"
            )
        text = " ".join(line.strip() for line in lines[1:])
        if not text:
            raise CorpusError(f"{_rel(path)}:{number}: clause {heading['id']} has no text")
        superseded_by = meta["superseded_by"]
        chunks.append(Chunk(
            chunk_id=heading["id"],
            customer_id=SHARED,
            text=text,
            source=_rel(path),
            clause_id=heading["id"],
            title=heading["title"].strip(),
            effective=meta["effective"],
            superseded_by=None if superseded_by == "none" else superseded_by,
        ))

    ids = [chunk.clause_id for chunk in chunks]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise CorpusError(f"{_rel(path)}: clause ids appear more than once: {repeated}")
    dangling = [c.clause_id for c in chunks if c.superseded_by and c.superseded_by not in ids]
    if dangling:
        raise CorpusError(f"{_rel(path)}: superseded_by names a clause that does not exist: {dangling}")
    return chunks


def load_member_notes(notes_dir: Path = NOTES_DIR) -> list[Chunk]:
    """One chunk per "- ..." line, labelled with the customer_id from the file's header."""
    chunks = []
    for path in sorted(notes_dir.glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        customer_id = _header_customer_id(path, lines)
        notes = [m["text"].strip() for m in map(_NOTE_LINE.match, lines) if m]
        if not notes:
            raise CorpusError(f"{_rel(path)}: no note lines starting with '- '")
        for n, text in enumerate(notes, start=1):
            chunks.append(Chunk(
                chunk_id=f"{customer_id}/note-{n}",
                customer_id=customer_id,
                text=text,
                source=_rel(path),
            ))
    return chunks


def load_corpus() -> list[Chunk]:
    """Handbook clauses first, then member notes."""
    return load_handbook() + load_member_notes()


def _header_customer_id(path: Path, lines: list[str]) -> str:
    for line in lines:
        if line.startswith("customer_id:"):
            fields = dict(
                part.split(":", 1) for part in line.split("|") if ":" in part
            )
            customer_id = fields["customer_id"].strip()
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", customer_id) or customer_id == SHARED:
                raise CorpusError(f"{_rel(path)}: invalid customer_id {customer_id!r}")
            return customer_id
    raise CorpusError(f"{_rel(path)}: no 'customer_id: ...' header line")


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)
