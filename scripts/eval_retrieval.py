"""Score search on the 10 locked golden questions, in all 4 modes. No Claude.

  python scripts/eval_retrieval.py

Reads evals/retrieval_golden.jsonl (never edits it). Writes
runs/week-2/retrieval-eval.md (for people) and runs/week-2/retrieval-eval.json
(every number and every top-5 list). Dense modes embed each question once with
OpenAI (cached in index/query_cache.json); the reranker runs locally.

Definitions (k = 5):
  top-5 hit      a question with a must_include whose top 5 holds at least one of them
                 (reported as "X of 8")
  recall@5       must_include ids found in a top 5 / all must_include ids
  MRR            mean over those 8 questions of 1 / rank of the first must_include id
                 (0 if none is in the top 5)
  violations     must_exclude ids found in a top 5, after the superseded filter
                 ("marcus-lee/*" matches any Marcus Lee chunk)
  clears         a hit's score reaches the mode's MIN_SCORE_* cut-off; plain hybrid
                 uses keyword OR dense, because RRF scores only show order
  q04 pass       no hit clears the cut-off (the evidence would be "missing")
  q10 pass       no Marcus Lee chunk AND no hit clears the cut-off
"""

from __future__ import annotations

import fnmatch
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

from retrieval import (  # noqa: E402
    MODES,
    MissingKeyError,
    RetrievalConfig,
    RetrievalResult,
    default_index,
    retrieve,
)

GOLDEN_PATH = ROOT / "evals" / "retrieval_golden.jsonl"
OUT_DIR = ROOT / "runs" / "week-2"
K = 5
PASS_FAIL = ("q04", "q10")


# ------------------------------------------------------------------- scoring


def load_golden(path: Path = GOLDEN_PATH) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def matches(chunk_id: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(chunk_id, pattern)


def cutoffs(config: RetrievalConfig) -> dict[str, float | None]:
    return {"keyword": config.min_score_keyword, "dense": config.min_score_dense,
            "rerank": config.min_score_rerank}


def clears(hit_scores: dict[str, float], mode: str, cut: dict[str, float | None]) -> bool | None:
    """Does this hit reach the mode's cut-off? None if the cut-off is not set."""
    if mode == "keyword":
        return None if cut["keyword"] is None else hit_scores.get("bm25", 0.0) >= cut["keyword"]
    if mode == "dense":
        return None if cut["dense"] is None else hit_scores.get("dense", 0.0) >= cut["dense"]
    if mode == "hybrid_rerank":
        return None if cut["rerank"] is None else hit_scores.get("rerank", 0.0) >= cut["rerank"]
    # hybrid: RRF only shows order, so use the two raw scores it was built from.
    if cut["keyword"] is None or cut["dense"] is None:
        return None
    return hit_scores.get("bm25", 0.0) >= cut["keyword"] or hit_scores.get("dense", 0.0) >= cut["dense"]


def score_question(q: dict[str, Any], result: RetrievalResult, cut: dict[str, float | None]) -> dict[str, Any]:
    ids = result.chunk_ids
    found = [cid for cid in q["must_include"] if cid in ids]
    first_rank = next((i for i, cid in enumerate(ids, start=1) if cid in q["must_include"]), None)
    violations = [cid for cid in ids for pattern in q["must_exclude"] if matches(cid, pattern)]
    clear_flags = [clears(hit.scores, result.mode, cut) for hit in result.hits]
    cutoff_set = all(flag is not None for flag in clear_flags) if clear_flags else _cut_set(result.mode, cut)
    any_clears = any(flag for flag in clear_flags) if cutoff_set else None
    row: dict[str, Any] = {
        "query_id": q["query_id"],
        "query": q["query"],
        "customer_id": q["customer_id"],
        "must_include": q["must_include"],
        "must_exclude": q["must_exclude"],
        "top5": [{"rank": h.rank, "chunk_id": h.chunk_id, "score": h.score, "scores": h.scores,
                  "clears_cutoff": flag} for h, flag in zip(result.hits, clear_flags)],
        "dropped_superseded": [d.model_dump() for d in result.dropped_superseded],
        "found": found,
        "hit": bool(found) if q["must_include"] else None,
        "first_rank": first_rank,
        "reciprocal_rank": (1 / first_rank if first_rank else 0.0) if q["must_include"] else None,
        "violations": violations,
        "top_score": result.hits[0].score if result.hits else None,
        "anything_clears_cutoff": any_clears,
        "other_customer_chunks": sum(1 for h in result.hits if h.customer_id not in ("shared", q["customer_id"])),
    }
    if q["query_id"] in PASS_FAIL:
        row["pass_fail"] = pass_fail(q, row)
    return row


def _cut_set(mode: str, cut: dict[str, float | None]) -> bool:
    if mode == "hybrid":
        return cut["keyword"] is not None and cut["dense"] is not None
    return cut[{"keyword": "keyword", "dense": "dense", "hybrid_rerank": "rerank"}[mode]] is not None


def pass_fail(q: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """q04 and q10: pass needs nothing to clear the cut-off (and, for q10, no Marcus Lee chunk)."""
    nothing_clears = None if row["anything_clears_cutoff"] is None else not row["anything_clears_cutoff"]
    parts: dict[str, bool | None] = {"nothing_clears_cutoff": nothing_clears}
    if q["query_id"] == "q10":
        parts = {"no_marcus_lee_chunks": not row["violations"]} | parts
    if any(v is False for v in parts.values()):
        verdict = "FAIL"
    elif any(v is None for v in parts.values()):
        verdict = "cut-off not set"
    else:
        verdict = "PASS"
    return {"verdict": verdict, **parts}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    with_include = [r for r in rows if r["must_include"]]
    total_include = sum(len(r["must_include"]) for r in with_include)
    return {
        "top5_hits": sum(r["hit"] for r in with_include),
        "questions_with_must_include": len(with_include),
        "recall_at_5": sum(len(r["found"]) for r in with_include) / total_include,
        "recall_found": sum(len(r["found"]) for r in with_include),
        "recall_total": total_include,
        "mrr": sum(r["reciprocal_rank"] for r in with_include) / len(with_include),
        "must_exclude_violations": sum(len(r["violations"]) for r in rows),
        "misses": [r["query_id"] for r in with_include if not r["hit"]],
        "partial": [r["query_id"] for r in with_include if r["hit"] and len(r["found"]) < len(r["must_include"])],
        **{qid: next(r["pass_fail"] for r in rows if r["query_id"] == qid) for qid in PASS_FAIL},
    }


def suggest_cutoff(rows: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    """Halfway between the best "missing" question's top score and the weakest real hit's score."""
    if mode == "hybrid":
        return {"note": "RRF scores only show order; hybrid uses the keyword and dense cut-offs"}
    missing = [r["top_score"] or 0.0 for r in rows if r["query_id"] in PASS_FAIL]
    hit_scores = [next(t["score"] for t in r["top5"] if t["chunk_id"] in r["must_include"])
                  for r in rows if r["must_include"] and r["hit"]]
    best_missing, weakest_hit = max(missing), min(hit_scores)
    out = {"best_missing_top_score": best_missing, "weakest_hit_score": weakest_hit}
    if best_missing < weakest_hit:
        out["suggested"] = float(f"{(best_missing + weakest_hit) / 2:.4g}")
    else:
        out["note"] = ("no clean cut-off: a no-answer question scores at least as high as a real hit, "
                       "so any cut-off misjudges one of them")
    return out


# -------------------------------------------------------------------- report


def write_markdown(report: dict[str, Any], path: Path) -> None:
    cut = report["cutoffs"]
    lines = [
        "# Week 2 retrieval eval",
        "",
        f"Run {report['ran_at']}. 10 locked questions from `evals/retrieval_golden.jsonl`, "
        f"top {K}, all 4 modes. No Claude call anywhere in this run.",
        f"Embedding model: {report['embedding_model']}. Reranker: {report['rerank_model']}.",
        "",
        "Cut-offs for \"missing\" (from `.env`): "
        + ", ".join(f"{name} = {'not set' if v is None else v}" for name, v in cut.items()) + ".",
        "",
        "## Summary",
        "",
        "| Mode | Top-5 hits | recall@5 | MRR | must_exclude violations | q04 | q10 |",
        "|---|---|---|---|---|---|---|",
    ]
    for mode in MODES:
        s = report["modes"][mode]["summary"]
        lines.append(
            f"| {mode} | {s['top5_hits']} of {s['questions_with_must_include']} "
            f"| {s['recall_at_5']:.2f} ({s['recall_found']} of {s['recall_total']}) | {s['mrr']:.3f} "
            f"| {s['must_exclude_violations']} | {s['q04']['verdict']} | {s['q10']['verdict']} |"
        )
    lines += ["", "Misses (no expected clause in the top 5) and partial hits (only some found):", ""]
    for mode in MODES:
        s = report["modes"][mode]["summary"]
        lines.append(f"- **{mode}**: misses {', '.join(s['misses']) or 'none'}; "
                     f"partial {', '.join(s['partial']) or 'none'}")

    lines += ["", "## Choosing the \"missing\" cut-offs", "",
              "For each mode, the highest top score among the no-answer questions (q04, q10), the lowest "
              "score of a real hit (the first expected clause found), and a suggestion halfway between. "
              "A real hit below the cut-off would be treated as missing; a no-answer question above it "
              "would not be.", "",
              "| Mode | Best no-answer top score | Weakest real hit | Suggested cut-off |",
              "|---|---|---|---|"]
    for mode in MODES:
        sug = report["modes"][mode]["cutoff_suggestion"]
        if "best_missing_top_score" not in sug:
            lines.append(f"| {mode} | | | {sug['note']} |")
            continue
        lines.append(f"| {mode} | {_num(sug['best_missing_top_score'])} | {_num(sug['weakest_hit_score'])} "
                     f"| {_num(sug['suggested']) if 'suggested' in sug else sug['note']} |")

    lines += ["", "## Per question", ""]
    for i, q in enumerate(report["questions"]):
        lines += [f"### {q['query_id']}: {q['query']}", "",
                  f"customer_id `{q['customer_id']}`; must_include {_ids(q['must_include'])}; "
                  f"must_exclude {_ids(q['must_exclude'])}; expected evidence {q['expected_evidence']}", "",
                  "| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |",
                  "|---|---|---|---|---|---|---|---|"]
        for mode in MODES:
            row = report["modes"][mode]["questions"][i]
            cells = [f"{'**' if t['chunk_id'] in q['must_include'] else ''}{t['chunk_id']}"
                     f"{'**' if t['chunk_id'] in q['must_include'] else ''} {_num(t['score'])}"
                     + (" ✗" if t["chunk_id"] in row["violations"] else "")
                     for t in row["top5"]]
            cells += [""] * (K - len(cells))
            dropped = ", ".join(f"{d['chunk_id']} (rank {d['rank']})" for d in row["dropped_superseded"])
            lines.append(f"| {mode} | " + " | ".join(cells) + f" | {_result(row)} | {dropped} |")
        lines.append("")
    lines += ["Bold = an expected clause. ✗ = a must_exclude violation. Scores: keyword = BM25, "
              "dense = cosine similarity, hybrid = RRF (order only), hybrid_rerank = cross-encoder (0 to 1). "
              "Dropped lists superseded clauses removed from the ranking, with the rank they would have had.", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def _result(row: dict[str, Any]) -> str:
    if "pass_fail" in row:
        pf = row["pass_fail"]
        detail = []
        if "no_marcus_lee_chunks" in pf:
            detail.append("no Marcus Lee chunks" if pf["no_marcus_lee_chunks"] else "Marcus Lee chunk returned")
        if pf["nothing_clears_cutoff"] is not None:
            detail.append("nothing clears cut-off" if pf["nothing_clears_cutoff"] else "a hit clears cut-off")
        return f"{pf['verdict']}" + (f" ({'; '.join(detail)})" if detail else "")
    if row["hit"]:
        partial = len(row["found"]) < len(row["must_include"])
        return f"hit at rank {row['first_rank']}" + (f" (partial: {', '.join(row['found'])})" if partial else "")
    return "miss"


def _ids(ids: list[str]) -> str:
    return ", ".join(f"`{i}`" for i in ids) if ids else "none"


def _num(value: float | None) -> str:
    return "" if value is None else f"{value:.4g}"


# ---------------------------------------------------------------------- main


def main() -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    config = RetrievalConfig()
    cut = cutoffs(config)
    golden = load_golden()

    report: dict[str, Any] = {
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "k": K,
        "embedding_model": config.embedding_model,
        "rerank_model": config.rerank_model,
        "cutoffs": cut,
        "questions": [{key: q[key] for key in ("query_id", "query", "customer_id", "must_include",
                                                "must_exclude", "expected_evidence", "tags")} for q in golden],
        "modes": {},
    }
    try:
        for mode in MODES:
            rows = [score_question(q, retrieve(q["query"], q["customer_id"], k=K, mode=mode), cut)
                    for q in golden]
            report["modes"][mode] = {"summary": summarize(rows), "cutoff_suggestion": suggest_cutoff(rows, mode),
                                     "questions": rows}
    except MissingKeyError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        if default_index.cache_info().currsize:
            default_index().close()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "retrieval-eval.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                                 encoding="utf-8")
    write_markdown(report, OUT_DIR / "retrieval-eval.md")

    print(f"{'mode':<14} {'top-5 hits':<11} {'recall@5':<9} {'MRR':<6} {'violations':<11} {'q04':<16} q10")
    for mode in MODES:
        s = report["modes"][mode]["summary"]
        print(f"{mode:<14} {s['top5_hits']} of {s['questions_with_must_include']:<6} {s['recall_at_5']:<9.2f} "
              f"{s['mrr']:<6.3f} {s['must_exclude_violations']:<11} {s['q04']['verdict']:<16} {s['q10']['verdict']}")
    print("wrote runs/week-2/retrieval-eval.md and runs/week-2/retrieval-eval.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
