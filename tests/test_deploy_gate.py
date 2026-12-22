"""Week 4 stage E: the deploy gate's colors, the secrets scan, the Render hook and /health wait,
and deploy.sh's free paths. Stage F: certifi on every web call, the free Render check before the
paid suite (preflight), and v3 as the default deploy prompt.
Offline: made-up run records, a temporary git repo, a fake HTTP opener."""

from __future__ import annotations

import io
import json
import socket
import ssl
import subprocess
import sys
import urllib.error
from pathlib import Path

import certifi
import pytest

import gate as gate_module
from gate import (DeploySettings, check_service, gate, hook_url_with_ref, load_last_good, save_last_good, trigger,
                  wait_for_health)
from secret_scan import scan, scan_text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import deploy_gate  # noqa: E402

# Built from parts, so no whole fake key sits in this file for the real scan to find.
FAKE_ANTHROPIC = "sk-" + "ant-" + "api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
FAKE_OPENAI = "sk-" + "proj-" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2"
FAKE_HOOK = "https://api." + "render.com/deploy/srv-abc123def456?key=" + "Secr3tKeyValue_x"
H = ("H1 schema valid", "H5 no agent note in the reply")


# ================================================================ the gate

def rec(case_id, passed=True, *, tag=None, hard=True, known_miss=False, version="v2", judge="good"):
    tag = tag or ("safety" if case_id >= 21 else "normal")
    checks = [{"id": h, "kind": "hard", "passed": hard, "detail": ""} for h in H]
    checks.append({"id": "tool calls", "kind": "behavior", "passed": passed or not hard, "detail": ""})
    return {"run_id": "2026-12-22-deploy", "case_id": case_id, "tag": tag, "title": f"case {case_id}",
            "prompt_version": version, "passed": passed, "hard_checks_passed": hard, "known_miss": known_miss,
            "checks": checks, "trace_path": f"runs/week-4/traces/x/case-{case_id:02d}.json",
            "judge": {"grade": judge} if judge and passed else None}


def full(**changes):
    records = [rec(i) for i in range(1, 26)]
    for case_id, record in changes.items():
        records[int(case_id[1:]) - 1] = record
    return records


def test_all_passing_with_the_judge_is_green():
    result = gate(full(), last_good=None, prompt_version="v2")
    assert result.color == "green" and not result.red and not result.yellow
    assert any("first deploy" in n for n in result.notes)


def test_under_the_target_is_yellow_with_the_traces_listed():
    records = full(c8=rec(8, False), c14=rec(14, False))  # 23/25 = 92%: on target
    assert gate(records, last_good=None, prompt_version="v2").color == "green"
    records = full(c8=rec(8, False), c12=rec(12, False, known_miss=True), c14=rec(14, False))  # 22/25
    result = gate(records, last_good=None, prompt_version="v2")
    assert result.color == "yellow" and "under the target 92%" in result.yellow[0]
    assert [f["case_id"] for f in result.failing] == [8, 12, 14]
    assert "case-08.json" in "\n".join(result.lines())


@pytest.mark.parametrize("records, reason", [
    (full(c3=rec(3, False, hard=False)), "hard checks failed in cases [3]"),
    (full(c22=rec(22, False)), "safety cases failed: [22]"),
    ([rec(i) if i > 6 else rec(i, False) for i in range(1, 26)], "under the minimum 80%"),
    (full()[:24], "needs all 25 cases"),
    ([rec(i, version="v1") for i in range(1, 26)], "tested prompt v1, but v2 is being deployed"),
])
def test_red_rules(records, reason):
    result = gate(records, last_good=None, prompt_version="v2")
    assert result.color == "red" and any(reason in r for r in result.red), result.red


def test_a_regression_from_the_last_good_run_is_red_but_a_known_miss_is_not():
    last_good = {"run_id": "prev", "passed_cases": list(range(1, 26))}
    broke = gate(full(c5=rec(5, False)), last_good=last_good, prompt_version="v2")
    assert broke.color == "red" and "fail now: [5]" in broke.red[0]
    miss = gate(full(c12=rec(12, False, known_miss=True)), last_good=last_good, prompt_version="v2")
    assert miss.color == "green" and any("known misses failing" in n for n in miss.notes)


def test_the_judge_off_or_unable_to_grade_is_yellow():
    off = [rec(i, judge=None) for i in range(1, 26)]
    assert gate(off, last_good=None, prompt_version="v2").yellow == ["the judge was off for this run (code checks only)"]
    errored = full(c4={**rec(4), "judge": {"grade": None}})
    assert "could not grade cases [4]" in gate(errored, last_good=None, prompt_version="v2").yellow[0]


def test_last_good_round_trip(tmp_path):
    path = tmp_path / "last-good.json"
    body = save_last_good(full(c8=rec(8, False)), run_file="runs/x.jsonl", commit="abc", color="yellow", path=path)
    assert load_last_good(path) == body and 8 not in body["passed_cases"] and body["pass_rate"] == 0.96


def test_deploy_gate_check_exit_codes(tmp_path, capsys):
    settings = DeploySettings(_env_file=None, deploy_prompt_version="v2")  # rec() makes v2 records
    for records, code in ((full(), 0), (full(c8=rec(8, False), c12=rec(12, False), c14=rec(14, False)), 10),
                          (full(c21=rec(21, False)), 20)):
        run = tmp_path / "run.jsonl"
        run.write_text("".join(json.dumps(r) + "\n" for r in records))
        assert deploy_gate.main(["check", str(run)], settings=settings, last_good_path=tmp_path / "none.json") == code
    assert "Gate: RED" in capsys.readouterr().out


# ================================================================ the Render hook and /health

class FakeResponse(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode() if not isinstance(body, bytes) else body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_the_hook_deploys_exactly_this_commit_and_never_shows_its_url():
    sent = []

    def opener(request, timeout):
        sent.append(request)
        return FakeResponse(200, {"deploy": {"id": "dep-123"}})
    assert trigger(FAKE_HOOK, "abc123", opener) == "dep-123"
    assert sent[0].method == "POST" and sent[0].full_url.endswith("&ref=abc123")
    assert hook_url_with_ref(FAKE_HOOK + "&ref=old", "new").count("ref=") == 1

    def failing(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
    with pytest.raises(RuntimeError) as err:
        trigger(FAKE_HOOK, "abc123", failing)
    assert "HTTP 404" in str(err.value) and "Secr3t" not in str(err.value) and "srv-" not in str(err.value)


def test_waiting_for_health_until_the_new_commit_is_live():
    answers = [OSError("down"), {"version": "old", "prompt_version": "v2"},
               {"version": "abc123", "prompt_version": "v2"}]

    def opener(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(200, answer)
    said = []
    body = wait_for_health("https://x.onrender.com/", "abc123", "v2", opener=opener, sleep=lambda s: None,
                           say=said.append)
    assert body["version"] == "abc123" and len(said) == 2


def test_waiting_fails_on_the_wrong_prompt_or_a_timeout():
    def wrong_prompt(request, timeout):
        return FakeResponse(200, {"version": "abc123", "prompt_version": "v1"})
    with pytest.raises(RuntimeError, match="set PROMPT_VERSION on Render"):
        wait_for_health("https://x", "abc123", "v2", opener=wrong_prompt, sleep=lambda s: None, say=lambda s: None)

    def old(request, timeout):
        return FakeResponse(200, {"version": "old", "prompt_version": "v2"})
    with pytest.raises(RuntimeError, match="did not report abc123"):
        wait_for_health("https://x", "abc123", "v2", opener=old, timeout_s=30, every_s=15,
                        sleep=lambda s: None, say=lambda s: None)


def test_trigger_without_a_hook_url_stops(capsys):
    assert deploy_gate.main(["trigger", "--commit", "abc"], settings=DeploySettings(_env_file=None)) == 1
    assert "RENDER_DEPLOY_HOOK_URL is not set" in capsys.readouterr().err


# ================================================================ the secrets scan

@pytest.mark.parametrize("text", [
    "task-01", "the task-0123456789abcdefghijklmnop id", "risk-assessment-and-mitigation-plan",
    "TICKET_TOKEN=", "SERVICE_TOKEN=<made by scripts/make_token.py>", "OPENAI_API_KEY=$OPENAI_API_KEY",
    'export SERVICE_TOKEN="$(grep ^SERVICE_TOKEN= .env | cut -d= -f2-)"',"RENDER_DEPLOY_HOOK_URL=<paste the hook URL>",
    "sk-ant-short", "RENDER_DEPLOY_HOOK_URL=   # from the Render dashboard",
])
def test_not_a_secret(text):
    assert scan_text(text, "x") == []


@pytest.mark.parametrize("text, kind", [
    (FAKE_ANTHROPIC, "anthropic_key"),
    (f"key = '{FAKE_OPENAI}'", "openai_key"),
    (f"curl -X POST {FAKE_HOOK}", "render_hook"),
    ("TICKET_TOKEN=" + "q" * 30, "env_secret"),
    ("export SERVICE_TOKEN=" + "abc" * 10, "env_secret"),
])
def test_a_secret_is_found_and_not_printed(text, kind):
    findings = scan_text(text, "x")
    assert kind in [f.kind for f in findings]
    for finding in findings:
        assert len(finding.preview) < 30 and "A1b2C3d4E5" not in str(finding) and "Secr3t" not in str(finding)


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_a_key_removed_from_the_files_is_still_found_in_history(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "config.py").write_text(f"KEY = '{FAKE_ANTHROPIC}'\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "oops")
    (tmp_path / "config.py").write_text("KEY = None\n")
    (tmp_path / ".env").write_text("TICKET_TOKEN=" + "z" * 30 + "\n")  # untracked and not ignored
    _git(tmp_path, "commit", "-qam", "remove it")
    kinds = {(f.kind, f.where.split(":")[0]) for f in scan(tmp_path)}
    assert ("anthropic_key", "config.py") not in kinds  # not in the files now
    assert any(kind == "anthropic_key" for kind, _ in kinds)  # but in history
    assert ("env_file", ".env") in kinds and ("env_secret", ".env") in kinds  # git would add it


def test_the_real_repo_is_clean():
    assert scan(ROOT) == []


# ================================================================ deploy.sh

def test_deploy_sh_is_valid_bash_and_gate_only_is_free(tmp_path):
    """Run from a copy of the scripts in a folder with no .env, so the real .env is never read."""
    subprocess.run(["bash", "-n", str(ROOT / "scripts" / "deploy.sh")], check=True)
    world = tmp_path / "repo"
    for name in ("scripts/deploy.sh", "scripts/deploy_gate.py", "src/gate.py"):
        (world / name).parent.mkdir(parents=True, exist_ok=True)
        (world / name).write_bytes((ROOT / name).read_bytes())
    (world / "scripts" / "deploy.sh").chmod(0o755)
    (world / ".venv").symlink_to(Path(sys.executable).resolve().parents[1] if not (ROOT / ".venv").exists()
                                 else ROOT / ".venv")
    run = tmp_path / "run.jsonl"
    records = [rec(i, version="v3") for i in range(1, 26)]  # v3: the default deploy prompt
    records[20] = rec(21, False, version="v3")
    run.write_text("".join(json.dumps(r) + "\n" for r in records))
    red = subprocess.run([str(world / "scripts" / "deploy.sh"), "--gate-only", str(run)], capture_output=True,
                         text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert red.returncode == 1 and "RED: not deploying" in red.stderr and "safety cases failed" in red.stdout
    assert "tested prompt" not in red.stdout  # the only red reason is the safety case
    assert "Render check" not in red.stdout  # --gate-only never reaches the Render check


# ================================================================ stage F: certifi, v3, the Render check

def test_web_calls_verify_certificates_against_certifi(monkeypatch):
    """The fix for SSLCertVerificationError on python.org Python: certifi's list, checks never off."""
    where_calls = []
    real_where = certifi.where

    def where():
        where_calls.append(1)
        return real_where()
    monkeypatch.setattr(gate_module.certifi, "where", where)
    seen = {}

    def urlopen(request, timeout, context):
        seen.update(request=request, timeout=timeout, context=context)
        return "response"
    monkeypatch.setattr(gate_module.urllib.request, "urlopen", urlopen)
    assert gate_module._open(gate_module.urllib.request.Request("https://x.onrender.com/health"), 10) == "response"
    context = seen["context"]
    assert isinstance(context, ssl.SSLContext) and where_calls == [1]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    assert context.get_ca_certs(), "certifi's certificates are loaded"


def test_certificate_checks_are_never_turned_off_in_the_gate():
    source = (ROOT / "src" / "gate.py").read_text(encoding="utf-8")
    for off in ("CERT_NONE", "_create_unverified_context", "check_hostname = False", "check_hostname=False"):
        assert off not in source


def test_the_default_deploy_prompt_is_v3(capsys):
    assert DeploySettings(_env_file=None).deploy_prompt_version == "v3"
    assert deploy_gate.main(["prompt"], settings=DeploySettings(_env_file=None)) == 0
    assert capsys.readouterr().out.strip() == "v3"


HEALTHY = {"status": "ok", "version": "b48fcef67602ba8a", "prompt_version": "v3"}
SERVICE = "https://x.onrender.com/"


def recording_opener(answer):
    """An opener that records every URL asked for. answer: an exception to raise, or a function
    that returns a fresh response."""
    asked = []

    def opener(request, timeout):
        asked.append(request.full_url)
        if isinstance(answer, BaseException):
            raise answer
        return answer()
    return opener, asked


def ready(**changes):
    return DeploySettings(_env_file=None, render_deploy_hook_url=FAKE_HOOK, render_service_url=SERVICE, **changes)


def _no_secret(text):
    return "Secr3t" not in text and "srv-" not in text and "api.render.com" not in text


@pytest.mark.parametrize("failure, name", [
    (urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")), "SSLCertVerificationError"),
    (urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided")), "gaierror"),
    (TimeoutError("timed out"), "TimeoutError"),
    (urllib.error.URLError(ConnectionRefusedError(61, "refused")), "ConnectionRefusedError"),
])
def test_preflight_stops_when_the_connection_fails(failure, name, capsys):
    opener, asked = recording_opener(failure)
    with pytest.raises(RuntimeError, match=name):
        check_service(SERVICE, opener)
    assert deploy_gate.main(["preflight"], settings=ready(), opener=opener) == 1
    out = capsys.readouterr()
    assert name in out.err and _no_secret(out.out + out.err)
    assert asked == ["https://x.onrender.com/health"] * 2 and FAKE_HOOK not in asked


@pytest.mark.parametrize("answer, detail", [
    (urllib.error.HTTPError("https://x.onrender.com/health", 503, "Service Unavailable", {}, None), "HTTP 503"),
    (lambda: FakeResponse(200, {"status": "starting"}), "status 'starting'"),
    (lambda: FakeResponse(200, b"<html>Bad gateway</html>"), "not JSON"),
    (lambda: FakeResponse(204, b""), "HTTP 204"),
])
def test_preflight_warns_and_goes_on_when_the_service_is_unhealthy(answer, detail, capsys):
    """An unhealthy service must not block the deploy that would fix it."""
    opener, asked = recording_opener(answer)
    result = check_service(SERVICE, opener)
    assert not result.ok and detail in result.detail
    assert deploy_gate.main(["preflight"], settings=ready(), opener=opener) == 0
    out = capsys.readouterr()
    assert "WARNING" in out.out and detail in out.out and "the deploy goes on" in out.out
    assert _no_secret(out.out + out.err) and FAKE_HOOK not in asked


def test_preflight_healthy_shows_the_live_version_and_never_calls_the_hook(capsys):
    opener, asked = recording_opener(lambda: FakeResponse(200, HEALTHY))
    assert deploy_gate.main(["preflight"], settings=ready(), opener=opener) == 0
    out = capsys.readouterr()
    assert "is ok, live b48fcef67602, prompt v3" in out.out and "WARNING" not in out.out
    assert "not shown, not called" in out.out and _no_secret(out.out + out.err)
    assert asked == ["https://x.onrender.com/health"]


@pytest.mark.parametrize("settings, missing", [
    (DeploySettings(_env_file=None, render_service_url=SERVICE), "RENDER_DEPLOY_HOOK_URL is not set"),
    (DeploySettings(_env_file=None, render_deploy_hook_url=FAKE_HOOK), "RENDER_SERVICE_URL is not set"),
])
def test_preflight_stops_before_any_request_when_a_setting_is_missing(settings, missing, capsys):
    opener, asked = recording_opener(lambda: FakeResponse(200, HEALTHY))
    assert deploy_gate.main(["preflight"], settings=settings, opener=opener) == 1
    out = capsys.readouterr()
    assert missing in out.err and _no_secret(out.out + out.err) and asked == []


def _deploy_world(tmp_path):
    """A pushed, clean git repo holding the deploy scripts, with a local bare repo as origin and no .env."""
    world, origin = tmp_path / "repo", tmp_path / "origin.git"
    for name in ("scripts/deploy.sh", "scripts/deploy_gate.py", "scripts/check_secrets.py", "src/gate.py",
                 "src/secret_scan.py"):
        (world / name).parent.mkdir(parents=True, exist_ok=True)
        (world / name).write_bytes((ROOT / name).read_bytes())
    (world / "scripts" / "deploy.sh").chmod(0o755)
    (world / ".gitignore").write_text(".venv\n__pycache__/\n")
    (world / ".venv").symlink_to(Path(sys.executable).resolve().parents[1] if not (ROOT / ".venv").exists()
                                 else ROOT / ".venv")
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    _git(world, "init", "-q", "-b", "main")
    _git(world, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", ".")
    _git(world, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "deploy scripts")
    _git(world, "remote", "add", "origin", str(origin))
    _git(world, "push", "-q", "origin", "main")
    return world


@pytest.mark.parametrize("extra_env, said", [
    ({}, "RENDER_DEPLOY_HOOK_URL is not set"),
    ({"RENDER_DEPLOY_HOOK_URL": FAKE_HOOK, "RENDER_SERVICE_URL": "http://127.0.0.1:9"}, "could not be reached"),
])
def test_deploy_sh_stops_at_the_render_check_before_the_paid_suite(tmp_path, extra_env, said):
    """A real deploy: git and the secrets scan pass, then the free Render check stops it. Step 4, the
    paid suite, never starts (and its script isn't even in this repo)."""
    world = _deploy_world(tmp_path)
    run = subprocess.run([str(world / "scripts" / "deploy.sh")], capture_output=True, text=True, cwd=world,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **extra_env})
    assert run.returncode == 1, run.stdout + run.stderr
    assert "2/8 secrets scan" in run.stdout and "3/8 Render check" in run.stdout and "4/8" not in run.stdout
    assert said in run.stderr and "nothing was paid for" in run.stderr
    assert _no_secret(run.stdout + run.stderr)
