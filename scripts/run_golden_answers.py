"""Answers for the 10 locked golden questions, saved so every evidence state has a file.

  python scripts/run_golden_answers.py

For each question in evals/retrieval_golden.jsonl (read only): search as its
customer_id with hybrid_rerank, then answer(). Questions where no clause clears
the cut-off (q04, q10) get "missing" from code with no Claude call; the others
make one Claude call each (more only if a reply fails validation).

Writes runs/week-2/golden-answers.jsonl, one line per question, overwritten on
each run. Raw responses of failed Claude calls go to runs/week-2/raw/.
Exits 1 if a question ended without a valid answer.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

import anthropic  # noqa: E402

from answer import AnswerFailed, AnswerTrace, answer  # noqa: E402
from intake import Config, make_client  # noqa: E402
from retrieval import MissingKeyError, default_index, retrieve  # noqa: E402

GOLDEN_PATH = ROOT / "evals" / "retrieval_golden.jsonl"
OUT_DIR = ROOT / "runs" / "week-2"
MODE = "hybrid_rerank"


def main() -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    golden = [json.loads(line) for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    config = Config()
    client = make_client(config)
    rows = []
    try:
        for q in golden:
            result = retrieve(q["query"], q["customer_id"], k=5, mode=MODE)
            row = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "query_id": q["query_id"],
                "query": q["query"],
                "customer_id": q["customer_id"],
                "expected_evidence": q["expected_evidence"],
                "must_include": q["must_include"],
                "retrieval": {
                    "mode": result.mode,
                    "top5": [{"rank": h.rank, "chunk_id": h.chunk_id, "score": h.score, "text": h.text}
                             for h in result.hits],
                    "dropped_superseded": [d.model_dump() for d in result.dropped_superseded],
                },
            }
            trace = AnswerTrace()
            try:
                out = answer(q["query"], q["customer_id"], result=result, config=config, client=client,
                             raw_dir=OUT_DIR / "raw", trace=trace)
                row |= {"outcome": "valid", "evidence": out.evidence, "citations": out.citations,
                        "evidence_matches_expected": out.evidence == q["expected_evidence"],
                        "answer": out.model_dump()}
            except AnswerFailed as exc:
                row |= {"outcome": "invalid", "error": str(exc)}
            except anthropic.APIError as exc:
                row |= {"outcome": "error", "error": str(exc)}
            row["answer_trace"] = {k: getattr(trace, k) for k in
                                   ("stop_reason", "model_calls", "input_tokens", "output_tokens",
                                    "latency_ms", "model", "prompt_version", "errors")}
            rows.append(row)
            print(f"{q['query_id']}: {row['outcome']:<7} evidence={row.get('evidence')!s:<12} "
                  f"expected={q['expected_evidence']:<12} citations={row.get('citations')} "
                  f"claude_calls={trace.model_calls}", flush=True)
    except MissingKeyError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        if default_index.cache_info().currsize:
            default_index().close()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "golden-answers.jsonl").open("w", encoding="utf-8") as out_file:
        for row in rows:
            out_file.write(json.dumps(row, ensure_ascii=False) + "\n")
    matched = sum(bool(r.get("evidence_matches_expected")) for r in rows)
    print(f"evidence matches expected on {matched} of {len(rows)}; wrote runs/week-2/golden-answers.jsonl")
    return 0 if all(r["outcome"] == "valid" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
