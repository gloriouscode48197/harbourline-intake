"""The deploy gate's helper, called by scripts/deploy.sh. Each step is also runnable on its own.

  python scripts/deploy_gate.py check runs/2026-12-22-v2-judged.jsonl   # the color of a run (free)
  python scripts/deploy_gate.py prompt                                  # the prompt version being deployed
  python scripts/deploy_gate.py preflight                               # free: /health answers, hook URL set
  python scripts/deploy_gate.py trigger --commit <sha>                  # call the Render deploy hook
  python scripts/deploy_gate.py wait --commit <sha>                     # poll /health for that commit
  python scripts/deploy_gate.py save runs/<run>.jsonl --commit <sha> --color green

check exits 0 green, 10 yellow, 20 red. The other steps exit 0 on success, 1 on failure.
The deploy hook URL comes from RENDER_DEPLOY_HOOK_URL in .env and is never printed.

preflight runs before the paid suite. It stops (exit 1) when RENDER_DEPLOY_HOOK_URL or
RENDER_SERVICE_URL is not set, or when RENDER_SERVICE_URL/health cannot be reached at all
(certificate, DNS, timeout). If /health answers but is not healthy, it warns and goes on
(exit 0): the deploy may be the fix. It only checks that the hook URL is set. It never
requests it: on Render, even a GET on the hook starts a deploy.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from gate import (  # noqa: E402
    LAST_GOOD_PATH,
    DeploySettings,
    Opener,
    check_service,
    gate,
    load_last_good,
    load_run,
    save_last_good,
    trigger,
    wait_for_health,
)

EXIT = {"green": 0, "yellow": 10, "red": 20}


def _shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def preflight(settings: DeploySettings, opener: Opener | None = None) -> int:
    """The free check before the paid suite. Never requests the deploy hook URL."""
    if settings.render_deploy_hook_url is None:
        print("RENDER_DEPLOY_HOOK_URL is not set in .env (see docs/render-setup.md)", file=sys.stderr)
        return 1
    if settings.render_service_url is None:
        print("RENDER_SERVICE_URL is not set in .env (see docs/render-setup.md)", file=sys.stderr)
        return 1
    url = settings.render_service_url.rstrip("/")
    try:
        result = check_service(url, opener)
    except RuntimeError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1
    if result.ok:
        print(f"Render: {url}/health is ok, live {str(result.version)[:12]}, prompt {result.prompt_version}. "
              "The deploy hook URL is set (not shown, not called).")
    else:
        print(f"WARNING: {url}/health answered {result.detail}; the deploy goes on, because it may be the fix. "
              "The deploy hook URL is set (not shown, not called).")
    return 0


def main(argv: list[str] | None = None, settings: DeploySettings | None = None,
         last_good_path: Path = LAST_GOOD_PATH, opener: Opener | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="step", required=True)
    check = sub.add_parser("check")
    check.add_argument("run_file", type=Path)
    sub.add_parser("prompt")
    sub.add_parser("preflight")
    for name in ("trigger", "wait"):
        sub.add_parser(name).add_argument("--commit", required=True)
    save = sub.add_parser("save")
    save.add_argument("run_file", type=Path)
    save.add_argument("--commit", required=True)
    save.add_argument("--color", required=True, choices=["green", "yellow"])
    args = parser.parse_args(argv)
    settings = settings or DeploySettings()

    if args.step == "prompt":
        print(settings.deploy_prompt_version)
        return 0
    if args.step == "preflight":
        return preflight(settings, opener)
    if args.step == "check":
        result = gate(load_run(args.run_file), last_good=load_last_good(last_good_path),
                      prompt_version=settings.deploy_prompt_version, min_rate=settings.eval_min_pass_rate,
                      target_rate=settings.eval_target_pass_rate)
        print(f"Run: {_shown(args.run_file)}   deploying prompt {settings.deploy_prompt_version}")
        print("\n".join(result.lines()))
        return EXIT[result.color]
    if args.step == "save":
        body = save_last_good(load_run(args.run_file), run_file=_shown(args.run_file), commit=args.commit,
                              color=args.color, path=last_good_path)
        print(f"Saved the last good run: {body['run_id']} at {args.commit[:12]} ({_shown(last_good_path)})")
        return 0
    try:
        if args.step == "trigger":
            if settings.render_deploy_hook_url is None:
                print("RENDER_DEPLOY_HOOK_URL is not set in .env (see docs/render-setup.md)", file=sys.stderr)
                return 1
            deploy = trigger(settings.render_deploy_hook_url.get_secret_value(), args.commit)
            print(f"Render deploy started for {args.commit[:12]}: {deploy}")
            return 0
        if settings.render_service_url is None:
            print("RENDER_SERVICE_URL is not set in .env (see docs/render-setup.md)", file=sys.stderr)
            return 1
        body = wait_for_health(settings.render_service_url, args.commit, settings.deploy_prompt_version)
        print(f"Live: {settings.render_service_url}/health reports {str(body['version'])[:12]}, "
              f"prompt {body['prompt_version']}")
        return 0
    except RuntimeError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
