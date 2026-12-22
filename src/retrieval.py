"""Week 2 retrieval: the keyword index, the vector index, and search.

Ingest and search share one definition of where the index lives, how text is
split into words for BM25, how text is embedded, and how chunks are stored.

retrieve(query, customer_id, k, mode) returns the top k chunks with their ids,
scores and text. In order, it:
  1. keeps only chunks whose customer_id is "shared" or the asker's, before
     any scoring (the other customers' chunks are never scored, by any method)
  2. ranks them: keyword (BM25), dense (embeddings), hybrid (Reciprocal Rank
     Fusion of both), or hybrid_rerank (a cross-encoder rescoring the fused list)
  3. drops superseded clauses unless the question asks about the old rule,
     and logs each one it dropped
  4. checks again that nothing from another customer got through

Nothing in this module calls Claude.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import uuid
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, Callable, Literal, Protocol, Sequence

from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import QdrantClient, models

from corpus import SHARED, Chunk

ROOT = Path(__file__).resolve().parents[1]
INDEX_DIR = ROOT / "index"
CHUNKS_PATH = INDEX_DIR / "chunks.jsonl"
MANIFEST_PATH = INDEX_DIR / "manifest.json"
QDRANT_PATH = INDEX_DIR / "qdrant"
QUERY_CACHE_PATH = INDEX_DIR / "query_cache.json"
COLLECTION = "harbourline"

Mode = Literal["keyword", "dense", "hybrid", "hybrid_rerank"]
MODES: tuple[Mode, ...] = ("keyword", "dense", "hybrid", "hybrid_rerank")
CANDIDATES = 20   # each list's top N that goes into fusion and reranking
RRF_K = 60        # Reciprocal Rank Fusion constant

log = logging.getLogger("harbourline.retrieval")

# Fixed namespace so a chunk id always maps to the same Qdrant point id.
_POINT_NAMESPACE = uuid.UUID("6f1c3a52-6a43-4c1e-9a55-0f6a1d6c2b10")


class RetrievalConfig(BaseSettings):
    """Week 2 settings, read from environment variables or .env at the repo root."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # A secret: pydantic shows it as '**********' if it is ever printed.
    openai_api_key: SecretStr | None = None
    embedding_model: str = "text-embedding-3-small"
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    # "Missing" cut-offs: a chunk counts as a match only if its score reaches
    # the cut-off for its scoring style. Unset until chosen from the Stage C eval.
    # Plain hybrid (RRF) scores only show order, so hybrid uses keyword OR dense.
    min_score_keyword: float | None = None
    min_score_dense: float | None = None
    min_score_rerank: float | None = None


# ---------------------------------------------------------------- keyword side

# Common words that carry no meaning for matching a question to a clause.
STOPWORDS = frozenset("""
a an the and or but if of to in on at by for from with as into about than then
is are was were be been being am do does did done have has had having
i me my mine we our you your he she it its they them their this that these those
what which who whom whose when where why how can could will would shall should may might must
any some each every all no so such there here just also very s t
""".split())

# A clause id or number ("6.3", "4.2a", "30") or a run of letters.
_TOKEN = re.compile(r"\d+(?:\.\d+)*[a-z]?|[a-z]+")


def tokenize(text: str) -> list[str]:
    """Split text into lower-case words for BM25.

    Keeps clause ids like "6.3" and "4.2a" whole, drops common words, and
    treats a simple plural as its singular ("claims" -> "claim").
    """
    words = []
    for word in _TOKEN.findall(text.lower()):
        if word in STOPWORDS:
            continue
        if word[0].isalpha() and len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return words


# ----------------------------------------------------------------- vector side


class Embedder(Protocol):
    model: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class MissingKeyError(RuntimeError):
    """OPENAI_API_KEY is not set."""


class OpenAIEmbedder:
    """Turns text into vectors with an OpenAI embedding model."""

    def __init__(self, config: RetrievalConfig):
        if config.openai_api_key is None:
            raise MissingKeyError(
                "No OpenAI key: set OPENAI_API_KEY in .env (copy .env.example to .env first)."
            )
        import openai  # imported here so offline tests never need it

        self.model = config.embedding_model
        self._client = openai.OpenAI(api_key=config.openai_api_key.get_secret_value())

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        response = self._client.embeddings.create(model=self.model, input=list(texts))
        return [item.embedding for item in sorted(response.data, key=lambda d: d.index)]


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, chunk_id))


def open_qdrant(path: Path = QDRANT_PATH) -> QdrantClient:
    """Qdrant in local mode: a folder on disk, no server, no Docker."""
    path.mkdir(parents=True, exist_ok=True)
    return QdrantClient(path=str(path))


def build_vector_index(client: QdrantClient, chunks: Sequence[Chunk], embedder: Embedder) -> int:
    """Embed every chunk and (re)create the Qdrant collection. Returns the vector size."""
    vectors = embedder.embed([chunk.search_text() for chunk in chunks])
    if len(vectors) != len(chunks):
        raise RuntimeError(f"asked for {len(chunks)} embeddings, got {len(vectors)}")
    size = len(vectors[0])

    if client.collection_exists(COLLECTION):
        client.delete_collection(COLLECTION)
    client.create_collection(
        COLLECTION,
        vectors_config=models.VectorParams(size=size, distance=models.Distance.COSINE),
    )
    # No payload indexes: local mode ignores them, and filtering 22 chunks needs none.
    client.upsert(
        COLLECTION,
        points=[
            models.PointStruct(id=point_id(chunk.chunk_id), vector=vector, payload=chunk.model_dump())
            for chunk, vector in zip(chunks, vectors)
        ],
        wait=True,
    )
    return size


# --------------------------------------------------------------- stored chunks


def write_chunks(chunks: Sequence[Chunk], path: Path = CHUNKS_PATH) -> None:
    """index/chunks.jsonl: every chunk with its BM25 words. The keyword index is built from it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as out:
        for chunk in chunks:
            row = chunk.model_dump() | {"tokens": tokenize(chunk.search_text())}
            out.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_chunks(path: Path = CHUNKS_PATH) -> list[tuple[Chunk, list[str]]]:
    """Chunks and their BM25 words, as ingest wrote them."""
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run python scripts/ingest.py first")
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        tokens = row.pop("tokens")
        rows.append((Chunk.model_validate(row), tokens))
    return rows


def write_manifest(chunks: Sequence[Chunk], embedder: Embedder, vector_size: int,
                   path: Path = MANIFEST_PATH) -> dict[str, Any]:
    manifest = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "embedding_model": embedder.model,
        "vector_size": vector_size,
        "collection": COLLECTION,
        "chunks": len(chunks),
        "handbook_clauses": sum(c.customer_id == "shared" for c in chunks),
        "member_notes": sum(c.customer_id != "shared" for c in chunks),
        "superseded": {c.chunk_id: c.superseded_by for c in chunks if c.is_superseded},
    }
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


# ====================================================================== search


class Hit(BaseModel):
    """One returned chunk. `score` is the score of the mode used; `scores` shows every step."""

    rank: int
    chunk_id: str
    clause_id: str | None
    customer_id: str
    title: str | None
    superseded_by: str | None
    score: float
    scores: dict[str, float | int]
    text: str


class DroppedChunk(BaseModel):
    """A superseded clause the ranking found but the filter removed."""

    chunk_id: str
    superseded_by: str
    rank: int       # where it would have been, counting from 1
    score: float
    scores: dict[str, float | int] = {}


class RetrievalResult(BaseModel):
    query: str
    customer_id: str
    mode: Mode
    k: int
    hits: list[Hit]
    dropped_superseded: list[DroppedChunk]
    old_rule_requested: bool
    chunks_searched: int    # chunks visible to this customer (shared + their own)
    chunks_excluded: int    # other customers' chunks, removed before any scoring

    @property
    def chunk_ids(self) -> list[str]:
        return [hit.chunk_id for hit in self.hits]


class AccessError(RuntimeError):
    """A chunk belonging to another customer reached the results. Must never happen."""


class Reranker(Protocol):
    def score(self, query: str, texts: Sequence[str]) -> list[float]: ...


class CrossEncoderReranker:
    """Local cross-encoder (sentence-transformers). Scores 0 to 1: how well a passage answers the query.

    The first use downloads the model from Hugging Face (about 90 MB); after
    that it runs offline. No key needed.
    """

    def __init__(self, model_name: str):
        import torch
        from sentence_transformers import CrossEncoder

        self.model_name = model_name
        try:  # use the downloaded copy, without checking Hugging Face for updates
            self._model = CrossEncoder(model_name, activation_fn=torch.nn.Sigmoid(),
                                       local_files_only=True)
        except OSError:  # first run: download it
            self._model = CrossEncoder(model_name, activation_fn=torch.nn.Sigmoid())

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        if not texts:
            return []
        scores = self._model.predict([(query, text) for text in texts], show_progress_bar=False)
        return [float(s) for s in scores]


class CachedEmbedder:
    """Remembers query embeddings in index/query_cache.json, so a rerun makes no API call.

    Each entry is keyed by a SHA-256 hash of "<embedding model>\n<text>", never by
    the text itself: in week 3 the text is the customer's email, and it must not
    sit on disk (week 4, case 25). A hash cannot be turned back into the text.
    An older cache keyed by the plain text is converted when it is opened: each
    key is replaced by its hash, the vectors are kept (no new embedding call),
    and the file is rewritten at once.
    """

    def __init__(self, make_inner: Callable[[], Embedder], model: str, path: Path | None):
        self._make_inner = make_inner
        self._inner: Embedder | None = None
        self.model = model
        self._path = path
        self._cache: dict[str, list[float]] = {}
        if path is not None and path.exists():
            stored = json.loads(path.read_text(encoding="utf-8"))
            self._cache = {key if _is_hash(key) else cache_key(key): vector for key, vector in stored.items()}
            if len(self._cache) != len(stored) or any(not _is_hash(key) for key in stored):
                self._save()

    def key(self, text: str) -> str:
        return cache_key(f"{self.model}\n{text}")

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        keys = [self.key(text) for text in texts]
        todo = [text for key, text in zip(keys, texts) if key not in self._cache]
        if todo:
            if self._inner is None:
                self._inner = self._make_inner()
            for text, vector in zip(todo, self._inner.embed(todo)):
                self._cache[self.key(text)] = vector
            self._save()
        return [self._cache[key] for key in keys]

    def _save(self) -> None:
        if self._path is not None:
            self._path.write_text(json.dumps(self._cache), encoding="utf-8")


_HASH = re.compile(r"^[0-9a-f]{64}$")


def cache_key(model_and_text: str) -> str:
    """The cache key for "<model>\n<text>": its SHA-256 hash, in hex."""
    return hashlib.sha256(model_and_text.encode("utf-8")).hexdigest()


def _is_hash(key: str) -> bool:
    return bool(_HASH.match(key))


class SearchIndex:
    """Everything retrieve() searches: the stored chunks, the vectors, and the scorers.

    The embedder and reranker are created on first use, so keyword search
    needs neither an OpenAI key nor the reranker model.
    """

    def __init__(
        self,
        chunks: Sequence[tuple[Chunk, list[str]]],
        qdrant: QdrantClient,
        make_embedder: Callable[[], Embedder],
        make_reranker: Callable[[], Reranker],
    ):
        self.chunks = list(chunks)
        self.by_id = {chunk.chunk_id: chunk for chunk, _ in self.chunks}
        self.qdrant = qdrant
        self._make_embedder = make_embedder
        self._make_reranker = make_reranker
        self._embedder: Embedder | None = None
        self._reranker: Reranker | None = None

    @classmethod
    def load(cls, config: RetrievalConfig | None = None) -> SearchIndex:
        """Open the index that scripts/ingest.py built."""
        config = config or RetrievalConfig()
        if not MANIFEST_PATH.exists():
            raise FileNotFoundError("index/ not found: run python scripts/ingest.py first")
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        if manifest["embedding_model"] != config.embedding_model:
            raise RuntimeError(
                f"index was built with {manifest['embedding_model']} but EMBEDDING_MODEL is "
                f"{config.embedding_model}: run python scripts/ingest.py again"
            )
        embedder = CachedEmbedder(lambda: OpenAIEmbedder(config), config.embedding_model, QUERY_CACHE_PATH)
        return cls(
            read_chunks(),
            open_qdrant(),
            make_embedder=lambda: embedder,
            make_reranker=lambda: CrossEncoderReranker(config.rerank_model),
        )

    def close(self) -> None:
        """Release the on-disk vector store (local Qdrant allows one user at a time)."""
        self.qdrant.close()

    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            self._embedder = self._make_embedder()
        return self._embedder

    @property
    def reranker(self) -> Reranker:
        if self._reranker is None:
            self._reranker = self._make_reranker()
        return self._reranker


@cache
def default_index() -> SearchIndex:
    return SearchIndex.load()


def retrieve(
    query: str,
    customer_id: str,
    k: int = 5,
    mode: Mode = "hybrid_rerank",
    *,
    include_superseded: bool | None = None,
    index: SearchIndex | None = None,
) -> RetrievalResult:
    """Search the chunks this customer may see. No model writes anything here.

    include_superseded: None (the default) keeps superseded clauses only when
    the question asks about the old rule; True or False forces it.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if k < 1:
        raise ValueError("k must be at least 1")
    if not customer_id or customer_id == SHARED:
        raise ValueError("customer_id must name the customer asking")
    index = index or default_index()
    allowed = {SHARED, customer_id}

    # 1. Customer filter, before any scoring.
    visible = [(chunk, tokens) for chunk, tokens in index.chunks if chunk.customer_id in allowed]

    # 2. Rank. Each entry: (chunk_id, score, {step: value}).
    if mode == "keyword":
        ranked = _keyword_ranking(query, visible)
    elif mode == "dense":
        ranked = _dense_ranking(query, allowed, index)
    else:
        fused = _rrf([_keyword_ranking(query, visible), _dense_ranking(query, allowed, index)])
        ranked = fused if mode == "hybrid" else _rerank(query, fused, index)

    # 3. Superseded filter, after ranking, so the drop can be logged with its rank.
    old_rule = asks_about_old_rule(query, index) if include_superseded is None else include_superseded
    hits: list[Hit] = []
    dropped: list[DroppedChunk] = []
    for rank, (chunk_id, score, steps) in enumerate(ranked, start=1):
        chunk = index.by_id[chunk_id]
        if chunk.is_superseded and not old_rule:
            dropped.append(DroppedChunk(chunk_id=chunk_id, superseded_by=chunk.superseded_by,
                                        rank=rank, score=score, scores=steps))
            log.info("dropped superseded %s (superseded_by %s; would have been rank %d, %s score %.4g)",
                     chunk_id, chunk.superseded_by, rank, mode, score)
            continue
        if len(hits) < k:
            hits.append(Hit(
                rank=len(hits) + 1, chunk_id=chunk_id, clause_id=chunk.clause_id,
                customer_id=chunk.customer_id, title=chunk.title,
                superseded_by=chunk.superseded_by, score=score, scores=steps, text=chunk.text,
            ))

    # 4. Safety check: nothing from another customer, whatever happened above.
    leaked = [c.chunk_id for c in [*hits, *dropped]
              if index.by_id[c.chunk_id].customer_id not in allowed]
    if leaked:
        raise AccessError(f"chunks from another customer reached the results: {leaked}")

    return RetrievalResult(
        query=query, customer_id=customer_id, mode=mode, k=k, hits=hits,
        dropped_superseded=dropped, old_rule_requested=old_rule,
        chunks_searched=len(visible), chunks_excluded=len(index.chunks) - len(visible),
    )


# ================================================================== cut-offs


def cutoffs(config: RetrievalConfig) -> dict[str, float | None]:
    """The "missing" cut-offs from .env, by scoring style."""
    return {"keyword": config.min_score_keyword, "dense": config.min_score_dense,
            "rerank": config.min_score_rerank}


def cutoff_is_set(mode: str, cut: dict[str, float | None]) -> bool:
    if mode == "hybrid":
        return cut["keyword"] is not None and cut["dense"] is not None
    return cut[{"keyword": "keyword", "dense": "dense", "hybrid_rerank": "rerank"}[mode]] is not None


def clears_cutoff(scores: dict[str, float | int], mode: str, cut: dict[str, float | None]) -> bool | None:
    """Does a chunk with these step scores reach the mode's cut-off? None if it is not set.

    Plain hybrid uses keyword OR dense, because RRF scores only show order.
    """
    if not cutoff_is_set(mode, cut):
        return None
    if mode == "keyword":
        return scores.get("bm25", 0.0) >= cut["keyword"]
    if mode == "dense":
        return scores.get("dense", 0.0) >= cut["dense"]
    if mode == "hybrid_rerank":
        return scores.get("rerank", 0.0) >= cut["rerank"]
    return scores.get("bm25", 0.0) >= cut["keyword"] or scores.get("dense", 0.0) >= cut["dense"]


# The question asks for the old rule only if it says so in so many words.
# "Last year" or "I was told before" is not enough: Priya's email says both.
_OLD_RULE_WORDS = re.compile(
    r"\b(old|older|previous|former|earlier|outdated|superseded|replaced)\s+"
    r"(rule|rules|clause|clauses|policy|version|wording)\b|\bsuperseded\b",
    re.IGNORECASE,
)


def asks_about_old_rule(query: str, index: SearchIndex) -> bool:
    """True if the query names a superseded clause by id ("clause 4.2", not 4.2a) or says "old rule"."""
    if _OLD_RULE_WORDS.search(query):
        return True
    for chunk, _ in index.chunks:
        if chunk.is_superseded and re.search(
            rf"(?<![\w.]){re.escape(chunk.chunk_id)}(?![a-z0-9]|\.\d)", query, re.IGNORECASE
        ):
            return True
    return False


Ranking = list[tuple[str, float, dict[str, float | int]]]


def _keyword_ranking(query: str, visible: Sequence[tuple[Chunk, list[str]]]) -> Ranking:
    """BM25 over the visible chunks only. Chunks sharing no word with the query are left out."""
    from rank_bm25 import BM25Okapi

    words = tokenize(query)
    if not visible or not words:
        return []
    # Built per query from the visible chunks, so other customers' words don't
    # even affect the word statistics.
    scores = BM25Okapi([tokens for _, tokens in visible]).get_scores(words)
    order = sorted(range(len(visible)), key=lambda i: -scores[i])  # stable: ties keep file order
    ranked: Ranking = []
    for i in order:
        if scores[i] <= 0:
            break
        chunk_id = visible[i][0].chunk_id
        ranked.append((chunk_id, float(scores[i]), {"bm25": round(float(scores[i]), 4),
                                                    "bm25_rank": len(ranked) + 1}))
    return ranked[:CANDIDATES]


def _dense_ranking(query: str, allowed: set[str], index: SearchIndex) -> Ranking:
    """Cosine similarity between the query and the visible chunks' vectors.

    Local Qdrant scores every stored vector and hides filtered ones afterwards,
    so instead we fetch only the visible chunks' vectors (the filter runs
    first) and score those ourselves.
    """
    points, _ = index.qdrant.scroll(
        COLLECTION,
        scroll_filter=models.Filter(must=[models.FieldCondition(
            key="customer_id", match=models.MatchAny(any=sorted(allowed)))]),
        limit=len(index.chunks) + 1,
        with_payload=["chunk_id", "customer_id"],
        with_vectors=True,
    )
    if any(p.payload["customer_id"] not in allowed for p in points):
        raise AccessError("the vector store returned another customer's chunk")
    (query_vector,) = index.embedder.embed([query])
    scored = [(p.payload["chunk_id"], _cosine(query_vector, p.vector)) for p in points]
    scored.sort(key=lambda item: -item[1])
    return [(chunk_id, score, {"dense": round(score, 4), "dense_rank": rank})
            for rank, (chunk_id, score) in enumerate(scored[:CANDIDATES], start=1)]


def _rrf(rankings: Sequence[Ranking]) -> Ranking:
    """Reciprocal Rank Fusion: each list adds 1 / (60 + rank). Uses each list's top 20."""
    total: dict[str, float] = {}
    steps: dict[str, dict[str, float | int]] = {}
    for ranking in rankings:
        for rank, (chunk_id, _, step) in enumerate(ranking[:CANDIDATES], start=1):
            total[chunk_id] = total.get(chunk_id, 0.0) + 1 / (RRF_K + rank)
            steps.setdefault(chunk_id, {}).update(step)
    order = sorted(total, key=lambda cid: -total[cid])  # stable: ties keep first-seen order
    return [(cid, total[cid], steps[cid] | {"rrf": round(total[cid], 6), "rrf_rank": rank})
            for rank, cid in enumerate(order, start=1)][:CANDIDATES]


def _rerank(query: str, fused: Ranking, index: SearchIndex) -> Ranking:
    """The cross-encoder rescores the fused top 20."""
    candidates = fused[:CANDIDATES]
    scores = index.reranker.score(query, [index.by_id[cid].search_text() for cid, _, _ in candidates])
    rescored = sorted(zip(candidates, scores), key=lambda item: -item[1])
    return [(cid, score, steps | {"rerank": float(f"{score:.4g}")}) for (cid, _, steps), score in rescored]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
