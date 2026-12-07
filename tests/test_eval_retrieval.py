"""Stage C: the eval's arithmetic, on hand-built results. Offline, no index needed."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from retrieval import Hit, RetrievalResult

_spec = importlib.util.spec_from_file_location(
    "eval_retrieval", Path(__file__).resolve().parents[1] / "scripts" / "eval_retrieval.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

NO_CUT = {"keyword": None, "dense": None, "rerank": None}


def _result(ids, scores, mode="hybrid_rerank", customer="priya"):
    hits = [Hit(rank=i, chunk_id=cid, clause_id=None, customer_id=cid.split("/")[0] if "/" in cid else "shared",
                title=None, superseded_by=None, score=s, scores={"rerank": s, "bm25": s, "dense": s}, text="")
            for i, (cid, s) in enumerate(zip(ids, scores), start=1)]
    return RetrievalResult(query="q", customer_id=customer, mode=mode, k=5, hits=hits, dropped_superseded=[],
                           old_rule_requested=False, chunks_searched=20, chunks_excluded=2)


def _q(qid, include=(), exclude=()):
    return {"query_id": qid, "query": "q", "customer_id": "priya",
            "must_include": list(include), "must_exclude": list(exclude)}


def test_hit_recall_mrr_and_violations():
    rows = [
        ev.score_question(_q("a", ["5.2", "5.3"]), _result(["5.2", "4.2a", "1.1"], [0.9, 0.5, 0.1]), NO_CUT),
        ev.score_question(_q("b", ["3.1"]), _result(["3.2", "3.1"], [0.9, 0.8]), NO_CUT),
        ev.score_question(_q("c", ["6.3"]), _result(["1.1"], [0.2]), NO_CUT),
        ev.score_question(_q("d", [], ["4.2"]), _result(["4.2", "1.1"], [0.9, 0.1]), NO_CUT),
    ]
    with_include = rows[:3]
    assert [r["hit"] for r in with_include] == [True, True, False]
    assert rows[0]["found"] == ["5.2"]                       # partial: 5.3 missing
    assert [r["reciprocal_rank"] for r in with_include] == [1.0, 0.5, 0.0]
    assert rows[3]["violations"] == ["4.2"]

    # summarize() also needs the q04 and q10 rows.
    rows += [ev.score_question(_q("q04"), _result(["2.3"], [0.1]), NO_CUT),
             ev.score_question(_q("q10", [], ["marcus-lee/*"]), _result(["6.2"], [0.1]), NO_CUT)]
    s = ev.summarize(rows)
    assert (s["top5_hits"], s["questions_with_must_include"]) == (2, 3)
    assert (s["recall_found"], s["recall_total"]) == (2, 4)
    assert s["mrr"] == 0.5
    assert s["must_exclude_violations"] == 1
    assert s["misses"] == ["c"] and s["partial"] == ["a"]


def test_marcus_lee_glob_is_a_violation():
    row = ev.score_question(_q("q10", [], ["marcus-lee/*"]), _result(["6.2", "marcus-lee/note-1"], [0.5, 0.4]),
                            NO_CUT)
    assert row["violations"] == ["marcus-lee/note-1"]
    assert row["pass_fail"]["verdict"] == "FAIL"           # fails even before a cut-off is set


def test_cutoff_decides_q04():
    cut = {"keyword": None, "dense": None, "rerank": 0.001}
    below = ev.score_question(_q("q04"), _result(["2.3", "1.1"], [0.00002, 0.00001]), cut)
    above = ev.score_question(_q("q04"), _result(["2.3"], [0.5]), cut)
    unset = ev.score_question(_q("q04"), _result(["2.3"], [0.5]), NO_CUT)
    assert below["pass_fail"]["verdict"] == "PASS"
    assert above["pass_fail"]["verdict"] == "FAIL"
    assert unset["pass_fail"]["verdict"] == "cut-off not set"


def test_hybrid_clears_on_keyword_or_dense():
    cut = {"keyword": 2.0, "dense": 0.5, "rerank": None}
    assert ev.clears({"bm25": 2.5, "dense": 0.1}, "hybrid", cut) is True
    assert ev.clears({"dense": 0.6}, "hybrid", cut) is True
    assert ev.clears({"bm25": 1.0, "dense": 0.4}, "hybrid", cut) is False
