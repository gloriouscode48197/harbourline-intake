"""Write a random TICKET_TOKEN into .env, without ever showing it.

  python scripts/make_token.py            # only if TICKET_TOKEN is empty
  python scripts/make_token.py --replace  # make a new one
  python scripts/make_token.py --name SERVICE_TOKEN   # week 4: the service's X-Service-Token

Before writing, it checks twice that git will never pick up .env:
  1. .env is listed in .gitignore
  2. git itself says .env is ignored (git check-ignore)
If either check fails, it stops and writes nothing.

The local ticket sandbox accepts this token, and the tools send it, but on its
own it reads nothing. Its one use is to ask the sandbox for a task token for
one ticket in the training project. That task token reaches only that
ticket's customer: no other customer, no billing, no other project.
"""

from __future__ import annotations

import argparse
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
GITIGNORE_PATH = ROOT / ".gitignore"
KEY = "TICKET_TOKEN"
NAMES = ("TICKET_TOKEN", "SERVICE_TOKEN")


def env_is_ignored() -> str | None:
    """None if .env is safely ignored, else the reason it is not."""
    if not GITIGNORE_PATH.exists():
        return ".gitignore not found"
    listed = {line.strip() for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()}
    if not listed & {".env", "/.env"}:
        return ".env is not listed in .gitignore"
    try:
        check = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=ROOT,
                               capture_output=True, check=False)
    except FileNotFoundError:
        return "git is not installed, so the ignore rule could not be confirmed"
    if check.returncode != 0:
        return "git does not report .env as ignored (git check-ignore)"
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", ".env"], cwd=ROOT,
                             capture_output=True, check=False)
    if tracked.returncode == 0:
        return ".env is already tracked by git; remove it from the index first"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--replace", action="store_true", help="replace an existing token")
    parser.add_argument("--name", choices=NAMES, default=KEY, help="which token (default TICKET_TOKEN)")
    args = parser.parse_args()
    key = args.name

    problem = env_is_ignored()
    if problem:
        print(f"Stopped, nothing written: {problem}.", file=sys.stderr)
        return 1
    if not ENV_PATH.exists():
        print("Stopped, nothing written: .env not found. Run: cp .env.example .env", file=sys.stderr)
        return 1

    lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    found = [i for i, line in enumerate(lines) if line.split("=", 1)[0].strip() == key]
    if found and lines[found[0]].split("=", 1)[1].strip() and not args.replace:
        print(f"{key} is already set in .env (not shown). Use --replace to make a new one.")
        return 0

    new_line = f"{key}={secrets.token_urlsafe(32)}"
    if found:
        lines[found[0]] = new_line
        for extra in reversed(found[1:]):
            del lines[extra]
    else:
        comment = ("# Week 3: local ticket sandbox token" if key == "TICKET_TOKEN"
                   else "# Week 4: the service's X-Service-Token")
        lines += ["", f"{comment} (made by scripts/make_token.py)", new_line]
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{key} written to .env (not shown). .env is git-ignored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
