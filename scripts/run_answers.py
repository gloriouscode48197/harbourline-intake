"""Week 2 answers for the week 1 coverage emails: priya.txt and bilingual.txt.

  python scripts/run_answers.py

For each email:
  1. week 1 intake (src/intake.py, unchanged) classifies it
  2. if it is a coverage email, search the handbook as that customer
     (subject + body, without the From/Subject header lines, is the query)
  3. answer(): evidence state, citations and a draft reply

Writes runs/week-2/answers.jsonl, one line per email, overwritten on each run.
Raw responses of failed Claude calls go to runs/week-2/raw/. Never touches
runs/week-1/. Exits 1 if an email ended without a valid intake or answer.

Customer ids: priya.txt is Priya (customer_id priya, who has member notes);
bilingual.txt is Lucia (customer_id lucia, no notes on file, so her search sees
shared handbook clauses only). In production the id would come from the
identified sender.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

import anthropic  # noqa: E402

from answer import AnswerFailed, AnswerTrace, answer  # noqa: E402
from intake import Config, IntakeFailed, RunTrace, make_client, run  # noqa: E402
from retrieval import MissingKeyError, default_index, retrieve  # noqa: E402

EMAILS = {"priya.txt": "priya", "bilingual.txt": "lucia"}
EMAILS_DIR = ROOT / "data" / "emails"
OUT_DIR = ROOT / "runs" / "week-2"
MODE = "hybrid_rerank"


def email_query(email: str) -> str:
    """Subject and body, without the From:/Subject: header lines."""
    head, _, body = email.partition("\n\n")
    subject = next((line.split(":", 1)[1].strip() for line in head.splitlines()
                    if line.lower().startswith("subject:")), "")
    return "\n\n".join(part for part in (subject, body.strip()) if part)


def trace_summary(trace: RunTrace | AnswerTrace) -> dict[str, Any]:
    return {key: getattr(trace, key) for key in
            ("stop_reason", "model_calls", "input_tokens", "output_tokens", "latency_ms",
             "model", "prompt_version", "errors")}


def process(name: str, customer_id: str, config: Config, client: Any) -> dict[str, Any]:
    email = (EMAILS_DIR / name).read_text(encoding="utf-8")
    row: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "file": name, "customer_id": customer_id}

    intake_trace = RunTrace()
    try:
        intake = run(email, config=config, client=client, raw_dir=OUT_DIR / "raw", trace=intake_trace)
    except IntakeFailed as exc:
        return row | {"outcome": "invalid", "error": f"intake: {exc}",
                      "intake_trace": trace_summary(intake_trace)}
    row |= {"intake": intake.model_dump(), "intake_trace": trace_summary(intake_trace)}
    if intake.category != "coverage":
        return row | {"outcome": "skipped", "reason": f"category is {intake.category}, not coverage"}

    query = email_query(email)
    result = retrieve(query, customer_id, k=5, mode=MODE)
    row |= {
        "query": query,
        "retrieval": {
            "mode": result.mode,
            "chunks_searched": result.chunks_searched,
            "chunks_excluded": result.chunks_excluded,
            "old_rule_requested": result.old_rule_requested,
            "top5": [{"rank": h.rank, "chunk_id": h.chunk_id, "score": h.score, "scores": h.scores,
                      "text": h.text} for h in result.hits],
            "dropped_superseded": [d.model_dump() for d in result.dropped_superseded],
        },
    }

    answer_trace = AnswerTrace()
    try:
        out = answer(query, customer_id, result=result, config=config, client=client,
                     raw_dir=OUT_DIR / "raw", trace=answer_trace)
    except AnswerFailed as exc:
        return row | {"outcome": "invalid", "error": f"answer: {exc}",
                      "answer_trace": trace_summary(answer_trace)}
    return row | {"outcome": "valid", "answer": out.model_dump(), "answer_trace": trace_summary(answer_trace)}


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "sentence_transformers", "transformers", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    config = Config()
    client = make_client(config)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    try:
        for name, customer_id in EMAILS.items():
            try:
                row = process(name, customer_id, config, client)
            except MissingKeyError as exc:
                print(exc, file=sys.stderr)
                return 2
            except TypeError as exc:
                if "authentication" not in str(exc):
                    raise
                print("No API credentials: set ANTHROPIC_API_KEY in .env.", file=sys.stderr)
                return 2
            except anthropic.APIError as exc:
                logging.error("%s: API error: %s", name, exc)
                row = {"file": name, "customer_id": customer_id, "outcome": "error", "error": str(exc)}
            rows.append(row)
            a = row.get("answer") or {}
            print(f"{name}: {row['outcome']}  evidence={a.get('evidence')}  citations={a.get('citations')}",
                  flush=True)
    finally:
        if default_index.cache_info().currsize:
            default_index().close()

    with (OUT_DIR / "answers.jsonl").open("w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print("wrote runs/week-2/answers.jsonl")
    return 0 if all(row["outcome"] in ("valid", "skipped") for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
