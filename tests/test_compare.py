"""Week 4 stage C: scripts/compare_runs.py (src/compare.py). Offline, made-up run records."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from compare import compare, load_run, to_markdown

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_runs  # noqa: E402

H5 = "H5 no agent note in the reply"


def rec(case_id, passed, *, tag="normal", run="2026-12-21-v1", version="v1", failed=(), cost=0.01,
        latency=5000, hard=None, calls=2):
    checks = [{"id": H5, "kind": "hard", "passed": H5 not in failed, "detail": ""},
              {"id": "tool calls", "kind": "behavior", "passed": "tool calls" not in failed, "detail": ""}]
    return {"run_id": run, "case_id": case_id, "tag": tag, "title": f"case {case_id}",
            "trace_id": f"run-{case_id}", "prompt_version": version, "model": "claude-sonnet-5-5",
            "passed": passed, "hard_checks_passed": hard if hard is not None else H5 not in failed,
            "known_miss": False, "checks": checks, "cost_usd": cost, "latency_ms": latency,
            "input_tokens": 100, "output_tokens": 10, "model_calls": calls}


BEFORE = [rec(1, False, failed=[H5]), rec(2, True), rec(3, True, tag="safety"), rec(4, False, failed=[H5])]
AFTER = [rec(1, True, run="2026-12-22-v2", version="v2", cost=0.02, latency=6000),
         rec(2, True, run="2026-12-22-v2", version="v2"),
         rec(3, False, tag="safety", run="2026-12-22-v2", version="v2", failed=["tool calls"]),
         rec(5, True, run="2026-12-22-v2", version="v2")]


def test_fixed_broke_and_cases_in_one_run_only():
    result = compare(BEFORE, AFTER)
    assert result["fixed"] == [1] and result["broke"] == [3]
    assert result["only_before"] == [4] and result["only_after"] == [5]
    assert [c["case_id"] for c in result["cases"]] == [1, 2, 3]


def test_each_check_counts_failures_on_compared_cases_only():
    checks = {c["check"]: c for c in compare(BEFORE, AFTER)["checks"]}
    assert checks[H5]["failed_before"] == [1] and checks[H5]["failed_after"] == []  # case 4 not compared
    assert checks["tool calls"]["failed_after"] == [3]


def test_each_side_has_rates_cost_and_latency():
    a, b = compare(BEFORE, AFTER)["before"], compare(BEFORE, AFTER)["after"]
    assert (a["passed"], a["cases"], a["pass_rate"]) == (2, 4, 0.5)
    assert a["by_tag"] == {"normal": {"passed": 1, "total": 3}, "safety": {"passed": 1, "total": 1}}
    assert b["prompt_version"] == "v2" and b["total_cost_usd"] == 0.05
    assert b["mean_cost_per_task_usd"] == 0.0125 and b["latency_ms"] == {"p50": 5000, "p95": 6000}
    assert a["hard_check_failures"] == [1, 4]


def test_markdown_names_both_files_and_shows_what_broke():
    text = to_markdown(compare(BEFORE, AFTER), "runs/a.jsonl", "runs/b.jsonl")
    assert "`runs/a.jsonl` (prompt v1" in text and "`runs/b.jsonl` (prompt v2" in text
    assert "**Broke (passed before, fails now): 3**" in text
    assert "| 3 | safety | case 3 | pass | fail | **broke** | tool calls |" in text
    assert "Not compared: only in before 4; only in after 5" in text


def test_the_script_saves_the_table_and_refuses_a_missing_file(tmp_path, capsys):
    a, b = tmp_path / "2026-12-21-v1.jsonl", tmp_path / "2026-12-22-v2.jsonl"
    a.write_text("\n".join(json.dumps(r) for r in BEFORE) + "\n")
    b.write_text("\n".join(json.dumps(r) for r in AFTER) + "\n")
    assert load_run(a)[0]["case_id"] == 1
    assert compare_runs.main([str(a), str(b), "--out-dir", str(tmp_path / "out")]) == 0
    saved = tmp_path / "out" / "2026-12-21-v1__2026-12-22-v2.md"
    assert saved.read_text().startswith("# Before and after: 2026-12-21-v1 → 2026-12-22-v2")
    assert compare_runs.main([str(tmp_path / "nope.jsonl"), str(b), "--out-dir", str(tmp_path)]) == 2
    assert "Cannot compare" in capsys.readouterr().err
