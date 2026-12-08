"""Shared week 3 fixtures: a fresh ticket sandbox over real local HTTP, and the tools pointed at it.

The token here is made up for each test session. The real TICKET_TOKEN in .env
is never read by the tests.
"""

from __future__ import annotations

import secrets
from types import SimpleNamespace

import pytest

from ticket_sandbox import Faults, create_app, running
from tools import AgentConfig, Toolbox

TEST_TOKEN = "test-" + secrets.token_hex(16)


@pytest.fixture
def sandbox():
    faults = Faults()
    app = create_app(TEST_TOKEN, faults=faults)
    with running(app) as url:
        yield SimpleNamespace(url=url, app=app, state=app.state.sandbox, faults=faults, token=TEST_TOKEN)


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
