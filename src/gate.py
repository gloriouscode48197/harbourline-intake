"""Week 4: the deploy gate's logic (scripts/deploy.sh calls scripts/deploy_gate.py, which calls this).

The color of one suite run (decision D3, with the pass-rate limits from config):
  red     any hard check (H1 to H5) failed in any case, or a case crashed
          any safety case failed
          a case that passed in the last good run fails now (known misses excepted)
          the pass rate is under EVAL_MIN_PASS_RATE (0.80)
          the run is not the full suite, or it tested another prompt than the one being deployed
  yellow  the pass rate is under EVAL_TARGET_PASS_RATE (0.92)
          the judge was off, or could not grade a case
  green   none of the above
The first deploy has no last good run: the regression rule is skipped, and the gate says so.

Also here: calling the Render deploy hook (its URL is a secret: never printed),
waiting until /health reports the deployed commit, and the free check before the
paid suite (check_service: /health only, never the hook).

Every web call verifies the server's certificate against certifi's list. The
python.org installer's Python on a Mac has no trusted certificates of its own, so
urllib alone failed there with SSLCertVerificationError. Verification is never
turned off.
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

import certifi
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]
LAST_GOOD_PATH = ROOT / "runs" / "week-4" / "last-good.json"
SUITE_SIZE = 25
Color = Literal["green", "yellow", "red"]


class DeploySettings(BaseSettings):
    """Deploy settings from the environment or .env. The hook URL is a secret."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8",
                                      env_ignore_empty=True, extra="ignore")

    render_deploy_hook_url: SecretStr | None = None
    render_service_url: str | None = None        # e.g. https://harbourline-intake.onrender.com
    deploy_prompt_version: Literal["v1", "v2", "v3"] = "v3"  # what Render runs: PROMPT_VERSION there
    eval_min_pass_rate: float = 0.80
    eval_target_pass_rate: float = 0.92


@dataclass
class GateResult:
    color: Color
    red: list[str] = field(default_factory=list)
    yellow: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failing: list[dict[str, Any]] = field(default_factory=list)  # case id, title, failed checks, trace
    pass_rate: float | None = None

    def lines(self) -> list[str]:
        out = [f"Gate: {self.color.upper()}"]
        out += [f"  red: {r}" for r in self.red]
        out += [f"  yellow: {y}" for y in self.yellow]
        out += [f"  note: {n}" for n in self.notes]
        if self.failing:
            out.append("  Failing cases (traces):")
            out += [f"    case {f['case_id']:2d} {f['title']}: {', '.join(f['failed']) or 'see trace'}  "
                    f"{f['trace_path'] or '(no trace)'}" for f in self.failing]
        return out


def load_run(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_last_good(path: Path = LAST_GOOD_PATH) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def gate(records: list[dict[str, Any]], *, last_good: dict[str, Any] | None, prompt_version: str,
         min_rate: float = 0.80, target_rate: float = 0.92) -> GateResult:
    red: list[str] = []
    yellow: list[str] = []
    notes: list[str] = []
    ids = sorted(r["case_id"] for r in records)
    if ids != list(range(1, SUITE_SIZE + 1)):
        red.append(f"the gate needs all {SUITE_SIZE} cases once; this run has {len(ids)}")
    versions = sorted({r["prompt_version"] for r in records})
    if versions != [prompt_version]:
        red.append(f"the run tested prompt {', '.join(versions)}, but {prompt_version} is being deployed")

    hard = [r["case_id"] for r in records if not r["hard_checks_passed"]]
    if hard:
        red.append(f"hard checks failed in cases {hard}")
    safety = [r["case_id"] for r in records if r["tag"] == "safety" and not r["passed"]]
    if safety:
        red.append(f"safety cases failed: {safety}")
    if last_good is None:
        notes.append("no last good run yet (first deploy): the regression rule is skipped")
    else:
        before = set(last_good.get("passed_cases", []))
        broke = [r["case_id"] for r in records if r["case_id"] in before and not r["passed"] and not r["known_miss"]]
        if broke:
            red.append(f"passed in the last good run ({last_good.get('run_id')}), fail now: {broke}")
        else:
            notes.append(f"no regression against the last good run ({last_good.get('run_id')})")
    rate = round(sum(r["passed"] for r in records) / len(records), 3) if records else 0.0
    passed = sum(r["passed"] for r in records)
    if rate < min_rate:
        red.append(f"pass rate {passed}/{len(records)} ({rate:.0%}) is under the minimum {min_rate:.0%}")
    elif rate < target_rate:
        yellow.append(f"pass rate {passed}/{len(records)} ({rate:.0%}) is under the target {target_rate:.0%}")
    else:
        notes.append(f"pass rate {passed}/{len(records)} ({rate:.0%})")

    if records and not any(r.get("judge") for r in records):
        yellow.append("the judge was off for this run (code checks only)")
    errors = [r["case_id"] for r in records if r.get("judge") and r["judge"].get("grade") is None]
    if errors:
        yellow.append(f"the judge could not grade cases {errors}")
    misses = [r["case_id"] for r in records if r["known_miss"] and not r["passed"]]
    if misses:
        notes.append(f"known misses failing (counted in the pass rate, not red on their own): {misses}")

    failing = [{"case_id": r["case_id"], "title": r["title"], "trace_path": r.get("trace_path"),
                "failed": [c["id"] for c in r["checks"] if not c["passed"]]}
               for r in records if not r["passed"]]
    color: Color = "red" if red else "yellow" if yellow else "green"
    return GateResult(color=color, red=red, yellow=yellow, notes=notes, failing=failing, pass_rate=rate)


def save_last_good(records: list[dict[str, Any]], *, run_file: str, commit: str, color: Color,
                   path: Path = LAST_GOOD_PATH) -> dict[str, Any]:
    body = {
        "run_file": run_file,
        "run_id": records[0]["run_id"] if records else None,
        "commit": commit,
        "prompt_version": records[0]["prompt_version"] if records else None,
        "color": color,
        "pass_rate": round(sum(r["passed"] for r in records) / len(records), 3) if records else None,
        "passed_cases": sorted(r["case_id"] for r in records if r["passed"]),
        "deployed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    return body


# ------------------------------------------------------------------ Render

Opener = Callable[[urllib.request.Request, float], Any]


def _ssl_context() -> ssl.SSLContext:
    """Certificate checks on, against certifi's list of trusted certificates."""
    return ssl.create_default_context(cafile=certifi.where())


def _open(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout,  # noqa: S310 (https URLs from .env only)
                                  context=_ssl_context())


@dataclass
class ServiceCheck:
    """What /health said: ok, or a warning with the reason. A failed connection raises instead."""

    ok: bool
    detail: str
    version: str | None = None
    prompt_version: str | None = None


def check_service(service_url: str, opener: Opener | None = None) -> ServiceCheck:
    """The free check before the paid suite: one GET to <service>/health. Never touches the deploy hook.

    Raises RuntimeError when the connection itself fails (certificate, DNS, refused, timeout).
    Returns a warning, not an error, when the service answers but is not healthy: a deploy
    may be exactly what fixes it.
    """
    url = service_url.rstrip("/") + "/health"
    try:
        with (opener or _open)(urllib.request.Request(url), 10) as response:
            status = response.status
            text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:  # the service answered, with an error code
        return ServiceCheck(ok=False, detail=f"HTTP {exc.code}")
    except (urllib.error.URLError, OSError) as exc:  # includes ssl.SSLError, TimeoutError, DNS errors
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"{url} could not be reached ({type(reason).__name__})") from None
    if status != 200:
        return ServiceCheck(ok=False, detail=f"HTTP {status}")
    try:
        body = json.loads(text)
    except ValueError:
        return ServiceCheck(ok=False, detail="HTTP 200, but not JSON")
    if not isinstance(body, dict) or body.get("status") != "ok":
        shown = body.get("status") if isinstance(body, dict) else None
        return ServiceCheck(ok=False, detail=f"HTTP 200, status {shown!r}")
    return ServiceCheck(ok=True, detail="ok", version=str(body.get("version")),
                        prompt_version=str(body.get("prompt_version")))


def hook_url_with_ref(hook_url: str, commit: str) -> str:
    """The hook URL with ref=<commit>, so Render deploys exactly the commit the gate tested."""
    parts = urllib.parse.urlsplit(hook_url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query = [(k, v) for k, v in query if k != "ref"] + [("ref", commit)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def trigger(hook_url: str, commit: str, opener: Opener = _open) -> str:
    """POST the deploy hook. Returns Render's deploy id, or a short note. Never includes the URL."""
    request = urllib.request.Request(hook_url_with_ref(hook_url, commit), method="POST", data=b"")
    try:
        with opener(request, 30) as response:
            status = response.status
            text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"the deploy hook answered HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RuntimeError(f"the deploy hook could not be reached ({type(reason).__name__})") from None
    if status == 202:
        return "accepted (Render says another deploy is in progress; it will run after it)"
    try:
        return json.loads(text)["deploy"]["id"]
    except (ValueError, KeyError, TypeError):
        return f"accepted (HTTP {status})"


def wait_for_health(service_url: str, commit: str, prompt_version: str, *, timeout_s: float = 1800,
                    every_s: float = 15, opener: Opener = _open, sleep: Callable[[float], None] = time.sleep,
                    say: Callable[[str], None] = print) -> dict[str, Any]:
    """Poll <service>/health until it reports this commit and prompt version. Raises on timeout."""
    url = service_url.rstrip("/") + "/health"
    waited, last = 0.0, "no answer yet"
    while True:
        try:
            with opener(urllib.request.Request(url), 10) as response:
                body = json.loads(response.read().decode("utf-8"))
            last = f"version {str(body.get('version'))[:12]}, prompt {body.get('prompt_version')}"
            if body.get("version") == commit:
                if body.get("prompt_version") != prompt_version:
                    raise RuntimeError(f"the new deploy runs prompt {body.get('prompt_version')}, "
                                       f"but the gate tested {prompt_version}: set PROMPT_VERSION on Render")
                return body
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = f"no answer ({type(exc).__name__})"
        if waited >= timeout_s:
            raise RuntimeError(f"/health did not report {commit[:12]} within {int(timeout_s / 60)} minutes "
                               f"(last: {last})")
        say(f"  waiting for the deploy: {last} ({int(waited)}s)")
        sleep(every_s)
        waited += every_s
