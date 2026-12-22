"""Week 4: find secrets in the repo before a deploy (scripts/check_secrets.py).

What counts as a secret (whole tokens only, so "task-01" never matches):
  anthropic_key   sk-ant- followed by 20 or more key characters, not preceded by a key character
  openai_key      sk-proj- followed by 20 or more key characters, the same way
  render_hook     a Render deploy hook URL: api.render.com/deploy/srv-...?key=...
  env_secret      TICKET_TOKEN, SERVICE_TOKEN, RENDER_DEPLOY_HOOK_URL, ANTHROPIC_API_KEY or
                  OPENAI_API_KEY assigned a value (KEY=value) that is not a placeholder
  env_file        a .env file tracked by git

Where: every file git tracks, every file git would add (untracked, not ignored),
and every line ever added in the git history. A finding names the place and the
kind; the secret itself is never printed (only its first characters).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

KEY_CHARS = r"A-Za-z0-9_\-"
PATTERNS: dict[str, re.Pattern[str]] = {
    "anthropic_key": re.compile(rf"(?<![{KEY_CHARS}])sk-ant-[{KEY_CHARS}]{{20,}}"),
    "openai_key": re.compile(rf"(?<![{KEY_CHARS}])sk-proj-[{KEY_CHARS}]{{20,}}"),
    "render_hook": re.compile(r"api\.render\.com/deploy/srv-[A-Za-z0-9]+\?key=[A-Za-z0-9_\-]+"),
    "env_secret": re.compile(
        r"^\s*(?:export\s+)?(TICKET_TOKEN|SERVICE_TOKEN|RENDER_DEPLOY_HOOK_URL|ANTHROPIC_API_KEY|OPENAI_API_KEY)"
        r"\s*=\s*['\"]?([^\s'\"#]+)"),
}
# Values that show where a secret goes, not a secret: <your-key>, a shell reference ($VAR, ${VAR},
# $(command)), ..., your_key, changeme.
PLACEHOLDER = re.compile(r"^(<.*>?|\$.*|\.\.\.+|…|your[_\-].*|changeme|xxx+|none|null|\(.*\)?)$", re.I)


@dataclass(frozen=True)
class Finding:
    where: str     # path:line, or commit:path for history
    kind: str
    preview: str   # the first characters only

    def __str__(self) -> str:
        return f"{self.where}  {self.kind}  {self.preview}"


def _preview(text: str) -> str:
    return text[:8] + "…"


def scan_text(text: str, where: str) -> list[Finding]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                if kind == "env_secret":
                    value = match.group(2)
                    if PLACEHOLDER.match(value):
                        continue
                    found.append(Finding(f"{where}:{n}", kind, f"{match.group(1)}={_preview(value)}"))
                else:
                    found.append(Finding(f"{where}:{n}", kind, _preview(match.group(0))))
    return found


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True,
                          errors="replace").stdout


def scan_files(root: Path) -> list[Finding]:
    """Tracked files, and untracked files git would add."""
    names = [n for n in _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0") if n]
    found = []
    for name in sorted(set(names)):
        if Path(name).name == ".env":
            found.append(Finding(name, "env_file", "a .env file is in git"))
        path = root / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data[:8000]:  # binary
            continue
        found += scan_text(data.decode("utf-8", errors="replace"), name)
    return found


def scan_history(root: Path) -> list[Finding]:
    """Every line ever added, in every commit on every branch."""
    log = _git(root, "log", "--all", "-p", "-U0", "--no-color", "--no-ext-diff", "--format=commit %h")
    found, commit, path = [], "?", "?"
    for line in log.splitlines():
        if line.startswith("commit "):
            commit = line.split()[1]
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
            if Path(path).name == ".env":
                found.append(Finding(f"{commit}:{path}", "env_file", "a .env file was committed"))
        elif line.startswith("+") and not line.startswith("+++"):
            found += [Finding(f"{commit}:{path}", f.kind, f.preview) for f in scan_text(line[1:], path)]
    return found


def scan(root: Path) -> list[Finding]:
    seen, out = set(), []
    for finding in scan_files(root) + scan_history(root):
        if finding not in seen:
            seen.add(finding)
            out.append(finding)
    return out
