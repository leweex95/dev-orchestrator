from datetime import UTC, datetime

import pytest

from dev_orchestrator.contracts.github_v1 import GitHubTarget
from dev_orchestrator.contracts.v1 import Prompt


@pytest.fixture
def now():
    return datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def target():
    return GitHubTarget(repository="owner/repo", pull_request=7)


@pytest.fixture
def prompt():
    return Prompt(request_id="r1", objective_id="O1", milestone_id="D1", text="Implement")
