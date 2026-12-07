"""Week 2 retrieval: the keyword index, the vector index, and (Stage B) search.

Stage A pieces live here so ingest and search share one definition of:
where the index is stored, how text is split into words for BM25, how text is
embedded, and how chunks are written to Qdrant.

Nothing in this module calls Claude.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, Sequence

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import QdrantClient, models

from corpus import Chunk

ROOT = Path(__file__).resolve().parents[1]
INDEX_DIR = ROOT / "index"
CHUNKS_PATH = INDEX_DIR / "chunks.jsonl"
MANIFEST_PATH = INDEX_DIR / "manifest.json"
QDRANT_PATH = INDEX_DIR / "qdrant"
COLLECTION = "harbourline"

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
