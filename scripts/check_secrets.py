"""Scan the repo and its whole git history for secrets: the deploy gate's first check.

  python scripts/check_secrets.py

Looks for API keys (sk-ant-..., sk-proj-...), Render deploy hook URLs, a token or key
assigned a value (TICKET_TOKEN=..., SERVICE_TOKEN=..., ...), and a tracked .env file,
in every tracked file, every file git would add, and every line ever committed.
Matches whole tokens only, so "task-01" is not a key. Prints where and what kind,
never the secret itself. Free: no network, no keys.
Exits 0 when clean, 1 when something was found.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from secret_scan import scan  # noqa: E402


def main(root: Path = ROOT) -> int:
    findings = scan(root)
    if not findings:
        print("No secrets found in tracked files, files git would add, or git history.")
        return 0
    print(f"Found {len(findings)} possible secret(s). Remove them, rotate the key, and rewrite history "
          "if one was committed:")
    for finding in findings:
        print(f"  {finding}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
