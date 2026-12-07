"""Build the week 2 search index from data/handbook.md and data/member-notes/*.md.

Writes, under index/ (git ignores it; rerun this script to rebuild):
  index/chunks.jsonl   every chunk with its BM25 words (the keyword index source)
  index/qdrant/        the vector index (Qdrant local mode, no Docker)
  index/manifest.json  what was built, with which embedding model

Calls the OpenAI embeddings API once. Never calls Claude. Never prints the key.
Exits 2 if OPENAI_API_KEY is missing.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rank_bm25 import BM25Okapi  # noqa: E402

from corpus import load_corpus  # noqa: E402
from retrieval import (  # noqa: E402
    CHUNKS_PATH,
    COLLECTION,
    MANIFEST_PATH,
    QDRANT_PATH,
    MissingKeyError,
    OpenAIEmbedder,
    RetrievalConfig,
    build_vector_index,
    open_qdrant,
    read_chunks,
    write_chunks,
    write_manifest,
)


def main() -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr,
                        format="%(levelname)s %(name)s: %(message)s")

    chunks = load_corpus()

    try:
        embedder = OpenAIEmbedder(RetrievalConfig())
    except MissingKeyError as exc:
        print(exc, file=sys.stderr)
        return 2

    # Keyword index: store every chunk with its words, then check BM25 builds from the file.
    write_chunks(chunks)
    stored = read_chunks()
    BM25Okapi([tokens for _, tokens in stored])

    # Vector index: same chunks, same order.
    client = open_qdrant()
    try:
        vector_size = build_vector_index(client, chunks, embedder)
        vectors_stored = client.count(COLLECTION, exact=True).count
    finally:
        client.close()
    if vectors_stored != len(chunks):
        print(f"vector index holds {vectors_stored} chunks, expected {len(chunks)}", file=sys.stderr)
        return 1

    manifest = write_manifest(chunks, embedder, vector_size)

    print(f"{manifest['chunks']} chunks ({manifest['handbook_clauses']} handbook clauses, "
          f"{manifest['member_notes']} member notes)")
    for old, new in manifest["superseded"].items():
        print(f"kept {old} in the index, marked superseded_by {new}")
    customers = sorted({c.customer_id for c in chunks if c.customer_id != "shared"})
    print(f"member notes for: {', '.join(customers)}")
    print(f"keyword index: {_rel(CHUNKS_PATH)} ({len(stored)} chunks)")
    print(f"vector index:  {_rel(QDRANT_PATH)} ({vectors_stored} vectors, "
          f"{vector_size} dimensions, {embedder.model})")
    print(f"manifest:      {_rel(MANIFEST_PATH)}")
    return 0


def _rel(path: Path) -> str:
    return str(path.relative_to(ROOT))


if __name__ == "__main__":
    sys.exit(main())
