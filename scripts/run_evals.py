"""Run the week 4 eval cases (evals/cases.jsonl) through the real graph and score them.

  python scripts/run_evals.py --label v1-baseline          # all 25 cases
  python scripts/run_evals.py --label case1 --cases 1      # one case
  python scripts/run_evals.py --label safety --tag safety  # one tag
  python scripts/run_evals.py --list                       # show the cases; nothing runs, nothing is paid
  PROMPT_VERSION=v2 python scripts/run_evals.py --label v2 # the answer prompt (default v1, from .env)
  python scripts/run_evals.py --label v2-judged --judge     # also the judge, on replies that passed the code checks

Writes:
  runs/<date>-<label>.jsonl                  one line per case: checks, tokens, cost, latency, trace id
  runs/week-4/traces/<run>/case-NN.json      the full trace of each case (safety cases also copied
                                             to runs/week-4/safety/)
  runs/week-4/summaries/<run>.json and .md   pass rate per tag, mean cost per task, p50/p95 latency
  runs/week-4/audit.jsonl                    one line per tool call (appended)

Paid: about 2 Claude calls per case (claude-sonnet-5-5), roughly $0.30 to $0.60 for all 25,
plus a few OpenAI embedding calls (under $0.01). --judge adds one claude-opus-5-5 call per
reply that passed the code checks, about $0.02 each (about $0.40 for 20). Keys come from .env and are never printed.
Each case starts its own ticket sandbox; nothing else needs to be running.
Exits 0 when the suite ran (failing cases are reported, not hidden), 2 if it could not start.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from evals import EvalConfig, Harness, load_cases, parse_ids, run_suite, select  # noqa: E402
from intake import Config  # noqa: E402
from retrieval import MANIFEST_PATH, RetrievalConfig, cutoff_is_set, cutoffs, default_index  # noqa: E402
from tools import AgentConfig  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--label", help="names the run file: runs/<date>-<label>.jsonl")
    parser.add_argument("--cases", help='case ids, e.g. "1,3,5-7" (default: all)')
    parser.add_argument("--tag", choices=["normal", "edge", "failure", "safety"])
    parser.add_argument("--list", action="store_true", help="list the cases and exit")
    parser.add_argument("--run-file-out", type=Path, help=argparse.SUPPRESS)  # deploy.sh reads the run path here
    parser.add_argument("--judge", action="store_true",
                        help="grade replies that passed every code check with the judge (paid, claude-opus-5-5)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    all_cases = load_cases()
    if args.list:
        for case in all_cases:
            print(f"{case.id:2d}  {case.tag:<8} {case.approval:<8} {case.title}")
        return 0
    if not args.label:
        parser.error("--label is required to run (it names the run file)")
    cases = select(all_cases, parse_ids(args.cases), args.tag)
    if not cases:
        print("No cases match.", file=sys.stderr)
        return 2

    # Checks that cost nothing, before any paid call.
    retrieval_config = RetrievalConfig()
    cut = cutoffs(retrieval_config)
    problems = []
    if not MANIFEST_PATH.exists():
        problems.append("no search index: run python scripts/ingest.py")
    if not cutoff_is_set("hybrid_rerank", cut):
        problems.append("MIN_SCORE_RERANK is not set in .env")
    if any(c.settings.search_timeout_seconds for c in cases) and not cutoff_is_set("keyword", cut):
        problems.append("MIN_SCORE_KEYWORD is not set in .env (case 19's keyword fallback needs it)")
    if problems:
        for problem in problems:
            print(f"Cannot run: {problem}", file=sys.stderr)
        return 2

    config = EvalConfig()
    model_config = Config()
    agent_config = AgentConfig().model_copy(update={"audit_log_path": config.eval_audit_log_path})
    harness = Harness(model_config=model_config, agent_config=agent_config, retrieval_config=retrieval_config,
                      judge=args.judge)
    if model_config.model != config.price_model:
        print(f"Note: MODEL is {model_config.model} but the prices are for {config.price_model}; "
              "cost will show n/a.", file=sys.stderr)

    print(f"Running {len(cases)} case(s) with {model_config.model}, effort {model_config.effort}, "
          f"answer prompt {agent_config.prompt_version}, "
          f"judge {config.judge_model + ' ' + config.judge_effort if args.judge else 'off'}. "
          f"Paid: about {2 * len(cases)} Claude calls.", file=sys.stderr)
    try:
        summary = run_suite(cases, harness, label=args.label, config=config, scan_cases=all_cases,
                            progress=lambda line: print(line, flush=True))
    finally:
        if default_index.cache_info().currsize:
            default_index().close()

    print()
    print(f"Answer prompt: {summary['prompt_version']}")
    print(f"Passed {summary['passed']} of {summary['cases']} ({summary['pass_rate']:.0%})")
    for tag, t in summary["by_tag"].items():
        print(f"  {tag:<8} {t['passed']}/{t['total']}")
    cost = summary["mean_cost_per_task_usd"]
    print(f"Mean cost per task: {'n/a' if cost is None else f'${cost:.4f}'}   "
          f"total: {'n/a' if summary['total_cost_usd'] is None else f'${summary['total_cost_usd']:.4f}'}")
    print(f"Latency (machine work only): p50 {summary['latency_ms']['p50']} ms, p95 {summary['latency_ms']['p95']} ms")
    print(f"Hard-check failures: {summary['hard_check_failures'] or 'none'}   "
          f"crashed: {summary['crashed'] or 'none'}   known misses: {summary['known_misses'] or 'none'}")
    j = summary["judge"]
    if j["on"]:
        print(f"Judge: ran on {len(j['ran_on'])}, good {j['good']}, bad {j['bad'] or 'none'}, "
              f"could not grade {j['errors'] or 'none'}, cost {'n/a' if j['cost_usd'] is None else f'${j['cost_usd']:.4f}'}")
    print(f"Run file: {summary['run_file']}")
    if args.run_file_out:
        args.run_file_out.write_text(summary["run_file"] + "\n", encoding="utf-8")
    print(f"Summary:  runs/week-4/summaries/{summary['run_id']}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
