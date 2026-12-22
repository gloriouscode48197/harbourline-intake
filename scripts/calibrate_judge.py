"""Check the judge against your 15 hand labels: TPR, TNR, the agreement count and the 2 by 2 grid.

  python scripts/calibrate_judge.py

Refuses to run until evals/human_labels.jsonl holds 15 labels with at least 5 bad
(python scripts/label_drafts.py). Then it runs the judge (claude-opus-5-5, effort
low, evals/judge_rubric.md) once on each labelled draft, on exactly what you saw.

  TPR  of the drafts you labelled good, the share the judge graded good
  TNR  of the drafts you labelled bad, the share the judge graded bad
A draft the judge could not grade counts as a disagreement.

Saves runs/week-4/judge-calibration.json (and .md). If TPR is under 0.80 it says so:
the report must say so too, and the judge is never used alone (code checks always run first).
Paid: 15 claude-opus-5-5 calls, about $0.30. The key comes from .env and is never printed.
Exits 0 when it calibrated, 2 when it could not start.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from calibration import (  # noqa: E402
    CALIBRATION_PATH,
    LABELS_PATH,
    MIN_TPR,
    agreement,
    file_sha,
    grid_text,
    load_labels,
    ready,
)
from evals import EvalConfig  # noqa: E402
from intake import Config, make_client  # noqa: E402
from judge import RUBRIC_PATH, JudgeInput, judge, rubric_sha  # noqa: E402


def _shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def calibrate(labels: list[dict[str, Any]], client: Any, config: EvalConfig,
              progress=lambda line: None) -> dict[str, Any]:
    items, grades = [], []
    for n, lab in enumerate(labels, 1):
        result = judge(JudgeInput.model_validate(lab["input"]), client=client, model=config.judge_model,
                       effort=config.judge_effort, price_input_per_mtok=config.judge_price_input_per_mtok,
                       price_output_per_mtok=config.judge_price_output_per_mtok)
        grades.append(result.grade)
        agree = result.grade == lab["label"]
        items.append({"id": lab["id"], "case_id": lab["case_id"], "prompt_version": lab["prompt_version"],
                      "human": lab["label"], "human_reason": lab["reason"], "judge": result.grade,
                      "judge_reason": result.reason, "judge_criteria": result.criteria,
                      "judge_error": result.error, "agree": agree, "cost_usd": result.cost_usd})
        progress(f"{n:2d}/{len(labels)}  case {lab['case_id']:2d}  human {lab['label']:<4}  "
                 f"judge {result.grade or 'no grade':<8}  {'agree' if agree else 'DISAGREE'}")
    stats = agreement(labels, grades)
    costs = [i["cost_usd"] for i in items if i["cost_usd"] is not None]
    return {
        "calibrated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "judge_model": config.judge_model,
        "judge_effort": config.judge_effort,
        "rubric": _shown(RUBRIC_PATH),
        "rubric_sha": rubric_sha(),
        "labels": _shown(LABELS_PATH),
        "labels_sha": file_sha(LABELS_PATH) if LABELS_PATH.exists() else None,
        **stats,
        "min_tpr": MIN_TPR,
        "judge_used_alone": False,  # never: code checks always run first, and gate the judge
        "cost_usd": round(sum(costs), 4) if costs else None,
        "items": items,
    }


def report_text(result: dict[str, Any]) -> str:
    pct = lambda v: "n/a" if v is None else f"{v:.2f}"
    lines = [
        f"Judge: {result['judge_model']} (effort {result['judge_effort']}), rubric {result['rubric_sha']}",
        f"Sample: {result['n']} drafts labelled by hand ({result['human_good']} good, {result['human_bad']} bad)",
        f"Agreement: {result['agreed']} of {result['n']}",
        f"TPR: {pct(result['tpr'])}   (judge good, of the drafts labelled good; target >= {MIN_TPR:.2f})",
        f"TNR: {pct(result['tnr'])}   (judge bad, of the drafts labelled bad)",
        "",
        grid_text(result),
        "",
    ]
    if not result["tpr_ok"]:
        lines.append(f"TPR is under {MIN_TPR:.2f}: the eval report must say so. The judge is not used alone: "
                     "code checks always run first, and the judge only grades replies that passed them.")
    else:
        lines.append("TPR meets the target. The judge is still not used alone: code checks always run first.")
    disagreements = [i for i in result["items"] if not i["agree"]]
    if disagreements:
        lines += ["", "Disagreements:"]
        for i in disagreements:
            lines.append(f"  case {i['case_id']} ({i['id']}): you said {i['human']} ({i['human_reason']}); "
                         f"judge said {i['judge'] or 'no grade'} "
                         f"({i['judge_reason'] or i['judge_error']})")
    lines.append(f"\nJudge cost: {'n/a' if result['cost_usd'] is None else f'${result['cost_usd']:.4f}'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    labels = load_labels(LABELS_PATH)
    problem = ready(labels)
    if problem:
        print(f"Cannot calibrate yet: {problem}. Run python scripts/label_drafts.py first.", file=sys.stderr)
        return 2
    config = EvalConfig()
    client = make_client(Config())
    print(f"Running the judge on {len(labels)} labelled drafts. Paid: {len(labels)} {config.judge_model} calls.",
          file=sys.stderr)
    result = calibrate(labels, client, config, progress=lambda line: print(line, flush=True))
    CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
    CALIBRATION_PATH.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    text = report_text(result)
    CALIBRATION_PATH.with_suffix(".md").write_text(f"# Judge calibration\n\n```\n{text}\n```\n", encoding="utf-8")
    print()
    print(text)
    print(f"\nSaved: {_shown(CALIBRATION_PATH)} (and .md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
