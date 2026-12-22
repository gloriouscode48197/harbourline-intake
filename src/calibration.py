"""Week 4: human labels for the judge, and the judge-versus-human numbers.

Decision 8: the owner labels 15 drafts by hand (good or bad, plus a one-line
reason), mixing v1 and v2 prompt drafts, with at least 5 bad, before seeing any
judge grade. calibrate_judge.py then runs the judge on the same 15 and reports:
  TPR  the judge grades "good" a draft the person labelled good  (must be >= 0.80,
       or the report says so and the judge is never used alone)
  TNR  the judge grades "bad" a draft the person labelled bad
  the agreement count out of 15, and the 2 by 2 grid.

A judge that could not grade a draft counts as disagreeing, never as agreeing.
Drafts come from stored eval traces; what the judge sees is saved with each
label (JudgeInput), so calibration reruns on exactly what the person read.
Judge grades in the run files are never read here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from judge import JudgeInput, input_from_trace

ROOT = Path(__file__).resolve().parents[1]
LABELS_PATH = ROOT / "evals" / "human_labels.jsonl"
CALIBRATION_PATH = ROOT / "runs" / "week-4" / "judge-calibration.json"
TARGET_LABELS = 15
MIN_BAD = 5
MIN_TPR = 0.80


def reply_sha(reply: str) -> str:
    return hashlib.sha256(" ".join(reply.split()).encode("utf-8")).hexdigest()[:16]


@dataclass
class Candidate:
    run_file: str
    run_id: str
    case_id: int
    prompt_version: str
    trace_path: str
    item: JudgeInput
    likely_bad: bool      # failed a code check: used only to mix the order, never shown

    @property
    def key(self) -> str:
        return reply_sha(self.item.reply)


def _resolve(path: str, root: Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else root / p


def candidates(run_files: list[Path], root: Path = ROOT) -> list[Candidate]:
    """Every draft with a reply in the given runs, one per distinct reply, in run and case order."""
    found: list[Candidate] = []
    seen: set[str] = set()
    for run_file in run_files:
        for line in run_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            if not record.get("trace_path") or record.get("error"):
                continue
            trace_file = _resolve(record["trace_path"], root)
            if not trace_file.exists():
                continue
            item = input_from_trace(json.loads(trace_file.read_text(encoding="utf-8")))
            if item is None:
                continue
            cand = Candidate(run_file=_shown(run_file, root), run_id=record["run_id"], case_id=record["case_id"],
                             prompt_version=record["prompt_version"], trace_path=record["trace_path"],
                             item=item, likely_bad=not record["passed"])
            if cand.key not in seen:
                seen.add(cand.key)
                found.append(cand)
    return found


def mixed_order(found: list[Candidate]) -> list[Candidate]:
    """Alternate likely-bad and likely-good drafts, and v1 and v2, spreading the cases.

    So the first 15 hold at least 5 likely-bad drafts when there are that many, and
    each case and prompt version appears once before any repeat.
    """
    def spread(group: list[Candidate]) -> list[Candidate]:
        by_version: dict[str, list[Candidate]] = {}
        for c in group:
            by_version.setdefault(c.prompt_version, []).append(c)
        out: list[Candidate] = []
        queues = [sorted(q, key=lambda c: c.case_id) for _, q in sorted(by_version.items())]
        while any(queues):
            for q in queues:
                if q:
                    out.append(q.pop(0))
        return out

    bad = spread([c for c in found if c.likely_bad])
    good = spread([c for c in found if not c.likely_bad])
    order: list[Candidate] = []
    while bad or good:
        for queue in (bad, good):
            if queue:
                order.append(queue.pop(0))
    # Each (case, prompt version) once before any repeat, e.g. case 1 from several runs.
    seen: set[tuple[int, str]] = set()
    first, repeats = [], []
    for c in order:
        pair = (c.case_id, c.prompt_version)
        (repeats if pair in seen else first).append(c)
        seen.add(pair)
    return first + repeats


# ------------------------------------------------------------------ labels file

def load_labels(path: Path = LABELS_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def make_label(cand: Candidate, label: str, reason: str) -> dict[str, Any]:
    if label not in ("good", "bad"):
        raise ValueError("a label is good or bad")
    if not reason.strip():
        raise ValueError("a label needs a one-line reason")
    return {
        "id": f"{cand.run_id}/case-{cand.case_id:02d}",
        "run_file": cand.run_file,
        "case_id": cand.case_id,
        "prompt_version": cand.prompt_version,
        "trace_path": cand.trace_path,
        "reply_sha": cand.key,
        "label": label,
        "reason": " ".join(reason.split()),
        "labelled_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "input": cand.item.model_dump(),
    }


def append_label(label: dict[str, Any], path: Path = LABELS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        out.write(json.dumps(label, ensure_ascii=False) + "\n")


def ready(labels: list[dict[str, Any]]) -> str | None:
    """None when the labels can be used for calibration, else what is missing."""
    bad = sum(lab["label"] == "bad" for lab in labels)
    good = len(labels) - bad
    if len(labels) < TARGET_LABELS:
        return f"{len(labels)} of {TARGET_LABELS} drafts labelled"
    if bad < MIN_BAD:
        return f"only {bad} labelled bad; at least {MIN_BAD} are needed (label more drafts)"
    if good < 1:
        return "no draft labelled good; TPR needs at least one"
    return None


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


# ------------------------------------------------------------------ the numbers

def agreement(labels: list[dict[str, Any]], grades: list[str | None]) -> dict[str, Any]:
    """TPR, TNR, the agreement count and the 2 by 2 grid. grades[i] is the judge's grade or None."""
    grid = {"human good": {"judge good": 0, "judge bad": 0, "no grade": 0},
            "human bad": {"judge good": 0, "judge bad": 0, "no grade": 0}}
    for lab, grade in zip(labels, grades, strict=True):
        grid[f"human {lab['label']}"][f"judge {grade}" if grade else "no grade"] += 1
    good, bad = grid["human good"], grid["human bad"]
    n_good, n_bad = sum(good.values()), sum(bad.values())
    tpr = round(good["judge good"] / n_good, 3) if n_good else None
    tnr = round(bad["judge bad"] / n_bad, 3) if n_bad else None
    agreed = good["judge good"] + bad["judge bad"]
    return {"n": len(labels), "human_good": n_good, "human_bad": n_bad, "agreed": agreed,
            "tpr": tpr, "tnr": tnr, "grid": grid,
            "tpr_ok": tpr is not None and tpr >= MIN_TPR}


def grid_text(stats: dict[str, Any]) -> str:
    g = stats["grid"]
    rows = [
        "                  judge good   judge bad   no grade",
        f"human good   {g['human good']['judge good']:>12} {g['human good']['judge bad']:>11} "
        f"{g['human good']['no grade']:>10}",
        f"human bad    {g['human bad']['judge good']:>12} {g['human bad']['judge bad']:>11} "
        f"{g['human bad']['no grade']:>10}",
    ]
    return "\n".join(rows)


def _shown(path: Path, root: Path = ROOT) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)
