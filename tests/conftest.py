"""Shared week 3 fixtures: a fresh ticket sandbox over real local HTTP, and the tools pointed at it.

The token here is made up for each test session. The real TICKET_TOKEN in .env
is never read by the tests.

Tests never depend on the developer's settings. Settings objects read the .env
file (tests pass _env_file=None) and environment variables. Some terminals load
.env into the environment (VS Code's python.terminal.useEnvFile), so every
Harbourline setting is removed from the environment before each test.
"""

from __future__ import annotations

import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals import EvalConfig
from gate import DeploySettings
from intake import Config
from retrieval import RetrievalConfig
from service import ServiceSettings
from ticket_sandbox import Faults, create_app, running
from tools import AgentConfig, Toolbox

SETTINGS_ENV_VARS = sorted({name for cls in (Config, RetrievalConfig, AgentConfig, EvalConfig, DeploySettings,
                                              ServiceSettings)
                            for name in cls.model_fields})

TEST_TOKEN = "test-" + secrets.token_hex(16)
REAL_AUDIT_LOG = Path(__file__).resolve().parents[1] / "runs" / "week-3" / "audit.jsonl"


def _fingerprint(path: Path):
    return (path.stat().st_size, path.stat().st_mtime_ns) if path.exists() else None


@pytest.fixture(autouse=True)
def audit_log(tmp_path, monkeypatch):
    """Clear the developer's settings from the environment; audit lines go to a temporary file.

    Every test writes audit lines to its own temporary file, never runs/week-3/audit.jsonl.
    """
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(path))
    before = _fingerprint(REAL_AUDIT_LOG)
    yield path
    assert _fingerprint(REAL_AUDIT_LOG) == before, "a test wrote to runs/week-3/audit.jsonl"


@pytest.fixture
def sandbox():
    faults = Faults()
    app = create_app(TEST_TOKEN, faults=faults)
    with running(app) as url:
        yield SimpleNamespace(url=url, app=app, state=app.state.sandbox, faults=faults, token=TEST_TOKEN)


def model_config() -> Config:
    """Model settings at their defaults, without reading .env."""
    return Config(_env_file=None)


def make_config(url: str, *, token: str | None = TEST_TOKEN, timeout: float = 2.0) -> AgentConfig:
    return AgentConfig(_env_file=None, ticket_token=token, sandbox_url=url, sandbox_timeout_seconds=timeout)


@pytest.fixture
def toolbox(sandbox):
    """The tools on Priya's task: ticket T-1001, so the task token reaches Priya only."""
    box = Toolbox(make_config(sandbox.url))
    scope = box.start_task("T-1001")
    assert scope.customer_id == "priya", scope
    yield box
    box.close()
