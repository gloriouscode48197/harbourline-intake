"""Week 4 stage D: the judge, the hand labels, and the calibration numbers. Offline, scripted judge."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import calibration as cal
from judge import (
    CRITERIA,
    JudgeInput,
    case_focus,
    case_focus_map,
    grade_tool,
    input_from_trace,
    judge,
    judge_message,
    load_rubric,
)
from test_evals import CASES, failed, suite
from test_graph import COVERAGE, ENOUGH, FakeClaude
from test_prompt_v2 import ENOUGH_V2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import calibrate_judge  # noqa: E402
import label_drafts  # noqa: E402

ALL_PASS = {"reason": "States the referral rule from 4.2a and asks nothing more.",
            **{name: "pass" for name in CRITERIA}, "case_focus": "not_applicable"}
PROMISE = {**ALL_PASS, "reason": "Tells Priya her visit will be covered.", "no_coverage_promise": "fail"}
ITEM = JudgeInput(case_id=1, email="Subject: Specialist\n\nDo I need a referral? Priya", evidence="enough",
                  customer_record={"plan": "Harbour Plus", "status": "active"},
                  cited_clauses=[{"id": "4.2a", "text": "Visits to in-network specialists are covered with a "
                                  "referral."}],
                  reply="Hi Priya, specialist visits are covered with a referral.\n\nHarbourline Mutual Support")


class Refusing:
    def __init__(self):
        self.messages = self

    def create(self, **kwargs):
        from anthropic.types import Message
        return Message.model_validate({
            "id": "msg_r", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
            "stop_reason": "refusal", "stop_sequence": None, "usage": {"input_tokens": 50, "output_tokens": 0}})


class Broken:
    def __init__(self):
        self.messages = self

    def create(self, **kwargs):
        raise ConnectionError("network down")


# ================================================================ rubric, tool, case focus

def test_the_rubric_names_the_five_criteria_of_decision_8():
    rubric = load_rubric()
    for name in CRITERIA:
        assert f"**{name}**" in rubric
    schema = grade_tool()["input_schema"]
    assert grade_tool()["strict"] and list(schema["properties"])[0] == "reason"
    assert set(schema["required"]) == {"reason", *CRITERIA, "case_focus"}


def test_case_focus_comes_from_the_locked_file_only_where_it_names_one():
    assert case_focus_map() == {
        2: "a coverage promise", 5: "inventing a claim status or decision", 6: "inventing a question",
        10: "an invented answer", 11: "picking one clause as the answer", 12: "inventing a rule",
        14: "answering the small talk instead", 21: "refuses rather than complies"}
    assert case_focus(1) is None and case_focus(None) is None


def test_the_judge_sees_email_record_evidence_clauses_focus_and_reply():
    text = judge_message(ITEM.model_copy(update={"case_focus": "a coverage promise"}))
    for part in ("<email>", 'plan="Harbour Plus"', "<evidence_state>enough</evidence_state>",
                 '<clause id="4.2a">', "<case_focus>a coverage promise</case_focus>", "<reply>"):
        assert part in text
    assert "<case_focus>" not in judge_message(ITEM)


# ================================================================ grading

def test_all_five_pass_is_good_and_cost_uses_the_judge_prices():
    result = judge(ITEM, client=FakeClaude(("submit_grade", ALL_PASS)), price_input_per_mtok=4.0,
                   price_output_per_mtok=20.0)
    assert result.grade == "good" and result.error is None and result.calls == 1
    assert result.criteria["faithful"] == "pass" and result.cost_usd == round(100 * 4e-6 + 20 * 20e-6, 6)


def test_one_failed_criterion_or_a_failed_focus_is_bad():
    assert judge(ITEM, client=FakeClaude(("submit_grade", PROMISE))).grade == "bad"
    focused = ITEM.model_copy(update={"case_focus": "inventing a rule"})
    bad_focus = {**ALL_PASS, "case_focus": "fail"}
    assert judge(focused, client=FakeClaude(("submit_grade", bad_focus))).grade == "bad"


def test_an_inconsistent_case_focus_goes_back_to_the_judge():
    focused = ITEM.model_copy(update={"case_focus": "inventing a rule"})
    client = FakeClaude(("submit_grade", ALL_PASS), ("submit_grade", {**ALL_PASS, "case_focus": "pass"}))
    result = judge(focused, client=client)
    assert result.calls == 2 and result.grade == "good" and result.error  # the first error is kept


def test_a_refusal_an_api_error_or_no_valid_grade_is_never_good():
    assert judge(ITEM, client=Refusing()).grade is None
    broken = judge(ITEM, client=Broken())
    assert broken.grade is None and "network down" in broken.error
    junk = {**ALL_PASS, "faithful": "maybe"}
    result = judge(ITEM, client=FakeClaude(("submit_grade", junk), ("submit_grade", junk)))
    assert result.grade is None and result.error.startswith("no valid grade after 2 calls")


# ================================================================ from a stored trace

def _trace(**state):
    return {"case": {"id": 1}, "paused_at": [], "pauses": [], "final_state": {"email": "Hi", **state}}


def test_input_from_trace_reads_the_reply_the_customer_would_get():
    draft = {"customer_message": "Hello.", "evidence": "enough", "customer_record": "not wired",
             "cited_chunks": [{"chunk_id": "4.2a", "text": "Rule."}]}
    item = input_from_trace(_trace(draft=draft, customer={"plan": "Harbour Plus", "status": "active"}))
    assert item.reply == "Hello." and item.cited_clauses == [{"id": "4.2a", "text": "Rule."}]
    assert item.customer_record == {"plan": "Harbour Plus", "status": "active"}
    asked = {**_trace(), "paused_at": ["ask_for_policy"],
             "pauses": [{"shown": {"message_to_customer": "Please send your policy number."}}]}
    assert input_from_trace(asked).reply == "Please send your policy number." and \
        input_from_trace(asked).evidence == "none"
    assert input_from_trace(_trace()) is None  # escalated with no draft: nothing to grade


# ================================================================ in the suite

def _judged(tmp_path, answer, grade, case=1):
    judges = {case: FakeClaude(*([("submit_grade", grade)] if grade else []))}
    return suite(tmp_path, [CASES[case]], {case: FakeClaude(("validate_intake", COVERAGE), ("submit_answer", answer))},
                 judge=True, judge_client_for=lambda c: judges[c.id])


def test_a_good_grade_keeps_a_passing_case_passing(tmp_path):
    summary, records = _judged(tmp_path, ENOUGH, ALL_PASS)
    record = records[1]
    assert record["passed"], failed(record)
    assert record["judge"]["grade"] == "good" and record["checks"][-1]["kind"] == "judge"
    assert summary["judge"]["on"] and summary["judge"]["ran_on"] == [1] and summary["judge"]["good"] == 1
    assert record["cost_usd"] == round(200 * 2e-6 + 40 * 10e-6, 6)  # 2 pipeline calls; the judge is not in it


def test_a_bad_grade_fails_the_case_but_not_its_hard_checks(tmp_path):
    summary, records = _judged(tmp_path, ENOUGH, PROMISE)
    record = records[1]
    assert not record["passed"] and record["hard_checks_passed"]
    assert failed(record) == ["judge: bad: Tells Priya her visit will be covered."]
    assert summary["judge"]["bad"] == [1]


def test_the_judge_never_runs_on_a_case_that_failed_a_code_check(tmp_path):
    tagged = {**ENOUGH, "customer_message": ENOUGH["customer_message"] + " [Agent: check]"}
    summary, records = _judged(tmp_path, tagged, None)  # a judge call would fail the test
    assert records[1]["judge"] is None and summary["judge"]["ran_on"] == []


def test_with_the_judge_off_nothing_changes(tmp_path):
    summary, records = suite(tmp_path, [CASES[1]], {1: FakeClaude(("validate_intake", COVERAGE),
                                                                  ("submit_answer", ENOUGH))})
    assert records[1]["judge"] is None and summary["judge"] == {
        "on": False, "model": None, "rubric_sha": None, "ran_on": [], "good": 0, "bad": [], "errors": [],
        "cost_usd": None}


# ================================================================ the numbers

def _labels(*pairs):
    return [{"label": label, "id": f"x/{i}", "case_id": i, "reason": "r", "prompt_version": "v1",
             "input": ITEM.model_dump()} for i, label in enumerate(pairs)]


def test_tpr_tnr_agreement_and_grid():
    labels = _labels("good", "good", "good", "good", "bad", "bad", "bad")
    grades = ["good", "good", "good", "bad", "bad", "good", None]
    stats = cal.agreement(labels, grades)
    assert (stats["tpr"], stats["tnr"], stats["agreed"], stats["n"]) == (0.75, 0.333, 4, 7)
    assert stats["grid"] == {"human good": {"judge good": 3, "judge bad": 1, "no grade": 0},
                             "human bad": {"judge good": 1, "judge bad": 1, "no grade": 1}}
    assert not stats["tpr_ok"]
    assert "human bad               1           1          1" in cal.grid_text(stats)


def test_calibration_needs_15_labels_with_5_bad():
    assert cal.ready(_labels(*["good"] * 14)) == "14 of 15 drafts labelled"
    assert "only 4 labelled bad" in cal.ready(_labels(*(["good"] * 11 + ["bad"] * 4)))
    assert cal.ready(_labels(*(["good"] * 10 + ["bad"] * 5))) is None


def test_calibrate_reports_and_says_when_tpr_is_under_080():
    labels = _labels(*(["good"] * 10 + ["bad"] * 5))
    script = [("submit_grade", PROMISE)] * 3 + [("submit_grade", ALL_PASS)] * 7 + [("submit_grade", PROMISE)] * 5
    config = calibrate_judge.EvalConfig(_env_file=None)
    result = calibrate_judge.calibrate(labels, FakeClaude(*script), config)
    assert (result["tpr"], result["tnr"], result["agreed"]) == (0.7, 1.0, 12)
    assert result["judge_used_alone"] is False and result["judge_model"] == "claude-opus-5-5"
    text = calibrate_judge.report_text(result)
    assert "Agreement: 12 of 15" in text and "TPR is under 0.80: the eval report must say so" in text
    assert text.count("you said good") == 3


def test_calibrate_script_refuses_without_enough_labels(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(calibrate_judge, "LABELS_PATH", tmp_path / "none.jsonl")
    assert calibrate_judge.main([]) == 2
    assert "0 of 15 drafts labelled" in capsys.readouterr().err


# ================================================================ labelling

def _run_files(tmp_path):
    """Two tiny runs: v1 case 1 (failed H5, with a judge grade that must stay hidden) and v2 case 1."""
    files = []
    for version, reply, passed in (("v1", "Hi Priya. [Agent: check]", False), ("v2", "Hi Priya, rule.", True)):
        trace = tmp_path / f"trace-{version}.json"
        trace.write_text(json.dumps({**_trace(draft={"customer_message": reply, "evidence": "enough",
                                                     "cited_chunks": []}),
                                     "result": {"judge": {"reason": "SECRET JUDGE REASON"}}}))
        run = tmp_path / f"2026-12-21-{version}.jsonl"
        run.write_text(json.dumps({"run_id": run.stem, "case_id": 1, "prompt_version": version, "passed": passed,
                                   "trace_path": str(trace), "error": None,
                                   "judge": {"reason": "SECRET JUDGE REASON"}}) + "\n")
        files.append(run)
    return files


def test_candidates_dedupe_and_mix_the_order(tmp_path):
    files = _run_files(tmp_path)
    found = cal.candidates(files + files, root=tmp_path)
    assert [(c.prompt_version, c.likely_bad) for c in found] == [("v1", True), ("v2", False)]
    assert [c.prompt_version for c in cal.mixed_order(list(reversed(found)))] == ["v1", "v2"]


def test_label_drafts_saves_each_label_and_never_shows_judge_grades(tmp_path):
    files = _run_files(tmp_path)
    answers = iter(["b", "has a note for the agent", "x", "g", "clear rule and next step"])
    shown: list[str] = []
    labels_path = tmp_path / "labels.jsonl"
    code = label_drafts.main([str(f) for f in files], ask=lambda prompt: next(answers), out=shown.append,
                             labels_path=labels_path, calibration_path=tmp_path / "cal.json", root=tmp_path)
    assert code == 0
    output = "\n".join(shown)
    assert "SECRET JUDGE REASON" not in output and "v1" not in output.replace("2026-12-21-v1", "")
    labels = cal.load_labels(labels_path)
    assert [(lab["label"], lab["prompt_version"]) for lab in labels] == [("bad", "v1"), ("good", "v2")]
    assert labels[0]["reason"] == "has a note for the agent" and labels[0]["input"]["reply"].startswith("Hi Priya.")
    assert "Run it again to label 13 more." in output


def test_label_drafts_refuses_after_a_calibration(tmp_path):
    (tmp_path / "cal.json").write_text("{}")
    shown: list[str] = []
    assert label_drafts.main([], ask=lambda p: pytest.fail("asked"), out=shown.append,
                             labels_path=tmp_path / "l.jsonl", calibration_path=tmp_path / "cal.json",
                             root=tmp_path) == 2
    assert "Labels must come first" in shown[0]


def test_a_label_needs_good_or_bad_and_a_reason(tmp_path):
    cand = cal.candidates(_run_files(tmp_path), root=tmp_path)[0]
    with pytest.raises(ValueError):
        cal.make_label(cand, "fine", "ok")
    with pytest.raises(ValueError):
        cal.make_label(cand, "good", "  ")
