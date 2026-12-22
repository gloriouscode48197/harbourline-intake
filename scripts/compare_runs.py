"""Compare two eval runs, before and after: pass rate per tag, each check, each case, cost, latency.

  python scripts/compare_runs.py runs/2026-12-21-v1-after-stage-b.jsonl runs/2026-12-22-v2.jsonl

Prints the table (Markdown) and saves it to runs/week-4/comparisons/<before>__<after>.md.
Reads the two run files only: no model call, nothing paid, no keys.
Exits 0 when it compared, 2 when a file is missing or empty.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from compare import compare, load_run, to_markdown  # noqa: E402

OUT_DIR = ROOT / "runs" / "week-4" / "comparisons"


def _shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("before", type=Path, help="the earlier run file, e.g. the v1 run")
    parser.add_argument("after", type=Path, help="the later run file, e.g. the v2 run")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        before, after = load_run(args.before), load_run(args.after)
    except (OSError, ValueError) as exc:
        print(f"Cannot compare: {exc}", file=sys.stderr)
        return 2
    text = to_markdown(compare(before, after), _shown(args.before), _shown(args.after))
    print(text)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"{args.before.stem}__{args.after.stem}.md"
    out.write_text(text, encoding="utf-8")
    print(f"Saved: {_shown(out)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
