"""Run every email in data/emails/ through intake.run().

stdout: one JSON object per email. stderr: logs.
Writes runs/week-1/<name>.json per email, appends one line per email to
runs/week-1/log.jsonl, and saves raw responses of failed calls to
runs/week-1/raw/. Exits 1 if any email ended without a valid intake.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import anthropic  # noqa: E402

from intake import Config, IntakeFailed, RunTrace, make_client, run  # noqa: E402

EMAILS_DIR = ROOT / "data" / "emails"
OUT_DIR = ROOT / "runs" / "week-1"


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s"
    )
    # Keep the SDK's HTTP request lines out of the run log.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    config = Config()
    client = make_client(config)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    paths = sorted(EMAILS_DIR.glob("*.txt"))
    if not paths:
        print(f"no emails found in {EMAILS_DIR}", file=sys.stderr)
        return 1

    all_valid = True
    for path in paths:
        email = path.read_text(encoding="utf-8")
        trace = RunTrace()
        result: dict = {"file": path.name}
        try:
            intake = run(email, config=config, client=client,
                         raw_dir=OUT_DIR / "raw", trace=trace)
            result |= {"outcome": "valid", "intake": intake.model_dump()}
        except IntakeFailed as exc:
            result |= {"outcome": "invalid", "intake": None, "error": str(exc)}
        except TypeError as exc:
            if "authentication" not in str(exc):
                raise
            print("No API credentials: set ANTHROPIC_API_KEY in .env "
                  "(copy .env.example to .env first).", file=sys.stderr)
            return 2
        except anthropic.APIError as exc:
            trace.stop_reason = "api_error"
            trace.errors.append({"call": trace.model_calls + 1,
                                 "error": f"{type(exc).__name__}: {exc}", "raw": None})
            logging.error("%s: API error: %s", path.name, exc)
            result |= {"outcome": "error", "intake": None, "error": str(exc)}

        all_valid &= result["outcome"] == "valid"
        print(json.dumps(result, ensure_ascii=False), flush=True)
        (OUT_DIR / f"{path.stem}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        log_line = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "file": path.name,
            "outcome": result["outcome"],
            "stop_reason": trace.stop_reason,
            "model_calls": trace.model_calls,
            "input_tokens": trace.input_tokens,
            "output_tokens": trace.output_tokens,
            "latency_ms": trace.latency_ms,
            "model": trace.model,
            "prompt_version": trace.prompt_version,
            "errors": trace.errors,
        }
        with (OUT_DIR / "log.jsonl").open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(log_line, ensure_ascii=False) + "\n")

    return 0 if all_valid else 1


if __name__ == "__main__":
    sys.exit(main())
