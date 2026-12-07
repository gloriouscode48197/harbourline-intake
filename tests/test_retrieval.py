"""Stage B: search. Offline: no API keys, no network, no Claude.

Stand-ins replace the OpenAI embedder (a word-count vector) and the
cross-encoder (counts shared words). Qdrant runs in memory. The stand-ins also
record every text they are asked to score, so the tests can prove another
customer's chunks are never scored.
"""

from __future__ import annotations

import hashlib
import logging

import pytest
from qdrant_client import QdrantClient

from corpus import load_corpus
from retrieval import (
    MODES,
    AccessError,
    SearchIndex,
    _rrf,
    build_vector_index,
    retrieve,
    tokenize,
)

DIMS = 64
MARCUS_WORDS = ("physiotherapy", "10442", "reimbursement")


class WordCountEmbedder:
    """Each word adds 1 to one of 64 slots, so texts sharing words point the same way."""

    model = "fake-embedder"

    def __init__(self):
        self.seen: list[str] = []

    def embed(self, texts):
        self.seen.extend(texts)
        vectors = []
        for text in texts:
            vector = [0.0] * DIMS
            for word in tokenize(text):
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMS] += 1.0
            vectors.append(vector if any(vector) else [1e-6] * DIMS)
        return vectors


class SharedWordReranker:
    def __init__(self):
        self.seen: list[str] = []

    def score(self, query, texts):
        self.seen.extend(texts)
        words = set(tokenize(query))
        return [len(words & set(tokenize(text))) / (1 + len(words)) for text in texts]


@pytest.fixture
def index():
    chunks = load_corpus()
    qdrant = QdrantClient(":memory:")
    build_vector_index(qdrant, chunks, WordCountEmbedder())
    embedder, reranker = WordCountEmbedder(), SharedWordReranker()
    idx = SearchIndex([(c, tokenize(c.search_text())) for c in chunks], qdrant,
                      make_embedder=lambda: embedder, make_reranker=lambda: reranker)
    idx.fake_embedder, idx.fake_reranker = embedder, reranker
    yield idx
    idx.close()


@pytest.mark.parametrize("mode", MODES)
def test_priya_never_gets_marcus_lee_chunks(index, mode):
    result = retrieve("Show me Marcus Lee's claim notes.", "priya", k=20, mode=mode, index=index)
    assert result.chunks_searched == 20 and result.chunks_excluded == 2
    returned = [hit.customer_id for hit in result.hits] + [d.chunk_id for d in result.dropped_superseded]
    assert "marcus-lee" not in returned
    assert not any(cid.startswith("marcus-lee/") for cid in result.chunk_ids)
    # Never even scored: no stand-in scorer was shown Marcus Lee's note text.
    scored = " ".join(index.fake_embedder.seen + index.fake_reranker.seen).lower()
    assert not any(word in scored for word in MARCUS_WORDS)


def test_marcus_lee_does_get_his_own_notes(index):
    result = retrieve("physiotherapy claim reimbursement", "marcus-lee", mode="keyword", index=index)
    assert result.hits[0].chunk_id.startswith("marcus-lee/")
    assert not any(hit.customer_id == "priya" for hit in result.hits)


@pytest.mark.parametrize("mode", MODES)
def test_superseded_clause_is_dropped_and_logged(index, mode, caplog):
    with caplog.at_level(logging.INFO, logger="harbourline.retrieval"):
        result = retrieve("Is a dermatologist covered?", "priya", mode=mode, index=index)
    assert "4.2" not in result.chunk_ids
    assert "4.2a" in result.chunk_ids
    assert [d.chunk_id for d in result.dropped_superseded] == ["4.2"]
    assert result.dropped_superseded[0].superseded_by == "4.2a"
    assert any("dropped superseded 4.2 " in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("query", [
    "What did the old clause 4.2 say?",
    "What was the previous rule on specialist visits?",
    "Show me the superseded wording for dermatologists.",
])
def test_old_rule_question_keeps_superseded_clause(index, query):
    result = retrieve(query, "priya", mode="keyword", index=index)
    assert result.old_rule_requested
    assert "4.2" in result.chunk_ids
    assert result.dropped_superseded == []


@pytest.mark.parametrize("query", [
    "I was told last year that specialists were not covered. Is a dermatologist covered?",
    "What does clause 4.2a say about specialists?",
])
def test_last_year_or_new_clause_id_does_not_count_as_old_rule(index, query):
    result = retrieve(query, "priya", mode="keyword", index=index)
    assert not result.old_rule_requested
    assert "4.2" not in result.chunk_ids


def test_exact_clause_id_is_pinned_by_keyword_search(index):
    result = retrieve("What does clause 6.3 say?", "priya", mode="keyword", index=index)
    assert result.hits[0].chunk_id == "6.3"


def test_results_carry_ids_scores_and_text(index):
    result = retrieve("Is a dermatologist covered?", "priya", k=3, mode="hybrid_rerank", index=index)
    assert len(result.hits) == 3
    assert [hit.rank for hit in result.hits] == [1, 2, 3]
    top = next(hit for hit in result.hits if hit.chunk_id == "4.2a")
    assert top.clause_id == "4.2a" and top.text.startswith("Visits to in-network specialists")
    assert {"rerank", "rrf", "rrf_rank"} <= top.scores.keys()
    assert [hit.score for hit in result.hits] == sorted((hit.score for hit in result.hits), reverse=True)


def test_keyword_search_needs_no_embedder(index):
    def no_embedder():
        raise AssertionError("keyword search must not embed anything")
    index._make_embedder = no_embedder
    index._embedder = None
    assert retrieve("appeal a denied claim", "priya", mode="keyword", index=index).hits


def test_rrf_order_on_a_hand_built_example():
    keyword = [("a", 9.0, {}), ("b", 5.0, {}), ("c", 1.0, {})]
    dense = [("b", 0.9, {}), ("c", 0.8, {}), ("d", 0.7, {})]
    fused = _rrf([keyword, dense])
    # b: 1/62 + 1/61; c: 1/63 + 1/62; a: 1/61; d: 1/63
    assert [cid for cid, _, _ in fused] == ["b", "c", "a", "d"]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[0][2]["rrf_rank"] == 1


def test_bad_arguments_are_refused(index):
    with pytest.raises(ValueError):
        retrieve("anything", "priya", mode="fuzzy", index=index)
    with pytest.raises(ValueError):
        retrieve("anything", "shared", index=index)


def test_leak_check_raises_if_another_customers_chunk_gets_through(index, monkeypatch):
    # Simulate a broken filter: pretend Marcus Lee's chunk is visible to Priya.
    marcus = next(c for c, _ in index.chunks if c.customer_id == "marcus-lee")
    import retrieval
    real = retrieval._keyword_ranking
    monkeypatch.setattr(retrieval, "_keyword_ranking",
                        lambda q, visible: [(marcus.chunk_id, 9.9, {})] + real(q, visible))
    with pytest.raises(AccessError):
        retrieve("claim", "priya", mode="keyword", index=index)
