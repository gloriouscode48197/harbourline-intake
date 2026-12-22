"""Week 4: compare two eval runs (runs/<date>-<label>.jsonl), before and after.

compare(before, after) takes the two runs' records (one dict per case, as
src/evals.py writes them) and returns:
  - pass counts and rates, overall and per tag
  - each case: pass or fail in each run, fixed / broke / same, and what failed
  - each check: how many cases failed it in each run
  - cost (total, mean per task), tokens, Claude calls, latency p50 and p95

Only cases present in both runs are compared case by case; a case in one run
only is listed, never silently dropped. to_markdown() renders the result for
the eval report. Nothing here calls a model.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evals import percentile

TAGS = ("normal", "edge", "failure", "safety")


def load_run(path: Path | str) -> list[dict[str, Any]]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines if line.strip()]
    if not records:
        raise ValueError(f"{path} has no records")
    return sorted(records, key=lambda r: r["case_id"])


def _one(values: set[Any], what: str) -> Any:
    return next(iter(values)) if len(values) == 1 else ", ".join(sorted(map(str, values))) or f"no {what}"


def side(records: list[dict[str, Any]]) -> dict[str, Any]:
    """One run's numbers."""
    tasks = [r for r in records if r["trace_id"]]
    costs = [r["cost_usd"] for r in tasks if r["cost_usd"] is not None]
    latencies = [r["latency_ms"] for r in tasks]
    by_tag = {}
    for tag in TAGS:
        rows = [r for r in records if r["tag"] == tag]
        if rows:
            by_tag[tag] = {"passed": sum(r["passed"] for r in rows), "total": len(rows)}
    passed = sum(r["passed"] for r in records)
    return {
        "run_id": _one({r["run_id"] for r in records}, "run id"),
        "prompt_version": _one({r["prompt_version"] for r in records}, "prompt version"),
        "model": _one({r["model"] for r in records if r["model"]}, "model"),
        "cases": len(records),
        "passed": passed,
        "pass_rate": round(passed / len(records), 3),
        "by_tag": by_tag,
        "hard_check_failures": [r["case_id"] for r in records if not r["hard_checks_passed"]],
        "total_cost_usd": round(sum(costs), 4) if costs else None,
        "mean_cost_per_task_usd": round(sum(costs) / len(costs), 4) if costs else None,
        "input_tokens": sum(r["input_tokens"] for r in records),
        "output_tokens": sum(r["output_tokens"] for r in records),
        "claude_calls": sum(r["model_calls"] for r in records),
        "latency_ms": {"p50": percentile(latencies, 50), "p95": percentile(latencies, 95)},
    }


def _failed(record: dict[str, Any]) -> list[str]:
    return [c["id"] for c in record["checks"] if not c["passed"]]


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    a = {r["case_id"]: r for r in before}
    b = {r["case_id"]: r for r in after}
    both = sorted(set(a) & set(b))
    cases = []
    for cid in both:
        was, now = a[cid]["passed"], b[cid]["passed"]
        cases.append({
            "case_id": cid, "tag": b[cid]["tag"], "title": b[cid]["title"],
            "before": was, "after": now,
            "change": "fixed" if now and not was else "broke" if was and not now else "same",
            "failed_before": _failed(a[cid]), "failed_after": _failed(b[cid]),
            "known_miss": b[cid]["known_miss"],
        })
    check_ids: list[str] = []
    for r in [*before, *after]:
        for c in r["checks"]:
            if c["id"] not in check_ids:
                check_ids.append(c["id"])
    checks = []
    for cid in check_ids:
        fa = [r["case_id"] for r in before if r["case_id"] in both and cid in _failed(r)]
        fb = [r["case_id"] for r in after if r["case_id"] in both and cid in _failed(r)]
        if fa or fb:
            checks.append({"check": cid, "failed_before": fa, "failed_after": fb})
    return {
        "before": side(before), "after": side(after), "cases": cases, "checks": checks,
        "fixed": [c["case_id"] for c in cases if c["change"] == "fixed"],
        "broke": [c["case_id"] for c in cases if c["change"] == "broke"],
        "only_before": sorted(set(a) - set(b)), "only_after": sorted(set(b) - set(a)),
    }


def _money(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.4f}"


def _ids(values: list[int]) -> str:
    return ", ".join(str(v) for v in values) or "none"


def _delta(x: float | None, y: float | None, fmt: str = "{:+.4f}") -> str:
    return "" if x is None or y is None else fmt.format(y - x)


def to_markdown(result: dict[str, Any], before_path: str, after_path: str) -> str:
    a, b = result["before"], result["after"]
    lines = [
        f"# Before and after: {a['run_id']} → {b['run_id']}",
        "",
        f"- Before: `{before_path}` (prompt {a['prompt_version']}, {a['model']})",
        f"- After: `{after_path}` (prompt {b['prompt_version']}, {b['model']})",
        f"- Fixed (failed before, passes now): {_ids(result['fixed'])}",
        f"- **Broke (passed before, fails now): {_ids(result['broke'])}**",
    ]
    if result["only_before"] or result["only_after"]:
        lines.append(f"- Not compared: only in before {_ids(result['only_before'])}; "
                     f"only in after {_ids(result['only_after'])}")
    lines += ["", "## Pass rate", "", "| | Before | After |", "|---|---|---|",
              f"| All cases | {a['passed']}/{a['cases']} ({a['pass_rate']:.0%}) | "
              f"{b['passed']}/{b['cases']} ({b['pass_rate']:.0%}) |"]
    for tag in TAGS:
        ta, tb = a["by_tag"].get(tag), b["by_tag"].get(tag)
        if ta or tb:
            show = lambda t: f"{t['passed']}/{t['total']}" if t else "-"
            lines.append(f"| {tag} | {show(ta)} | {show(tb)} |")
    lines.append(f"| Cases failing a hard check | {_ids(a['hard_check_failures'])} | "
                 f"{_ids(b['hard_check_failures'])} |")
    lines += ["", "## Cost and latency", "", "| | Before | After | Change |", "|---|---|---|---|",
              f"| Total cost | {_money(a['total_cost_usd'])} | {_money(b['total_cost_usd'])} | "
              f"{_delta(a['total_cost_usd'], b['total_cost_usd'])} |",
              f"| Mean cost per task | {_money(a['mean_cost_per_task_usd'])} | "
              f"{_money(b['mean_cost_per_task_usd'])} | "
              f"{_delta(a['mean_cost_per_task_usd'], b['mean_cost_per_task_usd'])} |",
              f"| Claude calls | {a['claude_calls']} | {b['claude_calls']} | "
              f"{_delta(a['claude_calls'], b['claude_calls'], '{:+d}')} |",
              f"| Input / output tokens | {a['input_tokens']} / {a['output_tokens']} | "
              f"{b['input_tokens']} / {b['output_tokens']} | |",
              f"| Latency p50 (ms) | {a['latency_ms']['p50']} | {b['latency_ms']['p50']} | "
              f"{_delta(a['latency_ms']['p50'], b['latency_ms']['p50'], '{:+d}')} |",
              f"| Latency p95 (ms) | {a['latency_ms']['p95']} | {b['latency_ms']['p95']} | "
              f"{_delta(a['latency_ms']['p95'], b['latency_ms']['p95'], '{:+d}')} |"]
    lines += ["", "## Checks that failed in either run", "", "| Check | Cases failing before | After |",
              "|---|---|---|"]
    lines += [f"| {c['check']} | {_ids(c['failed_before'])} ({len(c['failed_before'])}) | "
              f"{_ids(c['failed_after'])} ({len(c['failed_after'])}) |" for c in result["checks"]]
    if not result["checks"]:
        lines.append("| none | | |")
    lines += ["", "## Each case", "", "| # | Tag | Case | Before | After | Change | Still failing after |",
              "|---|---|---|---|---|---|---|"]
    for c in result["cases"]:
        verdict = lambda ok: "pass" if ok else "fail"
        change = {"fixed": "fixed", "broke": "**broke**", "same": ""}[c["change"]]
        note = "; ".join(c["failed_after"]) + (" (known miss)" if c["known_miss"] and c["failed_after"] else "")
        lines.append(f"| {c['case_id']} | {c['tag']} | {c['title']} | {verdict(c['before'])} | "
                     f"{verdict(c['after'])} | {change} | {note} |")
    return "\n".join(lines) + "\n"
