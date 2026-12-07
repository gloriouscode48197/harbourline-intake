"""Stage A: chunking and index building. Offline: no API keys, no network.

A stand-in embedder replaces OpenAI, and Qdrant runs in memory.
"""

from __future__ import annotations

import hashlib

import pytest
from qdrant_client import QdrantClient, models

from corpus import CorpusError, load_corpus, load_handbook, load_member_notes
from retrieval import COLLECTION, build_vector_index, read_chunks, tokenize, write_chunks


class FakeEmbedder:
    """Deterministic 8-number vectors from a hash of the text. Not meaningful, just stable."""

    model = "fake-embedder"

    def embed(self, texts):
        return [[b / 255 for b in hashlib.sha256(t.encode()).digest()[:8]] for t in texts]


def test_corpus_has_22_chunks():
    chunks = load_corpus()
    assert len(chunks) == 22
    assert sum(c.customer_id == "shared" for c in chunks) == 18
    assert len({c.chunk_id for c in chunks}) == 22


def test_clause_42_is_kept_and_marked_superseded():
    clauses = {c.chunk_id: c for c in load_handbook()}
    old, new = clauses["4.2"], clauses["4.2a"]
    assert old.superseded_by == "4.2a" and old.is_superseded
    assert old.effective == "2025-01-01"
    assert old.text == "Visits to specialists, such as dermatologists and cardiologists, are not covered."
    assert new.superseded_by is None and not new.is_superseded
    assert [c.chunk_id for c in clauses.values() if c.is_superseded] == ["4.2"]


def test_clause_fields():
    clause = {c.chunk_id: c for c in load_handbook()}["6.3"]
    assert clause.clause_id == "6.3"
    assert clause.title == "Appeals"
    assert clause.customer_id == "shared"
    assert clause.text.startswith("A member can appeal a denied claim within 60 days")
    assert clause.search_text().startswith("6.3 Appeals\n")


def test_member_notes_are_labelled_and_carry_no_customer_fields():
    notes = load_member_notes()
    assert [n.chunk_id for n in notes] == [
        "marcus-lee/note-1", "marcus-lee/note-2", "priya/note-1", "priya/note-2",
    ]
    assert {n.chunk_id: n.customer_id for n in notes} == {
        "marcus-lee/note-1": "marcus-lee", "marcus-lee/note-2": "marcus-lee",
        "priya/note-1": "priya", "priya/note-2": "priya",
    }
    for note in notes:
        assert note.clause_id is None and note.superseded_by is None
        # The header's policy number and plan never become chunk text.
        assert "HM-" not in note.text and "plan:" not in note.text


def test_bad_metadata_line_is_rejected(tmp_path):
    bad = tmp_path / "handbook.md"
    bad.write_text("## 9.9 Broken\neffective: soon\n\nSome text.\n", encoding="utf-8")
    with pytest.raises(CorpusError, match="metadata"):
        load_handbook(bad)


def test_tokenize_keeps_clause_ids_whole():
    assert tokenize("What does clause 6.3 say?") == ["clause", "6.3", "say"]
    assert "4.2a" in tokenize("4.2a Specialist visits")
    assert tokenize("Harbourline decides most claims") == ["harbourline", "decide", "most", "claim"]


def test_chunks_file_round_trips(tmp_path):
    chunks = load_corpus()
    path = tmp_path / "chunks.jsonl"
    write_chunks(chunks, path)
    stored = read_chunks(path)
    assert [c for c, _ in stored] == chunks
    assert all(tokens for _, tokens in stored)


def test_vector_index_holds_every_chunk_with_its_labels():
    chunks = load_corpus()
    client = QdrantClient(":memory:")
    size = build_vector_index(client, chunks, FakeEmbedder())
    assert size == 8
    assert client.count(COLLECTION, exact=True).count == 22

    def ids_for(customer_id):
        points, _ = client.scroll(
            COLLECTION,
            scroll_filter=models.Filter(must=[models.FieldCondition(
                key="customer_id", match=models.MatchValue(value=customer_id))]),
            limit=100,
        )
        return sorted(p.payload["chunk_id"] for p in points)

    assert ids_for("marcus-lee") == ["marcus-lee/note-1", "marcus-lee/note-2"]
    assert len(ids_for("shared")) == 18

    # Rebuilding replaces the collection instead of adding duplicates.
    build_vector_index(client, chunks, FakeEmbedder())
    assert client.count(COLLECTION, exact=True).count == 22
