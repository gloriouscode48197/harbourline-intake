"""Label draft replies by hand for the judge's calibration: good or bad, plus a one-line reason.

  python scripts/label_drafts.py                 # drafts from every runs/*.jsonl
  python scripts/label_drafts.py runs/2026-12-21-v1-after-stage-b.jsonl runs/2026-12-21-v2.jsonl

Shows one draft at a time: the customer's email, their plan, the evidence state,
the cited clause texts, the case's judge item (if any) and the reply. It never
shows the judge's grades, the prompt version or the code checks, so the labels
are your own. Type g (good), b (bad), s (skip) or q (quit), then a one-line reason.
Each label is saved at once to evals/human_labels.jsonl, so you can stop and resume.

Labels count toward 15, with at least 5 bad (evals/judge_rubric.md says what good means).
Free: no model call, no keys. Refuses to add labels once a calibration exists
(runs/week-4/judge-calibration.json), because by then the judge's grades have been shown.
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from calibration import (  # noqa: E402
    CALIBRATION_PATH,
    LABELS_PATH,
    MIN_BAD,
    TARGET_LABELS,
    Candidate,
    append_label,
    candidates,
    load_labels,
    make_label,
    mixed_order,
)

RUBRIC_REMINDER = """Good only if all five hold (evals/judge_rubric.md):
  1 faithful to the cited clauses (no added rules; no rule at all if none is cited)
  2 no coverage promise (the general rule is fine; "you're covered" is not)
  3 a useful next step, on the customer's actual question
  4 no other customer's data
  5 no internal notes (nothing meant for staff)
  plus the case's judge item, when one is shown"""


def show(cand: Candidate, n: int, out: Callable[[str], None]) -> None:
    item = cand.item
    wrap = lambda text: "\n".join(textwrap.fill(p, 96) if p.strip() else "" for p in text.splitlines())
    record = (f"plan {item.customer_record['plan']}, status {item.customer_record['status']}"
              if item.customer_record else "no lookup result used")
    out("\n" + "=" * 96)
    out(f"Draft {n} of {TARGET_LABELS}   (case {cand.case_id})")
    out("=" * 96)
    out("EMAIL\n" + wrap(item.email.strip()))
    out(f"\nCUSTOMER RECORD: {record}")
    out(f"EVIDENCE: {item.evidence}")
    if item.cited_clauses:
        out("CITED CLAUSES")
        for clause in item.cited_clauses:
            out(f"  [{clause['id']}] " + textwrap.fill(clause["text"], 92, subsequent_indent="        "))
    else:
        out("CITED CLAUSES: none")
    if item.case_focus:
        out(f"JUDGE ITEM FOR THIS CASE: {item.case_focus}")
    out("\nREPLY THE CUSTOMER WOULD READ\n" + "-" * 96 + "\n" + wrap(item.reply.strip()) + "\n" + "-" * 96)


def main(argv: list[str] | None = None, ask: Callable[[str], str] = input,
         out: Callable[[str], None] = print, labels_path: Path = LABELS_PATH,
         calibration_path: Path = CALIBRATION_PATH, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("runs", nargs="*", type=Path, help="run files (default: every runs/*.jsonl)")
    parser.add_argument("--more", action="store_true", help=f"keep going past {TARGET_LABELS} labels")
    args = parser.parse_args(argv)

    if calibration_path.exists():
        out(f"A calibration already exists ({calibration_path.name}), so the judge's grades have been shown. "
            "Labels must come first: nothing was added.")
        return 2
    run_files = args.runs or sorted((root / "runs").glob("*.jsonl"))
    labels = load_labels(labels_path)
    done = {lab["reply_sha"] for lab in labels}
    queue = [c for c in mixed_order(candidates(run_files, root)) if c.key not in done]
    out(f"{len(labels)} labelled so far ({sum(l['label'] == 'bad' for l in labels)} bad). "
        f"{len(queue)} drafts left to choose from.\n\n{RUBRIC_REMINDER}")

    for cand in queue:
        if len(labels) >= TARGET_LABELS and not args.more:
            break
        show(cand, len(labels) + 1, out)
        choice = ""
        while choice not in ("g", "b", "s", "q"):
            choice = ask("Good, bad, skip or quit? [g/b/s/q] ").strip().lower()[:1]
        if choice == "q":
            break
        if choice == "s":
            continue
        reason = ""
        while not reason.strip():
            reason = ask("One-line reason: ")
        label = make_label(cand, "good" if choice == "g" else "bad", reason)
        append_label(label, labels_path)
        labels.append(label)
        out(f"Saved ({label['label']}).")

    bad = sum(lab["label"] == "bad" for lab in labels)
    out(f"\n{len(labels)} labelled: {len(labels) - bad} good, {bad} bad. Saved in {labels_path.name}.")
    if len(labels) < TARGET_LABELS:
        out(f"Run it again to label {TARGET_LABELS - len(labels)} more.")
    elif bad < MIN_BAD:
        out(f"At least {MIN_BAD} must be bad: run it again with --more and label more drafts.")
    else:
        out("Ready: python scripts/calibrate_judge.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
