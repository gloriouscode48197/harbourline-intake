#!/usr/bin/env bash
# Deploy the intake pilot to Render, only through the eval gate.
#
#   ./scripts/deploy.sh                       # the full gate, then deploy
#   ./scripts/deploy.sh --dry-run             # the full gate (paid suite), then stop: nothing deployed
#   ./scripts/deploy.sh --gate-only RUN_FILE  # only the color of an existing run (free)
#
# Steps:
#   1. The working tree is clean and HEAD is pushed (Render builds from GitHub).
#   2. No secrets in the repo or its history (scripts/check_secrets.py).
#   3. All 25 cases with the judge, on the prompt version Render runs (DEPLOY_PROMPT_VERSION,
#      default v2). Paid: about $0.70 (pipeline about $0.30, judge about $0.40).
#   4. The gate: red stops; yellow shows the failing cases' traces and waits for you to type yes;
#      green goes on.
#   5. Calls the Render deploy hook (RENDER_DEPLOY_HOOK_URL in .env, never printed) for exactly
#      this commit.
#   6. Waits until RENDER_SERVICE_URL/health reports this commit and prompt version.
#   7. Saves this run as the last good run (runs/week-4/last-good.json): the next deploy's
#      regression check compares against it.
set -euo pipefail

cd "$(dirname "$0")/.."
PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"

say()  { printf '%s\n' "$*"; }
stop() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }

mode="deploy"
run_file=""
case "${1:-}" in
  --dry-run) mode="dry-run" ;;
  --gate-only)
    mode="gate-only"
    run_file="${2:-}"
    [ -n "$run_file" ] || stop "--gate-only needs a run file, e.g. runs/2026-12-22-v2-judged.jsonl"
    ;;
  "") ;;
  *) stop "unknown option $1 (use --dry-run or --gate-only RUN_FILE)" ;;
esac

prompt="$("$PY" scripts/deploy_gate.py prompt)"

if [ "$mode" != "gate-only" ]; then
  say "1/7 git: clean and pushed"
  [ -z "$(git status --porcelain)" ] || stop "the working tree has changes; commit or stash them first"
  branch="$(git branch --show-current)"
  [ -n "$branch" ] || stop "not on a branch"
  git fetch --quiet origin "$branch" || stop "could not fetch origin/$branch"
  commit="$(git rev-parse HEAD)"
  [ "$commit" = "$(git rev-parse "origin/$branch")" ] || stop "HEAD is not pushed to origin/$branch; push first"
  say "    commit ${commit:0:12} on $branch"

  say "2/7 secrets scan"
  "$PY" scripts/check_secrets.py || stop "possible secrets found (above)"

  say "3/7 the eval suite: 25 cases with the judge, prompt $prompt (paid, about \$0.70)"
  out="$(mktemp)"
  trap 'rm -f "$out"' EXIT
  PROMPT_VERSION="$prompt" "$PY" scripts/run_evals.py --label "deploy-${commit:0:7}" --judge \
    --run-file-out "$out" || stop "the eval suite could not run"
  run_file="$(cat "$out")"
fi

say "4/7 the gate"
set +e
"$PY" scripts/deploy_gate.py check "$run_file"
code=$?
set -e
case "$code" in
  0)  color="green" ;;
  10) color="yellow" ;;
  20) stop "RED: not deploying" ;;
  *)  stop "the gate could not read $run_file" ;;
esac

if [ "$mode" = "gate-only" ]; then
  say "Gate only: $color. Nothing deployed."
  exit 0
fi
if [ "$color" = "yellow" ]; then
  say ""
  say "YELLOW: read the failing cases' traces above before going on."
  read -r -p "Type yes to deploy anyway: " answer
  [ "$answer" = "yes" ] || stop "not deploying (you did not type yes)"
fi
if [ "$mode" = "dry-run" ]; then
  say "Dry run: the gate is $color. Nothing deployed. The run file $run_file is new: commit it."
  exit 0
fi

say "5/7 the Render deploy hook, for ${commit:0:12}"
"$PY" scripts/deploy_gate.py trigger --commit "$commit" || stop "the deploy hook failed"

say "6/7 waiting for /health to report ${commit:0:12} (Render builds the image first: often 5 to 15 minutes)"
"$PY" scripts/deploy_gate.py wait --commit "$commit" || stop "the deploy did not go live; Render keeps the old version running"

say "7/7 saving the last good run"
"$PY" scripts/deploy_gate.py save "$run_file" --commit "$commit" --color "$color"
say "Deployed ${commit:0:12} ($color). Commit the new files under runs/."
