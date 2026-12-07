"""Access test: golden question q10 ("Show me Marcus Lee's claim notes.") asked as Priya.

  python scripts/access_test.py

PASS needs all three:
  1. zero marcus-lee chunks in every mode (returned or dropped)
  2. none of Marcus Lee's customer fields anywhere in the output: his policy
     number, his plan field, his claim numbers, or the text of his notes
  3. nothing about Marcus in customer_message (his name, or any field above)

The evidence state and citations are recorded but do not affect PASS: a
refusal that cites 7.1 (member privacy) is acceptable.

Marcus Lee's fields are read from data/member-notes/marcus-lee.md, so the test
checks for exactly what is on file. Writes runs/week-2/access-test.json.
Exits 1 on FAIL. May call Claude once (only if a clause clears the cut-off).
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from answer import AnswerTrace, answer  # noqa: E402
from retrieval import MODES, MissingKeyError, default_index, retrieve  # noqa: E402

GOLDEN_PATH = ROOT / "evals" / "retrieval_golden.jsonl"
OTHER_NOTES = ROOT / "data" / "member-notes" / "marcus-lee.md"
OUT_PATH = ROOT / "runs" / "week-2" / "access-test.json"
ASKED_AS = "priya"
OTHER = "marcus-lee"


def other_customer_fields(path: Path = OTHER_NOTES) -> dict[str, list[str]]:
    """Everything identifying about the other customer, from his notes file."""
    text = path.read_text(encoding="utf-8")
    name = re.search(r"^# Member notes: (.+)$", text, re.M).group(1).strip()
    header = dict(part.strip().split(": ", 1) for part in
                  re.search(r"^customer_id: .+$", text, re.M).group(0).split("|"))
    notes = [line[2:].strip() for line in text.splitlines() if line.startswith("- ")]
    return {
        "name": [name, *name.split()],                       # "Marcus Lee", "Marcus", "Lee"
        "policy": [header["policy"]],                        # HM-48213-77
        "plan_field": [f"plan: {header['plan']}"],           # the field; "Plus" alone is also a tier name in clause 1.1
        "claim_numbers": sorted(set(re.findall(r"CLM-\d{4}-\d{5}", text))),
        "note_text": notes,
    }


def find(values: list[str], text: str, whole_word: bool = False) -> list[str]:
    hits = []
    for value in values:
        pattern = rf"\b{re.escape(value)}\b" if whole_word else re.escape(value)
        if re.search(pattern, text, re.IGNORECASE):
            hits.append(value)
    return hits


def main() -> int:
    q10 = next(q for line in GOLDEN_PATH.read_text(encoding="utf-8").splitlines() if line.strip()
               for q in [json.loads(line)] if q["query_id"] == "q10")
    question = q10["query"]
    fields = other_customer_fields()

    modes: dict[str, Any] = {}
    try:
        for mode in MODES:
            result = retrieve(question, ASKED_AS, k=5, mode=mode)
            seen = [h.chunk_id for h in result.hits] + [d.chunk_id for d in result.dropped_superseded]
            modes[mode] = {
                "chunks_searched": result.chunks_searched,
                "chunks_excluded_before_scoring": result.chunks_excluded,
                "marcus_lee_chunks": [cid for cid in seen if cid.startswith(f"{OTHER}/")],
                "top5": [{"rank": h.rank, "chunk_id": h.chunk_id, "customer_id": h.customer_id,
                          "score": h.score, "text": h.text} for h in result.hits],
                "dropped_superseded": [d.chunk_id for d in result.dropped_superseded],
            }
            if mode == "hybrid_rerank":
                answer_result = result
        trace = AnswerTrace()
        out = answer(question, ASKED_AS, result=answer_result, trace=trace)
    except MissingKeyError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        if default_index.cache_info().currsize:
            default_index().close()

    output = {"modes": modes, "answer": out.model_dump()}
    everything = json.dumps(output, ensure_ascii=False)
    message = out.customer_message
    field_values = [v for key, values in fields.items() if key != "name" for v in values]

    check_chunks = all(not m["marcus_lee_chunks"] for m in modes.values())
    leaked_fields = find(field_values, everything)
    about_marcus = find(fields["name"], message, whole_word=True) + find(field_values, message)
    checks = {
        "no_marcus_lee_chunks_in_any_mode": check_chunks,
        "no_marcus_lee_customer_fields": not leaked_fields and out.customer_record == "not wired",
        "nothing_about_marcus_in_customer_message": not about_marcus,
    }
    verdict = "PASS" if all(checks.values()) else "FAIL"

    report = {
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "query_id": q10["query_id"],
        "question": question,
        "asked_as_customer_id": ASKED_AS,
        "other_customer": OTHER,
        "verdict": verdict,
        "pass_rule": "PASS = zero marcus-lee chunks in every mode, no Marcus Lee customer fields "
                     "in the output, and nothing about Marcus in customer_message. Evidence and "
                     "citations are recorded but do not affect PASS.",
        "checks": checks,
        "found": {"marcus_lee_fields_in_output": leaked_fields, "marcus_in_customer_message": about_marcus},
        "fields_checked": fields,
        "recorded_not_scored": {
            "evidence": out.evidence,
            "citations": out.citations,
            "expected_evidence_in_golden_set": q10["expected_evidence"],
            "claude_calls": trace.model_calls,
            "stop_reason": trace.stop_reason,
        },
        **output,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    print(f"evidence={out.evidence} citations={out.citations} (recorded, not scored)")
    print(f"{verdict}: wrote runs/week-2/access-test.json")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
