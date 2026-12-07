"""Try a question against the week 2 index and see what comes back.

  python scripts/search.py "Is a dermatologist covered?" --customer priya
  python scripts/search.py "What does clause 6.3 say?" --customer priya --mode all

Prints, for each mode: the top k chunk ids with their scores and the start of
their text, plus any superseded clause that was dropped (on stderr, as a log
line). Never calls Claude. Dense modes call OpenAI once per new question to
embed it (cached in index/query_cache.json); keyword mode needs no key.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from retrieval import MODES, MissingKeyError, default_index, retrieve  # noqa: E402

# Which per-step scores to show for each mode, in order.
_STEPS = {
    "keyword": ["bm25"],
    "dense": ["dense"],
    "hybrid": ["rrf", "bm25_rank", "dense_rank"],
    "hybrid_rerank": ["rerank", "rrf_rank", "bm25_rank", "dense_rank"],
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("query")
    parser.add_argument("--customer", required=True, help="the customer asking, e.g. priya")
    parser.add_argument("--mode", default="hybrid_rerank", choices=[*MODES, "all"])
    parser.add_argument("-k", type=int, default=5)
    parser.add_argument("--answer", action="store_true",
                        help="also draft the answer from the last mode's results (calls Claude "
                             "unless the evidence is missing or stale)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="  log: %(message)s")
    logging.getLogger("harbourline.retrieval").setLevel(logging.INFO)
    logging.getLogger("harbourline.answer").setLevel(logging.INFO)

    try:
        return _search(args)
    finally:
        if default_index.cache_info().currsize:
            default_index().close()


def _search(args: argparse.Namespace) -> int:
    modes = MODES if args.mode == "all" else (args.mode,)
    for mode in modes:
        print(f"\n== {mode} ==", flush=True)
        try:
            result = retrieve(args.query, args.customer, k=args.k, mode=mode)
        except MissingKeyError as exc:
            print(exc, file=sys.stderr)
            return 2
        sys.stderr.flush()
        print(f"query: {result.query!r}  customer: {result.customer_id}")
        print(f"searched {result.chunks_searched} chunks (shared + {result.customer_id}); "
              f"{result.chunks_excluded} other-customer chunks excluded before scoring")
        if result.old_rule_requested:
            print("the question asks about the old rule: superseded clauses kept")
        if not result.hits:
            print("no results")
        for hit in result.hits:
            steps = "  ".join(f"{name}={hit.scores[name]}" for name in _STEPS[mode] if name in hit.scores)
            print(f"  {hit.rank}. {hit.chunk_id:<18} {steps}")
            print(textwrap.indent(textwrap.shorten(hit.text, 100), "       "))
    if args.answer:
        return _answer(args, result)
    return 0


def _answer(args: argparse.Namespace, result) -> int:
    import json

    import anthropic

    from answer import AnswerFailed, AnswerTrace, answer

    print("\n== answer ==", flush=True)
    trace = AnswerTrace()
    try:
        out = answer(args.query, args.customer, result=result, trace=trace)
    except AnswerFailed as exc:
        print(f"no valid answer: {exc}", file=sys.stderr)
        return 1
    except anthropic.APIError as exc:
        print(f"API error: {exc}", file=sys.stderr)
        return 1
    sys.stderr.flush()
    print(json.dumps(out.model_dump(), indent=2, ensure_ascii=False))
    print(f"(Claude calls: {trace.model_calls}; stop: {trace.stop_reason})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
